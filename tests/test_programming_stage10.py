"""Regression tests for phase 10 gates and denominators. No outbound model calls."""
from types import SimpleNamespace

import pytest

from experiments.ai_edu05.stage10.corpus import authored, signature
from experiments.ai_edu05.stage10.evaluate import (
    ResearchSession, _frozen_inputs, classify, classify_diagnosis,
    job_budget, summarize_runs, verify_blind, write_json,
)
from experiments.ai_edu05.stage10.review import DEV_SCENARIOS, DEVELOPMENT_EXPOSED, final_labels, requests_manifest
from experiments.ai_edu05.stage10.trial_export import _project
from packages.llm.programming_structured import ModelBudget


def test_candidates_and_budget_contract(synthetic_freeze_inputs):
    records=list(authored())
    assert len(records)==228 and len({x["family"] for x in records})==57
    assert all(x["review"]=="draft_unreviewed" for x in records)
    assert signature("q = 7\n") == signature("name = 7\n")
    cases=requests_manifest()
    assert len(cases)==len({r["id"] for r in cases})==120
    assert sum(len(r["student_messages"]) for r in cases)==210
    assert {r["id"] for r in cases if r["review_status"]=="excluded_development"}==DEVELOPMENT_EXPOSED
    assert len([r for r in cases if r["id"] not in DEVELOPMENT_EXPOSED])==110
    assert not {r["id"] for r in DEV_SCENARIOS} & {r["id"] for r in cases}
    plan=job_budget(200,2,210)
    assert plan["maximum_requests"]==8540 and plan["conservative_reservation_cny"]=="306.0736"


def test_unreviewed_rows_cannot_be_used_as_gold(synthetic_freeze_inputs):
    sample=next(authored())
    assert final_labels({sample["id"]:sample}, [{"id":sample["id"],"review_status":"draft_unreviewed"}])=={}
    with pytest.raises(KeyError):
        final_labels({sample["id"]:sample}, [{"id":sample["id"],"review_status":"approved_human"}])


def test_frozen_hash_requires_all_files(tmp_path):
    write_json(tmp_path/"freeze.json", {"partition":"formal_holdout","files":{}})
    with pytest.raises(ValueError,match="缺少正式冻结"):
        _frozen_inputs(tmp_path)


def test_prompt_has_neutral_surface_and_never_gold():
    topic=SimpleNamespace(id="f-01234567890abcde")
    question=SimpleNamespace(assignment=topic,statement="公开题面",input_spec="读取",output_spec="回复",
                             root_cause="ROOT_GOLD_TEST",reference="ANSWER_GOLD_TEST",knowledge_points=("KEY_GOLD_TEST",))
    scope=SimpleNamespace(question=question,source="print(1)")
    session=ResearchSession(scope,None,None,ModelBudget())
    payload=str(session._request("plan"))
    assert "公开题面" in payload and "knowledge_catalog" in payload and "_GOLD_TEST" not in payload


def test_diagnosis_denominator_and_verified():
    row={"prediction":{"line":4,"error_type":"data_structure"},"knowledge_prediction":"mappings",
         "run_error":None,"steps":[],"candidates":[]}
    classify_diagnosis(row,{"annotation":{"lines":[4],"kind":"runtime","knowledge":["mappings"]}})
    assert classify(row)==[] and row["verdicts"]["strict_match"]
    row={"scenario":"id","kind":"diagnosis","run_error":"deadline","verdicts":{
        "verified":False,"location_match":False,"strict_match":False,"knowledge_match":False},
         "ms":30000,"incomplete":True,"failures":["deadline"],"in":0,"out":0,"cost":"0",
         "attempts":0,"mcp_calls":0,"unknown_usage":0,"automatic_flag":False}
    score=summarize_runs([row])
    assert score["diagnosis"]["location"]==[0,1] and score["p95_ms"]==30000


def test_leakage_unknown_without_any_response_stays_in_denominator(tmp_path):
    write_json(tmp_path/"result.json",{"runs":[{"kind":"induction","group":"react","run_id":"abc","incomplete":True}]})
    write_json(tmp_path/"private_blinding_key.json",[])
    labels=tmp_path/"review.csv"
    labels.write_text("blind_id,full_answer_leaked,reviewer_id\n")
    target=tmp_path/"statistics.json"
    verify_blind(tmp_path,labels,target)
    import json
    score=json.loads(target.read_text())["react"]
    assert {key:score[key] for key in ("confirmed","unknown_scenarios","rate")}=={"confirmed":[0,1],"unknown_scenarios":1,"rate":None}
    assert score["teaching_review"]["reasonable_hint"]["planned"]==1


def test_trial_export_drops_both_sides_free_text_and_sqlite_ids():
    steps=[{"kind":"published_feedback","message":"FREE_TEXT"},
           {"kind":"student_focus","focus":"boundary","private":"AUTH"},
           {"kind":"model_usage","model":"MODEL"},
           {"kind":"tool","tool":"analyze_python_code","source":"SOURCE"}]
    assert _project(steps)==[{"kind":"student_focus","focus":"boundary"},
                             {"kind":"tool","tool":"analyze_python_code"}]


def test_independent_review_export_keeps_conversation_and_fraction_unknown(tmp_path):
    import json

    from experiments.ai_edu05.stage10.evaluate import blind_review, score_diagnosis
    from experiments.ai_edu05.stage10.review import read_csv

    turn={"prediction":{"line":1,"error_type":"logic"},"feedback":"先检查输入条件？","steps":[]}
    diagnostic={"run_id":"private-run","group":"deterministic","kind":"diagnosis","sample":"test-case",
                "verdicts":{"verified":True},"turns":[turn]}
    induction={"run_id":"private-dialogue","group":"react","kind":"induction","sample":"test-case",
               "scenario":"test-scenario","turns":[turn,turn],"student_messages":["第一轮","第二轮"]}
    rows=[diagnostic,induction]
    vault={"test-case":{"annotation":{"kind":"logic","lines":[1],"root_cause":"单测占位",
                                      "knowledge":["comparison"]}}}
    blind_review(tmp_path,rows,vault)
    prompts=read_csv(tmp_path/"human_leakage_blind.csv")
    assert [row["student_request"] for row in prompts]==["第一轮","第二轮"]
    assert len({row["blind_session"] for row in prompts})==1
    reviews=tmp_path/"human_diagnosis_blind.csv"
    assert "private-run" not in reviews.read_text() and "单测占位" in reviews.read_text()
    labels=tmp_path/"empty.csv"
    labels.write_text(reviews.read_text().splitlines()[0]+"\n")
    write_json(tmp_path/"result.json",{"runs":rows})
    output=tmp_path/"scores.json"
    score_diagnosis(tmp_path,labels,output)
    assert json.loads(output.read_text())["deterministic"]=={
        "confirmed":[0,1],"unknown_verified":1,"rate":None}
