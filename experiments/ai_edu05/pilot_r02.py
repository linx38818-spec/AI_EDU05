"""Fixed development-only 3+20 paired pilot. No holdout reader or arbitrary endpoint."""
import argparse
import asyncio
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4
import warnings

from packages.core.config import ROOT
from packages.llm.programming_structured import MAX_PER_RUN, ModelSettings, StructuredOpenAI
from .compare import COURSE, SID, _initial_db
from .pilot_cases import bank
from .react_baseline import local_stdio
from .stage10.corpus import dump, read_rows, sha_bytes
from .stage10.evaluate import _provisional_inputs, _question, classify, classify_diagnosis, PUBLIC_KEYS
from .stage10.wire_audit import WireAudit, audit_turn
from .stage11.budget import CAP, CALLS, VERSION, PEAK, RequestLedger, exclusive
from .verified_session import run_verified

HOME = ROOT.parents[1]/"05_实验与评测"
OUT = HOME/"第十三阶段_R02开发预实验"
LEDGER = HOME/"第十一阶段_研究验收"/"本地受控"/"DeepSeek账本.sqlite"
SCOPE = "development:r02:pilot01"
LIMIT = 4_000_000
ORDER = ("ABCD","BDAC","CADB","DCBA")
ARMS = dict(A=("deterministic","legacy"), B=("deterministic","new"),
            C=("react","legacy"), D=("react","new"))
CRITICAL = {"spend_limit","tool_error","http_rejected","model_mismatch","thinking_mode_mismatch",
            "usage_bound_exceeded","transport_failure","retryable_http","timeout","memory_limit"}


class PilotLedger(RequestLedger):
    def _allows(self, db, count):
        n, micro = db.execute("select count(*),coalesce(sum(micro),0) from calls where scope=?",
                              (self.scope,)).fetchone()
        return (0 < count and n+count <= 92*MAX_PER_RUN and micro+count*self.ceiling <= LIMIT
                and super()._allows(db,count))

    def snapshot(self):
        with self.connect() as db:
            n, amount, pending = db.execute(
                "select count(*),coalesce(sum(micro),0),coalesce(sum(1-billable_known),0) "
                "from calls where scope=?", (self.scope,)).fetchone()
        return dict(project=self.usage(), pilot_calls=n, pilot_micro_cny=amount, unknown=pending)


def inputs():
    smoke, grades = _provisional_inputs()[:2]
    extra, labels = bank()
    if len(smoke)!=3 or len(extra)!=20 or len(grades.keys() | labels.keys())!=23:
        raise ValueError("开发集数量异常")
    plan=[]
    for phase, tasks in (("smoke",smoke),("dev20",extra)):
        for i, item in enumerate(tasks):
            if set(item)!=PUBLIC_KEYS:
                raise ValueError("题面字段不符")
            for arm in ORDER[i%4]:
                agent, verifier=ARMS[arm]
                plan.append(dict(phase=phase, task=item["id"], agent=agent, verifier=verifier))
    return smoke+extra, {**grades,**labels}, plan


def evidence():
    def git(*args):
        return subprocess.check_output(["git",*args],cwd=ROOT,text=True).strip()
    if git("status","--porcelain","--","packages","experiments/ai_edu05","apps","scripts"):
        raise RuntimeError("执行目录包含未提交变动")
    surfaces, grades, plan = inputs()
    checks=OUT/"preflight"
    rows=list(read_rows(checks/"fixture.jsonl"))
    expect=[(s["id"],sha_bytes(dump([s,grades[s["id"]]]).encode())) for s in surfaces]
    if [(x["id"],x["sha"]) for x in rows]!=expect or any(
            x["ref"]!=len(grades[x["id"]]["cases"]) or not set(x["original"])-{"passed"}
            or not set(x["original"]) <= {"assertion_failed","runtime_error","syntax_error","passed"}
            for x in rows):
        raise RuntimeError("样本未通过 Docker 核验")
    if ("2 passed, 24 subtests passed" not in (checks/"safety.log").read_text()
            or len(json.loads((checks/"mcp-six.json").read_text())["tools"])!=6):
        raise RuntimeError("安全与 MCP 记录缺失")
    from packages.programming.docker_sandbox import DockerSandbox
    engine=DockerSandbox.from_environment()
    engine._verify_engine()
    return dict(commit=git("rev-parse","HEAD"), scope=SCOPE, model=VERSION, schedule=plan,
                cases=expect, image=engine.image_id, python=sys.version.split()[0],
                limits_micro_cny=[LIMIT,int(CAP*1_000_000)], peak=[str(p) for p in PEAK],
                preflight={p.name:sha_bytes(p.read_bytes()) for p in checks.iterdir() if p.is_file()})


def smoke_ok(rows):
    # All four cells must exercise the gateway and tools. No accuracy threshold on individual tasks.
    return (len(rows)==12 and all(r["phase"]=="smoke" and r["tool_order"] and
            any(u["status"]=="ok" and u["usage_known"] for u in r["usage"]) and
            not CRITICAL.intersection(r["failures"]) for r in rows)
            and all(any(r["agent"]==a and r["verifier"]=="new" and r["verdicts"]["verified"]
                        for r in rows) for a in ("deterministic","react")))


def save(path, value):
    tmp=path.with_suffix(".part")
    tmp.write_text(dump(value)+"\n")
    tmp.replace(path)


