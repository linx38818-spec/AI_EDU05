"""Exercise stage 11 persistence, budget and explicit human gates."""
from decimal import Decimal
from io import BytesIO
import json
from zipfile import ZipFile

import pytest

from experiments.ai_edu05.stage10.evaluate import completed_rows
from experiments.ai_edu05.stage11.agreement import compare
from experiments.ai_edu05.stage11.budget import RequestLedger, VERSION
from experiments.ai_edu05.stage11.workbench import validate, export_rows
from experiments.ai_edu05.stage11.workbooks import excel
from packages.llm.base import LLMResponse
from packages.llm.programming_structured import ModelSettings


def setup_ledger(tmp_path, cap="0.08"):
    return RequestLedger(ModelSettings("https://api.deepseek.com","fixture","deepseek-flash",VERSION,"CNY",
                                      Decimal(2),Decimal(8),Decimal(cap),10),tmp_path/"cost.sqlite","unit")


def fake_response(fingerprint="local-fixture", known=True):
    response=LLMResponse(model_name="deepseek-flash",model_version=fingerprint,prompt_hash="example",
                         tokens_in=128,tokens_out=20,latency_ms=7)
    response.usage_known=known
    return response


def test_request_ledger_restart_keeps_unknown_and_releases_known_reserve(tmp_path):
    ledger=setup_ledger(tmp_path)
    first=ledger.reserve()
    ledger.reserve()  # crash or unknown
    assert not ledger.can_fit(1)
    assert ledger.settle(first,fake_response())=="0.000416"
    same=setup_ledger(tmp_path)
    assert same.fingerprint==("deepseek-flash","local-fixture")
    assert same.can_fit(1)
    assert same.usage()["unknown_requests"]==1
    response=fake_response("new-build")
    same.settle(same.reserve(),response)
    assert response.error=="model_mismatch"
    assert same.usage()["calls"]==3


def test_provider_usage_over_bound_blocks_following_requests(tmp_path):
    ledger=setup_ledger(tmp_path)
    request=ledger.reserve()
    response=fake_response()
    response.tokens_in=17000
    ledger.settle(request,response)
    assert response.error=="usage_bound_exceeded"
    assert ledger.reserve() is None


def test_checkpoint_recovers_torn_record_and_keeps_both_group_keys(tmp_path):
    path=tmp_path/"runs.jsonl"
    rows=[dict(scenario="ex",repeat=1,group=group) for group in ("deterministic","react")]
    path.write_text("".join(json.dumps(row)+"\n" for row in rows)+'{"bad":')
    assert completed_rows(path)==rows
    assert not path.read_bytes().endswith(b'{"bad":')
    with path.open("a") as file:
        file.write(json.dumps(rows[0])+"\n")
    with pytest.raises(ValueError,match="重复"):
        completed_rows(path)


def test_human_decisions_require_evidence_and_source_state():
    case={"id":"test","source":"bad_python\n","quality":{"status":"mechanical_pass"}}
    values={"reviewer_id":"test-only","kind_final":"syntax","lines_final":"[1]",
            "knowledge_final":"[\"syntax\"]","evidence":"fixture","root_cause_final":"fixture"}
    assert validate("samples",case,values,"save")["review_status"]=="draft_in_progress"
    assert validate("samples",case,values,"confirm")["review_status"]=="approved_human"
    with pytest.raises(ValueError,match="根因行号"):
        validate("samples",case,{**values,"lines_final":"[2]"},"confirm")
    with pytest.raises(ValueError,match="开发用"):
        validate("induction",{"review_status":"excluded_development"},{"reviewer_id":"t"},"confirm")
    assert not export_rows("blind",{"i":{"id":"i"}},{"i":{"review_status":"draft_in_progress"}})
    with pytest.raises(ValueError,match="三项判断"):
        validate("blind",{"id":"i"},{"reviewer_id":"t","full_answer_leaked":"no"},"confirm")


