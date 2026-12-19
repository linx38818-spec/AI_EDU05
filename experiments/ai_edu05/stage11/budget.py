"""Stage-wide conservative accounting for DeepSeek requests."""
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal
from datetime import datetime, timezone
import fcntl
import os
from pathlib import Path
import sqlite3

from packages.llm.programming_structured import ModelBudget, ModelSettings, MAX_INPUT_RESERVE, MAX_OUTPUT

CAP = Decimal("50")
CALLS = 10_000
VERSION = "DeepSeek-V4.1-Flash-1214"
PEAK = (Decimal("2"), Decimal("8"))


def settings(limit=CAP, calls=CALLS):
    if not (Decimal(0) < limit <= CAP and 1 <= calls <= CALLS):
        raise ValueError("本阶段上限 ¥50、10000 次")
    value = ModelSettings.from_env(str(limit), min(calls, 500))
    if (value.endpoint.rstrip("/") != "https://api.deepseek.com"
            or (value.model, value.version, value.currency) != ("deepseek-flash", VERSION, "CNY")
            or (value.input_price, value.output_price) != PEAK):
        raise ValueError("DeepSeek 官方版本、币种或高峰费率未通过校验")
    return replace(value, call_limit=calls)


@contextmanager
def exclusive(path):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class RequestLedger(ModelBudget):
    """Reserve before sending; unknown or interrupted requests retain the upper bound."""

    def __init__(self, config, path, scope):
        super().__init__(config)
        self.path, self.scope = Path(path), scope
        if not self.path.is_absolute() or self.path.is_symlink():
            raise ValueError("请选择固定的本地绝对账本路径")
        self.path.touch(mode=0o600, exist_ok=True)
        if not self.path.is_file() or self.path.stat().st_mode & 0o077:
            raise ValueError("账本须为当前用户独享的文件")
        self.ceiling = int(config.cost(MAX_INPUT_RESERVE, MAX_OUTPUT) * 1_000_000)
        self.limit = int(config.budget * 1_000_000)
        with self.connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS calls (
                    id INTEGER PRIMARY KEY, scope TEXT NOT NULL, started TEXT NOT NULL,
                    micro INTEGER NOT NULL, expected_model TEXT NOT NULL, expected_version TEXT NOT NULL,
                    model TEXT, fingerprint TEXT, prompt_hash TEXT, tokens_in INTEGER, tokens_out INTEGER,
                    latency_ms INTEGER, status TEXT NOT NULL DEFAULT 'reserved', billable_known INTEGER DEFAULT 0)
            """)
            db.execute("CREATE TABLE IF NOT EXISTS fingerprints (scope TEXT PRIMARY KEY, model TEXT, version TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS stop (id INTEGER PRIMARY KEY CHECK(id=1), reason TEXT)")
            row = db.execute("SELECT model,version FROM fingerprints WHERE scope=?", (scope,)).fetchone()
            self.fingerprint = tuple(row) if row else None

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def _allows(self, db, count):
        calls, value = db.execute("SELECT count(*),coalesce(sum(micro),0) FROM calls").fetchone()
        return (not db.execute("SELECT 1 FROM stop").fetchone()
                and calls + count <= self.settings.call_limit and value + count*self.ceiling <= self.limit)

    def can_fit(self, requests):
        with self.connect() as db:
            return self._allows(db, requests)

    def reserve(self):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not self._allows(db, 1):
                return None
            return db.execute(
                "INSERT INTO calls(scope,started,micro,expected_model,expected_version) VALUES(?,?,?,?,?)",
                (self.scope, datetime.now(timezone.utc).isoformat(), self.ceiling,
                 self.settings.model, self.settings.version)).lastrowid

    def settle(self, ticket, response):
        known = getattr(response, "usage_known", False)
        micro = int(self.settings.cost(response.tokens_in,response.tokens_out)*1_000_000) if known else self.ceiling
        fingerprint = (response.model_name,response.model_version)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if known and (response.tokens_in > MAX_INPUT_RESERVE or response.tokens_out > MAX_OUTPUT):
                db.execute("INSERT OR IGNORE INTO stop VALUES(1,'provider_reported_usage_outside_reserved_bound')")
                response.error = "usage_bound_exceeded"
            if not response.error:
                db.execute("INSERT OR IGNORE INTO fingerprints VALUES(?,?,?)", (self.scope,*fingerprint))
                observed = db.execute("SELECT model,version FROM fingerprints WHERE scope=?", (self.scope,)).fetchone()
                self.fingerprint = tuple(observed)
                if self.fingerprint != fingerprint:
                    response.error = "model_mismatch"
                    db.execute("INSERT OR IGNORE INTO stop VALUES(1,'provider_fingerprint_changed')")
            result = db.execute("""
                UPDATE calls SET micro=?,model=?,fingerprint=?,prompt_hash=?,tokens_in=?,tokens_out=?,
                       latency_ms=?,status=?,billable_known=? WHERE id=? AND status='reserved'
            """, (micro,*fingerprint,response.prompt_hash,response.tokens_in,response.tokens_out,
                  response.latency_ms,response.error or "ok",int(known),ticket))
            if result.rowcount != 1:
                raise RuntimeError("请求账本重复结算")
        return str(Decimal(micro)/1_000_000) if known else None

    def usage(self):
        with self.connect() as db:
            count, spent, known, uncertain = db.execute("""
                SELECT count(*),coalesce(sum(micro),0),coalesce(sum(micro*billable_known),0),
                       coalesce(sum(1-billable_known),0) FROM calls
            """).fetchone()
        return {"calls":count, "unknown_requests":uncertain, "known_peak_estimate_cny":str(Decimal(known)/1_000_000),
                "committed_cny":str(Decimal(spent)/1_000_000),
                "remaining_cny":str(Decimal(self.limit-spent)/1_000_000)}
