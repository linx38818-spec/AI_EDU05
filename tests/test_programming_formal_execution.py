from io import BytesIO
import json
from types import SimpleNamespace
from urllib.error import HTTPError

from fastapi.testclient import TestClient
import pytest

from experiments.ai_edu05.stage10 import evaluate
from experiments.ai_edu05.stage10.wire_audit import WireAudit, WireAuditError, audit_turn
from experiments.ai_edu05.stage11.workbench import create_app
from packages.llm.programming_structured import StructuredOpenAI


def test_model_wire_keeps_original_body_and_never_headers(tmp_path):
    key="test-only-auth-value-0123456789012345"
    settings=SimpleNamespace(endpoint="https://api.deepseek.com",key=key,model="deepseek-flash")
    payload=b'{"model": "deepseek-flash", "usage": {"prompt_tokens": 1}}'

    class FakeOpener:
        def open(self,request,timeout):
            assert request.get_header("Authorization")=="Bearer "+key
            if request.full_url.endswith("/error"):
                raise HTTPError(request.full_url,429,"rate limit",{},BytesIO(key.encode()))
            return BytesIO(payload)

    path=tmp_path/"wire.jsonl"
    client=StructuredOpenAI(settings,opener=FakeOpener(),wire_audit=WireAudit(path,key))
    with pytest.raises(WireAuditError):
        client._post("/chat/completions",{})
    with audit_turn("r1","react","f-123",2,3):
        assert client._post("/chat/completions",{"messages":[]})==json.loads(payload)
        with pytest.raises(HTTPError):
            client._post("/error",{})
    assert key not in path.read_text() and "Authorization" not in path.read_text()
    rows=[json.loads(line) for line in path.read_text().splitlines()]
    assert [row["event"] for row in rows]==["request","response","request","failure"]
    assert rows[0]["exchange_id"]==rows[1]["exchange_id"]
    assert rows[1]["body_text"]==payload.decode()
    assert rows[3]["http_status"]==429 and rows[3]["body_text"]=="[REDACTED]"
    assert {row["run_id"] for row in rows}=={"r1"} and path.stat().st_mode & 0o077==0


def test_stopped_batch_is_not_automatically_retried(monkeypatch):
    states=iter(("batch_limit","spend_or_call_limit","complete"))

    async def simulated(*_):
        return next(states)

    monkeypatch.setattr(evaluate,"experiment",simulated)
    evaluate.execute_batches(SimpleNamespace(continuous=True),None,[],{},[],"development",None,None)
    assert next(states)=="complete"


def test_batch_cannot_continue_after_environment_changes(monkeypatch):
    states=iter(("batch_limit","complete"))

    async def simulated(*_):
        return next(states)

    monkeypatch.setattr(evaluate,"experiment",simulated)
    monkeypatch.setattr(evaluate,"experiment_stamp",lambda *_:{"changed":True})
    with pytest.raises(ValueError,match="执行环境发生变化"):
        evaluate.execute_batches(SimpleNamespace(continuous=True),None,[],{},[],"development",
                                 None,None,stamp={"changed":False})
    assert next(states)=="complete"


def test_incomplete_line_is_saved_separately(tmp_path):
    path=tmp_path/"runs.jsonl"
    row={"scenario":"f-1","repeat":1,"group":"react"}
    torn=b'{"partial":'
    complete=(json.dumps(row)+"\n").encode()
    path.write_bytes(complete+torn)
    assert evaluate.completed_rows(path)==[row]
    assert path.read_bytes()==complete
    assert next(tmp_path.glob("interrupted-*.json.part")).read_bytes()==torn


def test_blind_root_cause_review_exports_only_human_confirmations(tmp_path,monkeypatch):
    monkeypatch.setattr("experiments.ai_edu05.stage11.workbench.secrets.token_urlsafe",lambda _:"local-review")
    file=tmp_path/"diagnosis.csv"
    file.write_text("blind_id,task_id,frozen_root_cause,candidate_evidence\n"
                    "case-a,f-test,example fault,[]\n")
    client=TestClient(create_app(None,tmp_path/"review.sqlite",18767,diagnosis=file),base_url="http://127.0.0.1:18767")
    headers={"X-Review-Token":"local-review"}
    assert client.get("/api/collections",headers=headers).json()["groups"]==["diagnosis"]
    assert client.get("/api/samples/list",headers=headers).status_code==403
    case="/api/diagnosis/case/case-a"
    evidence={"reviewer_id":"R1","matches_frozen_root_cause":"yes","evidence":"Checked verification"}
    assert client.put(case,headers=headers,json={"revision":0,"action":"save","values":evidence}).status_code==200
    assert client.get("/api/diagnosis/export/json",headers=headers).json()==[]
    assert client.put(case,headers=headers,json={"revision":1,"action":"confirm","values":evidence}).status_code==200
    output=client.get("/api/diagnosis/export/json",headers=headers).json()
    assert output[0]["matches_frozen_root_cause"]=="yes"
    assert "group" not in output[0] and "run_id" not in output[0]
