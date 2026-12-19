"""Local-only evidence for formal model requests. Authentication headers never enter the log."""
from base64 import b64encode
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import os
import stat
from threading import Lock
from urllib.error import HTTPError
from uuid import uuid4

from packages.llm.programming_structured import MAX_WIRE_BYTES


class WireAuditError(RuntimeError):
    """Stop the experiment if raw evidence cannot be written."""


_turn = ContextVar("formal_model_turn", default=None)


@contextmanager
def audit_turn(run_id, group, scenario, repeat, turn):
    token = _turn.set(dict(run_id=run_id, group=group, scenario=scenario, repeat=repeat, turn=turn))
    try:
        yield
    finally:
        _turn.reset(token)


class WireAudit:
    def __init__(self, path, key):
        self.path = path
        self.key = key.encode()
        self.lock = Lock()

    def _write(self, ticket, event, **fields):
        row = {**ticket, "event": event, "recorded_at": datetime.now(timezone.utc).isoformat(), **fields}
        try:
            encoded = (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
            if self.key in encoded:
                raise WireAuditError("发现可能的认证字段，停止实验")
            with self.lock:
                fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "ab") as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                        raise WireAuditError("模型原始记录须为本机私有文件")
                    stream.write(encoded)
                    stream.flush()
                    os.fsync(stream.fileno())
        except OSError as error:
            raise WireAuditError("无法保存模型原始记录，停止实验") from error

    def start(self, path, body):
        if _turn.get() is None:
            raise WireAuditError("模型请求缺少实验运行标识")
        ticket = {**_turn.get(), "exchange_id": uuid4().hex}
        self._write(ticket, "request", endpoint_path=path, body=body)
        return ticket

    def _body(self, raw):
        data = raw[:MAX_WIRE_BYTES].replace(self.key, b"[REDACTED]")
        fields = {"truncated":len(raw) > MAX_WIRE_BYTES}
        try:
            fields["body_text"] = data.decode("utf-8")
        except UnicodeDecodeError:
            fields["body_base64"] = b64encode(data).decode("ascii")
        return fields

    def response(self, ticket, raw):
        self._write(ticket, "response", **self._body(raw))

    def failure(self, ticket, error):
        fields = {"error_type": type(error).__name__}
        if isinstance(error, HTTPError):
            fields["http_status"] = error.code
            try:
                raw = error.read(MAX_WIRE_BYTES + 1)
            except OSError:
                fields["body_unavailable"] = True
            else:
                fields.update(self._body(raw))
        self._write(ticket, "failure", **fields)