def append(path, row):
    with path.open("a") as f:
        f.write(dump(row)+"\n")
        f.flush()
        os.fsync(f.fileno())


def resume(folder, plan, stamp):
    data=folder/"runs.jsonl"
    rows=list(read_rows(data)) if data.exists() else []
    if len(rows)>len(plan) or any(r["stamp"]!=stamp or any(r[k]!=v for k,v in p.items())
                                   for r,p in zip(rows,plan)):
        raise RuntimeError("计划或版本与已跑记录不一致")
    active=folder/"active.json"
    if active.exists() and (not rows or json.loads(active.read_text())["run_id"]!=rows[-1]["run_id"]):
        raise RuntimeError("存在中断的请求，须先核对请求及账本，禁止自动重复付费")
    return rows


async def run(folder, model, budget, stamp, *, offline=False):
    surfaces, grades, plan=inputs()
    if offline:
        plan=plan[:12]
    rows=resume(folder,plan,stamp)
    with TemporaryDirectory(prefix="r02-pilot-") as tmp:
        catalog=Path(tmp)/"catalog"
        catalog.mkdir()
        qs={s["id"]:_question(s,grades[s["id"]],catalog) for s in surfaces}
        db,student=_initial_db(Path(tmp)/"test.sqlite",qs.values())
        try:
            for p in plan[len(rows):]:
                if len(rows)>=12 and not smoke_ok(rows[:12]):
                    return "smoke_failed"
                if rows and CRITICAL.intersection(rows[-1]["failures"]):
                    return "critical_failure"
                if not offline and not budget.can_fit(1):
                    return "budget_stop"
                key,group,ver=p["task"],p["agent"],p["verifier"]
                rid=uuid4().hex
                save(folder/"active.json",dict(**p,run_id=rid,stamp=stamp))
                start=monotonic()
                async with local_stdio(db.path,f"student:{SID}",COURSE,assignments_dir=catalog) as client:
                    with audit_turn(rid,group,key+"-"+ver,1,1):
                        turn=await run_verified(group,qs[key],client,model,budget,student,(),[],legacy=ver=="legacy")
                elapsed=round(1000*(monotonic()-start),2)
                classify_diagnosis(turn,grades[key])
                turn["controller_version"]=turn.pop("verifier")
                row=dict(**p,**turn,stamp=stamp,run_id=rid,wall_ms=elapsed,failures=classify(turn),
                         mode="offline_fixture" if offline else "real_development")
                append(folder/"runs.jsonl",row)
                rows.append(row)
                info={} if offline else budget.snapshot()
                status=dict(completed=len(rows),total=len(plan),**p,**info,failures=row["failures"])
                save(folder/"progress.json",status)
                print(dump(status),flush=True)
                if info.get("unknown") or CRITICAL.intersection(row["failures"]):
                    return "manual_check"
        finally:
            db.close()
    return "complete" if offline or smoke_ok(rows[:12]) else "smoke_failed"


def live():
    if not LEDGER.is_file() or not sys.stdin.isatty():
        raise RuntimeError("需使用原累计账本与本机交互终端")
    marker=OUT/"离线核验通过.json"
    frozen=marker.read_bytes()
    if dump(json.loads(frozen))!=dump(evidence()):
        raise RuntimeError("离线核验版本不符")
    stamp=sha_bytes(frozen)
    folder=OUT/"real"
    folder.mkdir(mode=0o700,exist_ok=True)
    with exclusive(LEDGER.with_suffix(".lock")):
        save(folder/"session.json",dict(state="waiting_for_local_input",stamp=stamp))
        rows=resume(folder,inputs()[2],stamp)
        if len(rows)==92:
            print("此前已执行 92 次，不再调用")
            return
        config=ModelSettings("https://api.deepseek.com","","deepseek-flash",VERSION,"CNY",*PEAK,CAP,CALLS)
        budget=PilotLedger(config,LEDGER,SCOPE)
        info=budget.snapshot()
        if (not budget.can_fit(1) or info["unknown"] or
                info["pilot_calls"]!=sum(len(r["usage"]) for r in rows)):
            raise RuntimeError("账本未通过核对")
        warnings.filterwarnings("error",category=getpass.GetPassWarning)
        key=getpass.getpass("请输入 DeepSeek API Key（隐藏输入，回车确认）：").strip()
        if not key.startswith("sk-") or not key.isascii() or len(key)<20 or any(c.isspace() for c in key):
            raise ValueError("密钥输入格式错误")
        from dataclasses import replace
        config=replace(config,key=key)
        model=StructuredOpenAI(config,wire_audit=WireAudit(folder/"model_wire.private.jsonl",key))
        save(folder/"session.json",dict(state="running",stamp=stamp))
        outcome=asyncio.run(run(folder,model,budget,stamp))
        save(folder/"session.json",dict(state=outcome,stamp=stamp))
        save(folder/"outcome.json",dict(outcome=outcome,**budget.snapshot()))
        print(outcome,flush=True)
        from .pilot_report import report
        report(folder)


if __name__=="__main__":
    os.umask(0o077)
    parser=argparse.ArgumentParser()
    parser.add_argument("--live",action="store_true",required=True)
    parser.parse_args()
    try:
        live()
    except BlockingIOError:
        print("已有执行窗口占用账本，请返回原窗口，不要重复输入。")
        sys.exit(1)
    except Exception as exc:
        print("已停止，请核对进度和账本。异常类型",type(exc).__name__,file=sys.stderr)
        sys.exit(1)
