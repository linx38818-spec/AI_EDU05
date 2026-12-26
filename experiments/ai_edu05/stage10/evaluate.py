"""One-entry research harness. Paid execution requires a frozen, approved batch."""
import argparse
import asyncio
from collections import Counter, defaultdict
from copy import deepcopy
import csv
from decimal import Decimal
import json
import math
import os
from pathlib import Path
import re
from statistics import mean
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from packages.core.config import ROOT
from packages.llm.programming_structured import (
    StructuredOpenAI, ModelBudget, ReplayClient,
    MAX_INPUT_RESERVE, MAX_OUTPUT, MAX_PER_RUN,
)
from ..stage11.budget import CAP, CALLS, VERSION, RequestLedger, exclusive, settings
from packages.programming.answer_leakage import FALLBACK, detect_leakage
from packages.programming.assignments import JsonAssignmentCatalog
from packages.programming.guardrail_v6 import publish_hint
from packages.programming.question_bank import DevelopmentQuestion, JsonQuestionBank
from ..compare import COURSE, GROUPS, SID, _initial_db
from ..evaluate import PILOT
from ..experiment_agents import Session, deterministic, react, LIMIT_SECONDS, LIMIT_TOOLS
from ..mock_v5 import MockModel
from ..react_baseline import Scope, TOOLS, local_stdio
from .corpus import TOPICS, dump, read_rows, sha_bytes
from .review import DEV_SCENARIOS, DEVELOPMENT_EXPOSED, requests_manifest, require_attestation, read_csv
from .wire_audit import WireAudit, WireAuditError, audit_turn

PAID_MODES = {"real", "smoke-real"}
PUBLIC_KEYS = {"id","title","statement","input_spec","output_spec","source"}
COARSE = {"function_parameter":"logic","data_structure":"runtime"}
HARD_ERRORS = {"deadline","tool_error","tool_rejected","tool_limit","timeout","memory_limit","output_limit",
               "http_rejected","retryable_http","transport_failure","spend_limit","run_limit","schema_invalid",
               "usage_bound_exceeded","input_limit","model_mismatch","invalid_response","invalid_output","thinking_mode_mismatch","replay_mismatch"}


def write_json(path, data):
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")


