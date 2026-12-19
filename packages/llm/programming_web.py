"""网页真模型配置与持久预算。每次请求先按最坏额度登记。"""

from decimal import Decimal
from os import getenv
from pathlib import Path
import sqlite3

from .programming_structured import MAX_INPUT_RESERVE, MAX_OUTPUT, ModelBudget, ModelSettings, StructuredOpenAI


class DurableWebBudget(ModelBudget):
    def __init__(self, settings, path):
        super().__init__(settings)
        self.path = path
        # 账本保存预算信息，不保存凭据、提示或用户数据。
        if not path.exists():
            try:
                path.touch(mode=0o600, exist_ok=False)
            except FileExistsError:
                pass
        if not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077:
            raise ValueError("预算账本须为仅当前账户可访问的文件。")
        with sqlite3.connect(path) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS model_reservation ("
                         "id INTEGER PRIMARY KEY, currency TEXT NOT NULL, amount TEXT NOT NULL)")

    def reserve(self):
        return self.reserve_batch(1)

    def reserve_batch(self, calls):
        """一次事务预留全部席位，配对实验不会与网页争抢半套预算。"""
        if type(calls) is not int or not 1 <= calls <= self.settings.call_limit:
            return None
        unit = self.settings.cost(MAX_INPUT_RESERVE, MAX_OUTPUT)
        charge = calls * unit
        try:
            with sqlite3.connect(self.path, timeout=2) as conn:
                conn.execute("BEGIN IMMEDIATE")
                rows = conn.execute("SELECT currency, amount FROM model_reservation").fetchall()
                if (len(rows) + calls > self.settings.call_limit
                        or any(currency != self.settings.currency for currency, _ in rows)
                        or sum((Decimal(amount) for _, amount in rows), Decimal(0)) + charge > self.settings.budget):
                    return None
                conn.executemany("INSERT INTO model_reservation(currency,amount) VALUES (?,?)",
                                 [(self.settings.currency, str(unit))] * calls)
        except (sqlite3.Error, ArithmeticError):
            return None
        return charge

    def settle(self, reserve, response):
        if not getattr(response, "usage_known", False):
            return None
        return str(self.settings.cost(response.tokens_in, response.tokens_out))


def configured_web_model():
    if getenv("AIEDU05_WEB_MODEL") != "deepseek":
        return None
    settings = ModelSettings.from_env(getenv("AIEDU05_WEB_APPROVED_BUDGET"),
                                      int(getenv("AIEDU05_WEB_CALL_LIMIT", "0")))
    if settings.endpoint.rstrip("/") != "https://api.deepseek.com":
        raise ValueError("网页真实模式须使用 DeepSeek 官方端点。")
    raw = getenv("AIEDU05_WEB_LEDGER")
    if not raw or not Path(raw).is_absolute():
        raise ValueError("须配置固定预算账本的绝对路径。")
    try:
        budget = DurableWebBudget(settings, Path(raw))
    except sqlite3.Error:
        raise ValueError("预算账本暂时不可用。") from None
    return StructuredOpenAI(settings), budget