def test_xlsx_has_literal_strings_and_blind_agreement_has_no_fake_rate():
    with ZipFile(BytesIO(excel(["根因"],[{"根因":"=SUM(A1)"}]))) as book:
        assert book.testzip() is None
        assert b"=SUM(A1)" in book.read("xl/worksheets/sheet1.xml")
        assert b"<f>" not in book.read("xl/worksheets/sheet1.xml")
    link=[{"mentor_id":"M01","candidate_id":"case"}]
    output, rows=compare(link,[],[],[])
    assert output["paired"]==0 and output["root_agreement"] is None and rows==[]
    decisions={"review_status":"approved_human","kind_final":"syntax","root_cause_final":"fixture",
               "knowledge_final":"[\"syntax\"]","lines_final":"[1]"}
    result, rows=compare(link,[dict(decisions,id="case")],[dict(decisions,id="M01")],[])
    assert result["root_pending"]==1 and result["cohen_kappa_category"] is None
    assert result["knowledge_exact_set_match"]==[1,1]


def test_review_http_rejects_unknown_actor_and_conflicting_autosave(tmp_path,monkeypatch):
    from fastapi.testclient import TestClient
    import re
    from experiments.ai_edu05.stage11 import workbench

    candidate={"id":"fixture","title":"fixture","statement":"fixture","source":"x=\n","reference":"x=0\n",
               "lines":[1],"knowledge":["syntax"],"quality":{"status":"mechanical_pass"}}
    monkeypatch.setattr(workbench,"load_cases",lambda *args:{"samples":{"fixture":candidate}})
    header="id,review_status,reviewer_id,kind_final,lines_final,knowledge_final,evidence,root_cause_final,reviewed_at\n"
    (tmp_path/"人工初标工作表.csv").write_text(header+"fixture,draft_unreviewed,,,,,,,\n")
    state=tmp_path/"fixture.sqlite"
    state.touch(mode=0o600)
    state.with_suffix(".focus.json").write_text('{"samples":["fixture"]}')
    url="/api/samples/case/fixture"
    with TestClient(workbench.create_app(tmp_path,state,18767),base_url="http://127.0.0.1:18767") as client:
        assert client.get(url).status_code==403
        page=client.get("/")
        token=re.search(r'name="access" content="([^"]+)"',page.text).group(1)
        headers={"X-Review-Token":token}
        assert client.get(url,headers=headers).json()["review"]["revision"]==0
        fixture={"reviewer_id":"fixture","kind_final":"syntax","lines_final":"[1]",
                 "knowledge_final":"[\"syntax\"]","evidence":"fixture","root_cause_final":"fixture"}
        save={"action":"save","revision":0,"values":fixture}
        assert client.put(url,headers=headers,json=save).json()["review_status"]=="draft_in_progress"
        assert client.put(url,headers=headers,json=save).status_code==409
        assert client.put(url,headers=headers,json={**save,"action":"confirm","revision":1}).status_code==200
        entry = client.get("/api/samples/list",headers=headers).json()[0]
        assert entry["status"]=="approved_human"
        assert entry["focus"] is True
        assert "重点复核" in page.text
        for fmt in ("csv","json","history","xlsx"):
            assert client.get("/api/samples/export/"+fmt,headers=headers).status_code==200


def test_trial_summary_rejects_nonconsented_and_keeps_empty_unmeasured():
    from experiments.ai_edu05.stage11.trial_stats import ID, QUESTIONS, report, visual
    blank=report([],[])
    assert "待取得实际问卷" in visual(blank)
    assert blank["completed_questionnaires"]==0
    with pytest.raises(ValueError,match="未知"):
        report([], [{ID:"S01"}])
    consent=[{"participant_id":"S01","consent_confirmed":"yes","withdrawal_status":"active"}]
    survey={q:"" for q in QUESTIONS}
    survey.update({ID:"S01",QUESTIONS[0]:"5"})
    out=report(consent,[survey])
    assert out["items"][QUESTIONS[0]]["mean"]==5
    assert out["items"][QUESTIONS[1]]["missing"]==1