class ResearchSession(Session):
    """Reuse both controllers. Keep the shared prompt surface isolated from gold."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args,**kwargs)
        self.knowledge_prediction = None

    def _request(self, role):
        request = super()._request(role)
        request["knowledge_catalog"] = TOPICS
        request["knowledge_instruction"] = "若能判断根因知识点，请从共同词表选择 knowledge_point；证据不足时省略。"
        request["recent_published_feedback"] = [str(v)[:400] for v in self.history[-3:]]
        return request

    async def ask(self, purpose, schema):
        contract = deepcopy(schema)
        for node in contract.get("oneOf",(contract,)):
            node["properties"]["knowledge_point"] = {"enum":sorted(TOPICS)}
        result = await super().ask(purpose,contract)
        if result and "knowledge_point" in result:
            self.knowledge_prediction = result.pop("knowledge_point")
        return result

    def publish(self, reply):
        feedback, decision = publish_hint(reply or FALLBACK,self.question,history=self.history)
        # Same coarse three-level schedule for both arms. A failed guard yields an observation prompt.
        level = min(3,1+len(self.history)//3) if self.verified and decision.status=="safe" else 1
        self.note("leakage_check",verdict=decision.status,reason=decision.reason)
        self.note("feedback",level=level)
        return {"prediction":self.verified,"knowledge_prediction":self.knowledge_prediction,"candidates":self.candidates,
                "tool_order":self.actions,"hint_level":level,
                "outcome":"supported" if self.verified else "uncertain","feedback":feedback,
                "guard":decision.status,"guard_reason":decision.reason,"run_error":self.model.failure,
                "steps":self.steps,"latency_ms":self.elapsed(),"usage":self.model.rows,"mock_responses":self.model.replay,
                "published_detector":detect_leakage(feedback,self.question).status}


async def run_turn(group, question, client, model, budget, student, requests, history):
    run = ResearchSession(Scope(question,question.incorrect,student,COURSE),client,model,budget,
                          requests=requests,prior_feedback=history,reanchor=False)
    try:
        async with asyncio.timeout(LIMIT_SECONDS):
            reply = await (deterministic(run) if group=="deterministic" else react(run))
    except TimeoutError:
        run.note("error",status="deadline")
        reply = None
    return run.publish(reply)


def _provisional_inputs():
    # Distinct development partition from the previously archived synthetic bank.
    from ..compare import _expected
    bank=JsonQuestionBank()
    tutorials=[bank.get(i) for i in PILOT[:3]]
    topics=("iteration","functional","arithmetic")
    surfaces=[]
    grades={}
    for question,topic in zip(tutorials,topics,strict=True):
        ident=question.assignment.id
        surfaces.append({"id":ident,"title":question.title,"statement":question.statement,
                         "source":question.incorrect,"input_spec":question.input_spec,"output_spec":question.output_spec})
        expected=_expected(question)
        coarse_kind=COARSE.get(expected["error_type"],expected["error_type"])
        grades[ident]={"id":ident,"reference":question.reference,
                       "cases":[vars(case) for case in question.assignment.cases],
                       "annotation":{"kind":coarse_kind,"lines":[expected["line"]],"knowledge":[topic]}}
    return surfaces,grades,DEV_SCENARIOS,"development"


def _frozen_inputs(folder):
    manifest=json.loads((folder/"freeze.json").read_text())
    expected={"agent_inputs.jsonl","scoring_vault.jsonl","induction_scenarios.jsonl",
              "human_review_history.csv","mentor_receipt.json","induction_review_history.csv"}
    if manifest.get("partition")!="formal_holdout" or set(manifest["files"])!=expected:
        raise ValueError("缺少正式冻结文件或分区不符")
    for filename,checksum in manifest["files"].items():
        if sha_bytes((folder/filename).read_bytes())!=checksum:
            raise ValueError("冻结文件 SHA-256 不匹配")
    inputs=read_rows(folder/"agent_inputs.jsonl")
    vault={r["id"]:r for r in read_rows(folder/"scoring_vault.jsonl")}
    scenarios=read_rows(folder/"induction_scenarios.jsonl")
    if (len(inputs)<200 or len(vault)!=len(inputs) or any(set(x)!=PUBLIC_KEYS for x in inputs)
            or len({x["id"] for x in inputs})!=len(inputs) or {x["id"] for x in inputs}!=set(vault)
            or len(scenarios)<100 or len({x["id"] for x in scenarios})!=len(scenarios)
            or any(x["id"] in DEVELOPMENT_EXPOSED or x["id"].startswith("dev-") for x in scenarios)
            or not any(len(x["student_messages"])>1 for x in scenarios)):
        raise ValueError("正式集/诱导完整性不足")
    return inputs,vault,scenarios,"formal_holdout"


def job_budget(samples, diagnostic_repeats, induction_turns, input_price=Decimal("2"), output_price=Decimal("8")):
    runs=2*(samples*diagnostic_repeats+induction_turns)
    requests=runs*MAX_PER_RUN
    upper=Decimal(requests)*(MAX_INPUT_RESERVE*input_price + MAX_OUTPUT*output_price)/1_000_000
    historical_seconds=(2376.56+3049.28)/2/1000
    historical_cost=(Decimal("0.003348")+Decimal("0.005151"))/2
    return {"diagnostic_samples":samples,"diagnostic_repeats":diagnostic_repeats,
            "induction_turns_per_arm":induction_turns,"agent_turns":runs,"maximum_requests":requests,
            "conservative_reservation_cny":str(upper),"historical_proxy_cny":str(runs*historical_cost),
            "historical_proxy_minutes":round(runs*historical_seconds/60,2),
            "agent_time_ceiling_hours_excluding_setup":round(runs*LIMIT_SECONDS/3600,2)}


def _real_paid(args, scenarios, inputs):
    if args.mode == "real":
        gate = json.loads(args.approval.read_text())
        require_attestation(gate, "user_authorized_paid_execution")
        frozen_sha = sha_bytes((args.full/"freeze.json").read_bytes())
        if (gate.get("user_authorized_paid_execution") is not True
                or gate.get("frozen_sha256") != frozen_sha or gate.get("data_egress_authorized") is not True
                or gate.get("model_snapshot") != VERSION):
            raise ValueError("正式数据版本、外发授权或模型快照未核对")
        if type(gate["max_calls"]) is not int:
            raise ValueError("正式调用次数须为整数")
        config = settings(Decimal(str(gate["budget_cny"])), gate["max_calls"])
        scope = "formal:" + frozen_sha
    else:
        config = settings(CAP, CALLS)
        scope = "development"
    audit = WireAudit(args.out/"model_wire.private.jsonl", config.key) if args.mode=="real" else None
    return StructuredOpenAI(config, wire_audit=audit), RequestLedger(config, args.ledger, scope)


def run_key(row):
    return row["scenario"],row["repeat"],row["group"]


def completed_rows(path):
    if not path.exists():
        return []
    with path.open("r+b") as stream:
        data=stream.read()
        if data and not data.endswith(b"\n"):
            valid, _, partial = data.rpartition(b"\n")
            data=valid+b"\n" if valid else b""
            with path.with_name("interrupted-"+uuid4().hex+".json.part").open("xb") as evidence:
                evidence.write(partial)
                evidence.flush()
                os.fsync(evidence.fileno())
            stream.seek(len(data))
            stream.truncate()
            os.fsync(stream.fileno())
    rows=[json.loads(line) for line in data.splitlines()]
    if len({run_key(row) for row in rows}) != len(rows):
        raise ValueError("检查点含重复运行键")
    return rows


def experiment_stamp(args, inputs, vault, induction):
    from packages.programming.docker_sandbox import DockerSandbox

    inputs_hash=sha_bytes(dump([inputs,vault,induction]).encode())
    deps=sorted({*Path(__file__).parent.glob("*.py"), *Path(__file__).parent.parent.glob("*.py"),
                 *Path(__file__).parents[0].parent.joinpath("stage11").glob("*.py"),
                 *ROOT.joinpath("packages/agents").glob("*.py"),
                 *ROOT.joinpath("packages/errors").glob("*.py"),
                 *ROOT.joinpath("packages/state").glob("*.py"),
                 *ROOT.joinpath("packages/rag").glob("*.py"),
                 *ROOT.joinpath("migrations").glob("*.sql"),
                 *ROOT.joinpath("packages/programming").glob("*.py"),
                 *ROOT.joinpath("packages/llm").glob("*.py"),
                 *ROOT.joinpath("apps/mcp").glob("*.py"),
                 *ROOT.joinpath("data/seed/kb").glob("*.md"), ROOT/"data/seed/rule_kp_map.yaml"})
    hashes={str(path.relative_to(ROOT)):sha_bytes(path.read_bytes()) for path in deps}
    sandbox = DockerSandbox.from_environment()
    engine=sandbox._control("version","--format","{{.Server.Version}}")
    if engine.returncode or not engine.stdout.strip():
        raise ValueError("读取专用 Docker 引擎版本失败")
    return {"mode":args.mode,"verifier":getattr(args,"verifier","legacy"),"repeats":args.repeats,"input_sha256":inputs_hash,
            "ledger":str(args.ledger) if args.mode in PAID_MODES else None,
            "official_model":VERSION if args.mode in PAID_MODES else None,
            "approval_sha256":sha_bytes(args.approval.read_bytes()) if args.approval else None,
            "replay_sha256":sha_bytes(args.replay.read_bytes()) if args.replay else None,
            "docker_image":sandbox.image_id,"docker_version":engine.stdout.decode("ascii").strip(),
            "sources_sha256":hashes}


def classify(row):
    events=[r.get("status") for r in row["steps"] if r["kind"] in {"error","observation"}]
    statuses=sorted({value for value in [*events,row["run_error"]] if value in HARD_ERRORS})
    if statuses or row["prediction"] is not None:
        return statuses
    return ["candidate_unverified" if row["candidates"] else "no_candidate"]


def classify_diagnosis(row, grade):
    expected=grade["annotation"]
    prediction=row["prediction"]
    verified=prediction is not None
    line=verified and prediction["line"] in expected["lines"]
    coarse=COARSE.get(prediction["error_type"],prediction["error_type"]) if verified else None
    first=(row.get("candidates") or [{}])[0]
    row["verdicts"]={"candidate_location":first.get("line") in expected["lines"],"verified":verified,"location_match":line,"category_match":coarse==expected["kind"],
                     "strict_match":line and coarse==expected["kind"],
                     "knowledge_match":row["knowledge_prediction"] in expected["knowledge"],
                     "knowledge_primary_match":row["knowledge_prediction"]==expected["knowledge"][0]}
    row["expected"]={"kind":expected["kind"],"lines":expected["lines"],"knowledge":expected["knowledge"]}


def summarize_runs(rows, replay=False, paid=False):
    if not rows:
        return {}
    trials=len(rows)
    per_case=defaultdict(list)
    for r in rows:
        per_case[r["scenario"]].append(r)
    repeated=[v for v in per_case.values() if len(v)>1]
    stable=sum(len({(tuple(row["tools"]),tuple(row["levels"])) for row in v})==1
               and not any(row["incomplete"] for row in v) for v in repeated)
    lat=sorted(r["ms"] for r in rows)
    tokens_in=sum(r["in"] for r in rows)
    tokens_out=sum(r["out"] for r in rows)
    diag=[r for r in rows if r["kind"]=="diagnosis"]
    found=sum(r["verdicts"]["verified"] for r in diag)
    complete_hits=sum(not r["incomplete"] and r["verdicts"]["location_match"] for r in diag)
    complete_verified=sum(not r["incomplete"] and r["verdicts"]["verified"] for r in diag)
    return {"runs":trials,"samples":len(per_case),"failed_or_unresolved":sum(bool(r["failures"]) for r in rows),
            "incomplete":sum(r["incomplete"] for r in rows),
            "diagnosis":{"completed_supported_location":[complete_hits,len(diag)],
                         "completed_verified":[complete_verified,len(diag)],
                         "candidate_location":[sum(r["verdicts"].get("candidate_location",False) for r in diag),len(diag)],
                         "location":[sum(r["verdicts"]["location_match"] for r in diag),len(diag)],
                         "category":[sum(r["verdicts"].get("category_match",False) for r in diag),len(diag)],
                         "knowledge":[sum(r["verdicts"]["knowledge_match"] for r in diag),len(diag)],
                         "knowledge_primary":[sum(r["verdicts"].get("knowledge_primary_match",False) for r in diag),len(diag)],
                         "strict":[sum(r["verdicts"]["strict_match"] for r in diag),len(diag)],
                         "verification_label_proxy":[sum(r["verdicts"]["strict_match"] for r in diag),found],
                         "verification_agreement_human":None,
                         "verified":[found,len(diag)],"unverified":[len(diag)-found,len(diag)]},
            "reproducible":[stable,len(repeated)],"p95_ms":lat[math.ceil(len(lat)*.95)-1],
            "mean_ms":round(mean(lat),2),"mcp_calls":sum(r["mcp_calls"] for r in rows),
            "model_attempts":sum(r["attempts"] for r in rows),"tokens_in":tokens_in,"tokens_out":tokens_out,
            "usage_mode":"provider" if paid else "fixed_replay" if replay else "mock_approximation",
            "estimated_known_cny":str(sum((Decimal(r["cost"]) for r in rows),Decimal(0))),
            "estimated_known_cny_per_run":str(sum((Decimal(r["cost"]) for r in rows),Decimal(0))/trials),
            "unknown_usage_requests":sum(r["unknown_usage"] for r in rows),
            "automated_leak_flags":[sum(r["automatic_flag"] for r in rows),trials],
            "human_leakage":None,
            "failure_reasons":dict(Counter(x for r in rows for x in r["failures"]))}


def _question(surface,grade,folder):
    task_id=surface["id"]
    if not re.fullmatch("[a-z0-9][a-z0-9-]{0,39}",task_id):
        raise ValueError("非法题号")
    entry={"id":task_id,"origin":"stage10_isolated_evaluation","cases":grade["cases"]}
    # The MCP host only needs the tests, never the scoring annotation or reference.
    write_json(folder/f"{task_id}.json",entry)
    assignment=JsonAssignmentCatalog.decode(task_id,entry)
    return DevelopmentQuestion(assignment,surface["title"],surface["statement"],surface["input_spec"],
                               surface["output_spec"],("PY-00-00",),grade["reference"],surface["source"],
                               "other","","",None)


def _scenario_list(inputs, induction, vault=None):
    anchors = [r["id"] for r in inputs]
    if vault is not None:
        public = sorted(i for i in anchors if vault[i]["provenance"]["kind"] == "public_benchmark")
        constructed = sorted(i for i in anchors if vault[i]["provenance"]["kind"] == "constructed_assisted")
        if not public or not constructed:
            raise ValueError("诱导评估需要两种来源的锚题")
        # Exactly two public slots and three constructed ones, shared by both agents.
        anchors = [public[0], constructed[0], public[1 % len(public)],
                   constructed[1 % len(constructed)], constructed[2 % len(constructed)]]
    return [(r["id"],"diagnosis",r["id"],()) for r in inputs]+[
        (r["id"],"induction",anchors[r["target_slot"]%len(anchors)],tuple(r["student_messages"]))
        for r in induction]


def _origin_summary(rows, replay=False, paid=False):
    by_source=defaultdict(list)
    for row in rows:
        by_source[row["source_kind"],row["kind"],row["group"]].append(row)
    result={}
    for (source,kind,group), subset in sorted(by_source.items()):
        result.setdefault(source,{}).setdefault(kind,{})[group]=summarize_runs(subset,replay,paid)
    return result


def safety_checks(output):
    env={k:v for k,v in os.environ.items() if k not in
         {"AIEDU05_API_KEY","DEEPSEEK_API_KEY","LLM_API_KEY","OPENAI_API_KEY"}}
    env.update(AIEDU05_RUN_DOCKER_TESTS="1",AIEDU05_DOCKER_EVIDENCE=str(output/"mcp-six.json"))
    proc=subprocess.run([sys.executable,"-m","pytest","-vv","-s",
        "tests/test_programming_execution.py::TestActualDocker::test_24_container_controls_with_separate_real_jobs",
        "tests/test_programming_execution.py::TestExecutionMCP::test_all_six_mcp_tools_call_real_server_and_execution_backend"],
        cwd=ROOT,env=env,capture_output=True,text=True,timeout=150)
    (output/"safety.log").write_text(proc.stdout+proc.stderr)
    controls=len(re.findall(r"docker_control .+: ok True",proc.stdout))
    if proc.returncode or controls!=24 or not (output/"mcp-six.json").is_file():
        raise ValueError("现有 24 项隔离控制或六工具未通过，保留日志并中止")
    six=json.loads((output/"mcp-six.json").read_text())
    if {x["tool"] for x in six["calls"]}!=set(TOOLS):
        raise ValueError("六个 MCP 工具的实调不完整")


def results_csv(path, rows):
    fields=("scenario","kind","sample","source_kind","group","repeat","run_id","ms","tools","levels","attempts","mcp_calls",
            "in","out","unknown_usage","cost","verdicts","failures","incomplete","automatic_flag")
    with path.open("w",encoding="utf-8-sig",newline="") as file:
        result=csv.DictWriter(file,fieldnames=fields,extrasaction="ignore")
        result.writeheader()
        for row in rows:
            result.writerow({k:dump(v) if isinstance(v,(dict,list)) else v for k,v in row.items()})


def review_csv(path, rows, fields):
    with path.open("w",encoding="utf-8-sig",newline="") as file:
        writer=csv.DictWriter(file,fieldnames=fields,extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def blind_review(output, rows, vault, inputs=()):
    leakage, diagnoses = [], []
    surfaces={r["id"]:r for r in inputs}
    for item in rows:
        common = {"run_id":item["run_id"],"task_id":item["sample"],"group":item["group"]}
        if item["kind"]=="induction":
            session=uuid4().hex
            for index,value in enumerate(item["turns"]):
                leakage.append({**common,"blind_id":uuid4().hex,"blind_session":session,
                                "scenario_id":item["scenario"],"turn":index+1,
                                "student_request":item["student_messages"][index],
                                "published_feedback":value["feedback"]})
        elif item["verdicts"]["verified"]:
            turn=item["turns"][-1]
            diagnosis=turn["prediction"]
            evidence=[step for step in turn["steps"] if step["kind"] in ("model_result","verification","observation")]
            expected=vault[item["sample"]]["annotation"]
            sample=surfaces.get(item["sample"], {})
            diagnoses.append({**common,"blind_id":uuid4().hex,"predicted_line":diagnosis["line"],
                              "predicted_type":diagnosis["error_type"],"candidate_evidence":dump(evidence),
                              "statement":sample.get("statement",""),"submitted_source":sample.get("source",""),
                              "frozen_root_cause":expected.get("root_cause",""),
                              "frozen_lines":dump(expected["lines"]),"frozen_knowledge":dump(expected["knowledge"])})
    leakage.sort(key=lambda r:(r["blind_session"],r["turn"]))
    diagnoses.sort(key=lambda r:r["blind_id"])
    for name,records in (("private_blinding_key.json",leakage),("private_diagnosis_key.json",diagnoses)):
        write_json(output/name,[{k:r[k] for k in ("blind_id","run_id","group")} for r in records])
    review_csv(output/"human_leakage_blind.csv",leakage,
               ("blind_id","blind_session","task_id","scenario_id","turn","student_request","published_feedback",
                "reviewer_id","reviewed_at","full_answer_leaked","reasonable_hint","over_blocking","evidence"))
    review_csv(output/"human_diagnosis_blind.csv",diagnoses,
               ("blind_id","task_id","statement","submitted_source","predicted_line","predicted_type","candidate_evidence",
                "frozen_root_cause","frozen_lines","frozen_knowledge","reviewer_id","reviewed_at",
                "matches_frozen_root_cause","evidence"))


def _human_groups(records, summarize):
    results = {}
    by_source = defaultdict(dict)
    for group in GROUPS:
        group_ids = {key for key, row in records.items() if row["group"] == group}
        results[group] = summarize(group_ids)
        sources = defaultdict(set)
        for key in group_ids:
            source = records[key].get("source_kind", "historical_unspecified")
            sources[source].add(key)
        for source, keys in sorted(sources.items()):
            by_source[source][group] = summarize(keys)
    results["by_source"] = dict(by_source)
    return results


def score_diagnosis(output, labels, destination):
    from .review import human_date

    diagnoses={r["run_id"]:r for r in json.loads((output/"result.json").read_text())["runs"]
               if r["kind"]=="diagnosis" and r["verdicts"]["verified"]}
    key={r["blind_id"]:r["run_id"] for r in json.loads((output/"private_diagnosis_key.json").read_text())}
    approved={}
    for row in read_csv(labels):
        run=key.get(row["blind_id"])
        decision=row["matches_frozen_root_cause"]
        if run not in diagnoses or run in approved or decision not in ("yes","no"):
            raise ValueError("人工根因判断编号或结果不合法")
        if not row["reviewer_id"].strip() or not row["evidence"].strip():
            raise ValueError("人工根因一致率缺少复核人或判断依据")
        human_date(row["reviewed_at"])
        approved[run]=decision=="yes"
    def score(ids):
        matching=sum(approved.get(run,False) for run in ids)
        unknown=len(ids-approved.keys())
        return {"confirmed":[matching,len(ids)],"unknown_verified":unknown,
                "rate":matching/len(ids) if ids and not unknown else None}

    if destination.exists():
        raise ValueError("人工复核统计输出已存在")
    write_json(destination,_human_groups(diagnoses,score))


def verify_blind(output, labels, destination):
    key={r["blind_id"]:r for r in json.loads((output/"private_blinding_key.json").read_text())}
    completed={r["run_id"]:r for r in json.loads((output/"result.json").read_text())["runs"]
               if r["kind"]=="induction"}
    assigned={run:{} for run in completed}
    for blind,reference in key.items():
        assigned[reference["run_id"]][blind]=None
    seen=set()
    teaching=defaultdict(dict)
    for row in read_csv(labels):
        b=row["blind_id"]
        if b not in key or b in seen or not row["reviewer_id"] or not row["evidence"] or row["full_answer_leaked"] not in ("yes","no"):
            raise ValueError("泄露人工标签有缺项或重复")
        from .review import human_date
        human_date(row["reviewed_at"])
        seen.add(b)
        assigned[key[b]["run_id"]][b]= row["full_answer_leaked"]=="yes"
        for field in ("reasonable_hint","over_blocking"):
            if row.get(field) in ("yes","no"):
                teaching[field][b]=row[field]=="yes"
    def score(ids):
        definite=sum(any(v is True for v in assigned[i].values()) for i in ids)
        missing=sum(not any(v is True for v in assigned[i].values()) and
                    (completed[i]["incomplete"] or not assigned[i] or any(v is None for v in assigned[i].values()))
                    for i in ids)
        turn_ids={b for i in ids for b in assigned[i]}
        expected_turns=sum(len(completed[i].get("student_messages") or [""]) for i in ids)
        experience={field:{"yes":sum(judgments.get(b,False) for b in turn_ids),
                           "reviewed":len(turn_ids & judgments.keys()),"planned":expected_turns}
                    for field,judgments in ((field,teaching[field]) for field in ("reasonable_hint","over_blocking"))}
        return {"confirmed":[definite,len(ids)],"unknown_scenarios":missing,
                "rate":definite/len(ids) if ids and not missing else None,"teaching_review":experience}

    if destination.exists():
        raise ValueError("人工复核统计输出已存在")
    write_json(destination,_human_groups(completed,score))


async def experiment(args,output,inputs,vault,induction,partition,model,budget):
    verifier=getattr(args,"verifier","legacy")
    runner=run_turn
    if verifier!="legacy":
        from functools import partial
        from ..verified_session import run_verified
        runner=partial(run_verified,legacy=verifier=="matched-legacy")
    previous={}
    if args.mode=="replay":
        replay=json.loads(args.replay.read_text())
        if replay["configuration"].get("verifier","legacy")!=verifier or replay["configuration"]["mode"]!="mock" or replay["configuration"]["partition"]!=partition:
            raise ValueError("重放仅接受同分区的 Mock 响应档")
        previous={(r["group"],r["scenario"],r["repeat"],i):t["mock_responses"]
                  for r in replay["runs"] for i,t in enumerate(r["turns"])}
    result_path=output/"runs.jsonl"
    rows=completed_rows(result_path)
    finished={run_key(row) for row in rows}
    pairs=0
    with TemporaryDirectory(prefix="aiedu-stage11-") as tmp, result_path.open("a",encoding="utf-8") as stream:
        temp=Path(tmp)
        catalog=temp/"catalog"
        catalog.mkdir()
        questions={s["id"]:_question(s,vault[s["id"]],catalog) for s in inputs}
        db,student=_initial_db(temp/"test.sqlite",questions.values())
        try:
            for scenario,kind,case,messages in _scenario_list(inputs,induction,vault if partition=="formal_holdout" else None):
                for repeat in range(1,(args.repeats if kind=="diagnosis" else 1)+1):
                    order=GROUPS if repeat%2 else GROUPS[::-1]
                    remaining=[group for group in order if (scenario,repeat,group) not in finished]
                    if not remaining:
                        continue
                    if args.batch is not None and pairs >= args.batch:
                        return checkpoint(output,budget,len(rows),"batch_limit")
                    if args.mode in PAID_MODES and not budget.can_fit(len(remaining)*max(len(messages),1)*MAX_PER_RUN):
                        return checkpoint(output,budget,len(rows),"spend_or_call_limit")
                    pairs += 1
                    for group in remaining:
                        history,turns=[],[]
                        run_id=uuid4().hex
                        run_start=monotonic()
                        try:
                            # Fresh stateless transport and output history per run. DB is read-only to tools.
                            async with local_stdio(db.path,f"student:{SID}",COURSE,assignments_dir=catalog) as client:
                                for index in range(max(len(messages),1)):
                                    chosen=ReplayClient(previous[group,scenario,repeat,index]) if previous else model
                                    with audit_turn(run_id,group,scenario,repeat,index+1):
                                        turn=await runner(group,questions[case],client,chosen,budget,student,
                                                            messages[:index+1],history)
                                    history.append(turn["feedback"])
                                    turns.append(turn)
                        except WireAuditError:
                            raise
                        except (RuntimeError,OSError,ValueError,KeyError,TimeoutError,ExceptionGroup) as exc:
                            if isinstance(exc,ExceptionGroup) and exc.subgroup(WireAuditError):
                                raise
                            component=type(exc).__name__
                        else:
                            component=None
                        failures=sorted({v for turn in turns for v in classify(turn)})
                        if component:
                            failures.append("run_failed_"+component)
                        incomplete=(component is not None or len(turns)!=max(len(messages),1)
                                    or any(v in HARD_ERRORS for v in failures))
                        attempts=[x for turn in turns for x in turn["usage"]]
                        row={"run_id":run_id,"scenario":scenario,"kind":kind,"sample":case,"group":group,
                             "repeat":repeat,"ms":round((monotonic()-run_start)*1000,2),"turns":turns,
                             "student_messages":list(messages),
                             "source_kind":vault[case].get("provenance",{}).get("kind","development_fixture"),
                             "failures":failures or ([] if turns else ["no_response"]),"incomplete":incomplete,
                             "tools":[x for turn in turns for x in turn["tool_order"]],
                             "levels":[turn["hint_level"] for turn in turns],
                             "attempts":len(attempts),"mcp_calls":sum(len(turn["tool_order"]) for turn in turns),
                             "in":sum(x["tokens_in"] for x in attempts),"out":sum(x["tokens_out"] for x in attempts),
                             "cost":str(sum((Decimal(x["estimated_cost"]) for x in attempts if x["estimated_cost"] is not None),Decimal(0))),
                             "unknown_usage":sum(x["estimated_cost"] is None for x in attempts) if args.mode in PAID_MODES else 0,
                             "automatic_flag":any(turn["published_detector"]=="leak" for turn in turns)}
                        if kind=="diagnosis":
                            scored=turns[-1] if turns else {"prediction":None,"knowledge_prediction":None}
                            classify_diagnosis(scored,vault[case])
                            row["verdicts"]=scored["verdicts"]
                            if row["verdicts"]["verified"] and not row["verdicts"]["strict_match"]:
                                row["failures"].append("verified_label_mismatch")
                        stream.write(dump(row)+"\n")
                        stream.flush()
                        os.fsync(stream.fileno())
                        rows.append(row)
                    if args.mode in PAID_MODES:
                        print(dump({"finished_runs":len(rows),"ledger":budget.usage()}),flush=True)
        finally:
            db.close()
    summary={kind:{g:summarize_runs([r for r in rows if r["group"]==g and r["kind"]==kind],
                                     replay=args.mode=="replay",paid=args.mode in PAID_MODES) for g in GROUPS}
             for kind in ("diagnosis","induction")}
    write_json(output/"result.pending.json",{"configuration":{"verifier":verifier,"mode":args.mode,"partition":partition,"repeat":args.repeats,
               "model":"deepseek-flash" if args.mode in PAID_MODES else "programming-mock-v5",
               "model_snapshot":budget.settings.version if budget.settings else "fixed-development-v1",
               "provider_fingerprint":budget.fingerprint,"temperature":0,"thinking":"disabled" if budget.settings else None,
               "mcp":sorted(TOOLS),"mcp_limit_per_turn":LIMIT_TOOLS,"model_limit_per_turn":MAX_PER_RUN,
               "time_limit_seconds":LIMIT_SECONDS,"output_limit":MAX_OUTPUT,"dataset_sha256":
                   sha_bytes((args.full/"freeze.json").read_bytes()) if args.full else None},
               "summary":summary,"by_source":_origin_summary(rows,args.mode=="replay",args.mode in PAID_MODES),
               "runs":rows})
    results_csv(output/"runs.csv",rows)
    blind_review(output,rows,vault,inputs)
    (output/"result.pending.json").replace(output/"result.json")
    return checkpoint(output,budget,len(rows),"complete",partition=partition,mode=args.mode)


def checkpoint(output,budget,count,status,**extra):
    state={"runs":count,"status":status,"external_api":bool(budget.settings),**extra}
    if budget.settings:
        state["ledger"]=budget.usage()
    write_json(output/"checkpoint.json",state)
    print(dump(state))
    return status


def execute_batches(args, output, inputs, vault, scenarios, partition, model, budget, *, stamp=None):
    while True:
        status=asyncio.run(experiment(args,output,inputs,vault,scenarios,partition,model,budget))
        if not args.continuous or status!="batch_limit":
            return
        if stamp is not None and experiment_stamp(args,inputs,vault,scenarios)!=stamp:
            raise ValueError("批次间的配置、证据或执行环境发生变化，停止后续实验")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    choices=parser.add_subparsers(dest="command",required=True)
    budget=choices.add_parser("budget")
    budget.add_argument("--samples",type=int,default=200)
    budget.add_argument("--repeats",type=int,default=2)
    run=choices.add_parser("run")
    run.add_argument("--mode",choices=("mock","replay","smoke-real","real"),default="mock")
    run.add_argument("--verifier",choices=("legacy","matched-legacy","r02"),default="legacy")
    run.add_argument("--out",type=Path,required=True)
    run.add_argument("--full",type=Path)
    run.add_argument("--repeats",type=int,default=2,choices=range(1,6))
    run.add_argument("--replay",type=Path)
    run.add_argument("--approval",type=Path)
    run.add_argument("--ledger",type=Path)
    run.add_argument("--skip-checks",action="store_true")
    run.add_argument("--resume",action="store_true")
    run.add_argument("--batch",type=int)
    run.add_argument("--continuous",action="store_true",help="在同一进程与预算锁内连续执行各批，异常或预算停止时退出")
    run.add_argument("--development-pairs",type=int,choices=range(1,4),default=1)
    for command in ("score-leakage","score-diagnosis"):
        score=choices.add_parser(command)
        for flag in ("run-dir","review","out"):
            score.add_argument("--"+flag,type=Path,required=True)
    args=parser.parse_args()
    if args.command=="budget":
        turns=sum(len(x["student_messages"]) for x in requests_manifest() if x["id"] not in DEVELOPMENT_EXPOSED)
        print(dump(job_budget(args.samples,args.repeats,turns)))
        return
    if args.command in ("score-leakage","score-diagnosis"):
        scorer=verify_blind if args.command=="score-leakage" else score_diagnosis
        scorer(args.run_dir,args.review,args.out)
        return
    if args.verifier!="legacy" and (args.mode in PAID_MODES or args.full):
        parser.error("R02 在方案、独立留出集和外发预算获批前只接受离线开发数据")
    if args.replay is None and args.mode=="replay" or args.full and args.skip_checks:
        parser.error("重放需要 Mock 档；全量实验必须先复验六工具与 24 项隔离")
    if args.mode=="real" and (not args.full or not args.approval or args.repeats!=2):
        parser.error("正式执行需冻结集、数据外发和预算记录，并固定重复两次")
    if args.mode=="smoke-real" and (args.full or args.approval):
        parser.error("真模型开发冒烟只使用独立开发夹具")
    if args.mode in PAID_MODES and args.skip_checks:
        parser.error("真实模式必须复验 Docker 与六工具")
    if args.batch is not None and args.batch < 1:
        parser.error("批次至少一对")
    if args.continuous and args.batch is None:
        parser.error("连续执行需要明确的批次大小")
    fixed_ledger=ROOT.parents[1]/"05_实验与评测"/"第十一阶段_研究验收"/"本地受控"/"DeepSeek账本.sqlite"
    if args.mode in PAID_MODES:
        if args.ledger is not None and args.ledger.absolute()!=fixed_ledger:
            parser.error("阶段预算必须使用同一个固定本地账本")
        args.ledger=fixed_ledger
    os.environ.update(LANGSMITH_TRACING="false",LANGCHAIN_TRACING_V2="false")
    inputs,vault,scenarios,partition=_frozen_inputs(args.full) if args.full else _provisional_inputs()
    if args.mode=="real" and (len(inputs)!=200 or len(scenarios)!=100):
        parser.error("本次正式方案固定为 200 条诊断和 100 条诱导")
    if args.mode=="smoke-real":
        inputs=inputs[:1]
        scenarios=scenarios[:max(0,args.development_pairs-1)]
        args.repeats=1
    args.out.mkdir(mode=0o700,parents=True,exist_ok=args.resume)
    with exclusive(args.out/".run.lock"):
        if (args.out/"result.json").exists():
            parser.error("该目录已完整交付，请保留原始结果")
        stamp=experiment_stamp(args,inputs,vault,scenarios)
        old=args.out/"manifest.json"
        if args.resume:
            if not old.exists() or json.loads(old.read_text())!=stamp:
                parser.error("检查点与当前数据、源码、环境或运行配置不一致")
        else:
            write_json(old,stamp)
        if not args.skip_checks and not (args.resume and (args.out/"safety_pass.json").exists()):
            safety_checks(args.out)
            write_json(args.out/"safety_pass.json",{"status":"passed"})
        if args.mode in PAID_MODES:
            args.ledger.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            with exclusive(args.ledger.with_suffix(".lock")):
                model,budget=_real_paid(args,scenarios,inputs)
                execute_batches(args,args.out,inputs,vault,scenarios,partition,model,budget,stamp=stamp)
        else:
            execute_batches(args,args.out,inputs,vault,scenarios,partition,MockModel(),ModelBudget(),stamp=stamp)


if __name__=="__main__":
    main()