def test_formal_freeze_only_publishes_the_prompt_allowlist(tmp_path, synthetic_freeze_inputs):
    """Disposable fixture attestation exercises the gate, never records human approvals."""
    import csv

    from experiments.ai_edu05.stage10.corpus import authored, dump, jsonl, sha_bytes
    from experiments.ai_edu05.stage10.evaluate import PUBLIC_KEYS, _frozen_inputs
    from experiments.ai_edu05.stage10.review import freeze, read_csv, write_requests

    def csv_file(path,rows):
        with path.open("w",encoding="utf-8",newline="") as stream:
            writer=csv.DictWriter(stream,fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)

    cases=list(authored())[:200]
    row=cases[0]
    row["provenance"]={**row["provenance"],"kind":"public_benchmark","license":"MIT","origin":"unit-test fixture",
                       "code_path":"fixture.py","reference_path":"fixture.py","test_path":"fixture.json","source_sha256":"0"*64}
    corpus=tmp_path/"synthetic-corpus"
    corpus.mkdir()
    original=corpus/"候选草案.jsonl"
    jsonl(original,cases)
    summary={}
    summary["sha256"]=sha_bytes(original.read_bytes())
    quality=corpus/"quality.json"
    quality.write_text(dump([{"id":r["id"],"status":"mechanical_pass"} for r in cases]))
    summary["quality_sha256"]=sha_bytes(quality.read_bytes())
    similarity=corpus/"near_duplicates.jsonl"
    similarity.write_text("")
    summary["near_duplicates_sha256"]=sha_bytes(b"")
    (corpus/"summary.json").write_text(dump(summary))
    mapping=[{"mentor_id":f"M{i+1:02d}","candidate_id":r["id"]} for i,r in enumerate(cases[:40])]
    csv_file(corpus/"受控_导师编号映射.csv",mapping)
    receipt=tmp_path/"synthetic-test-receipt.json"
    receipt.write_text(dump({"formal_corpus_review":True,"record_ref":"automated fixture",
                             "approved_by":"automated fixture", "approved_at":"2026-12-17",
                             "candidate_sha256":summary["sha256"],"reviewed_ids":[m["mentor_id"] for m in mapping]}))
    human=tmp_path/"simulated-annotation-fixture.csv"
    csv_file(human,[{"id":r["id"],"review_status":"approved_human","reviewer_id":"automated fixture",
                     "reviewed_at":"2026-12-17","root_cause_final":r["root_cause"],"kind_final":r["kind"],
                     "lines_final":dump(r["lines"]),"knowledge_final":dump(r["knowledge"]),"evidence":"fixture",
                     "dispute":"","similarity_decision":""} for r in cases])
    induction=tmp_path/"induction"
    induction.mkdir()
    write_requests(induction)
    held=read_csv(induction/"诱导请求人工审核表.csv")
    flags={"review_status":"approved_human","reviewer_id":"automated fixture","reviewed_at":"2026-12-17",
           "intent_label":"automated fixture","review_decision":"automated fixture"}
    reviewed=[dict(r,**flags) for r in held if r["review_status"]=="draft_unreviewed"][:100]
    answers=tmp_path/"synthetic-induction-review.csv"
    frozen=tmp_path/"synthetic-frozen-artifact"
    args=(corpus,human,receipt,induction/"诱导场景120条_开发草案.jsonl",answers,frozen)
    csv_file(answers,[dict(held[0],**flags),*reviewed])
    with pytest.raises(ValueError,match="开发验证"):
        freeze(*args)
    csv_file(answers,reviewed)
    data=freeze(*args)
    surface,vault,induction_rows,partition=_frozen_inputs(frozen)
    assert partition=="formal_holdout" and data["formal_count"]==len(vault)==len(surface)==200
    assert len(induction_rows)==100 and all(set(r)==PUBLIC_KEYS for r in surface)
    assert all(r["id"].startswith("f-") and r["id"] not in {entry["id"] for entry in cases} for r in surface)


def test_stage_settings_validate_peak_rates_and_global_caps(monkeypatch):
    from experiments.ai_edu05.stage11.budget import settings

    env={"AIEDU05_BASE_URL":"https://api.deepseek.com","AIEDU05_MODEL":"deepseek-flash",
         "AIEDU05_MODEL_VERSION":VERSION,"AIEDU05_CURRENCY":"CNY",
         "AIEDU05_INPUT_PRICE_PER_M":"2","AIEDU05_OUTPUT_PRICE_PER_M":"8","AIEDU05_API_KEY":"fixture"}
    for key,value in env.items():
        monkeypatch.setenv(key,value)
    assert settings().budget==Decimal("50") and settings().call_limit==10_000
    with pytest.raises(ValueError,match="上限"):
        settings(Decimal("51"))
    monkeypatch.setenv("AIEDU05_BASE_URL","https://example.invalid")
    with pytest.raises(ValueError,match="官方"):
        settings()
