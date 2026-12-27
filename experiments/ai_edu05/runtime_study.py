"""Paired development/validation experiment with one shared development budget."""
import argparse
import asyncio
from dataclasses import replace
from decimal import Decimal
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
from packages.llm.programming_structured import MAX_PER_RUN,ModelSettings,StructuredOpenAI
from packages.programming.docker_sandbox import DockerSandbox
from .compare import COURSE,SID,_initial_db
from .pilot_cases import bank
from .pilot_r02 import ARMS,CRITICAL,HOME,LEDGER,LIMIT,ORDER,SCOPE as EARLIER_SCOPE
from .pilot_r02 import append,resume,save
from .react_baseline import local_stdio
from .runtime_cases import runtime_bank
from .stage10.corpus import dump,read_rows,sha_bytes
from .stage10.evaluate import _question,classify,classify_diagnosis
from .stage10.wire_audit import WireAudit,audit_turn
from .stage11.budget import CAP,CALLS,PEAK,VERSION,RequestLedger,exclusive
from .verified_session import run_verified


OUT=HOME/"第十三阶段_运行时专项"
SCOPE="development:r02:runtime01"


def study_inputs():
    runtime,grading=runtime_bank()
    controls,labels=bank()
    controls=[s for s in controls if labels[s["id"]]["annotation"]["kind"]!="runtime"]
    for s in controls:
        grading[s["id"]]={**labels[s["id"]],"partition":"control"}
    tasks=runtime+controls
    schedule=[]
    for index,s in enumerate(tasks):
        key=s["id"]
        for arm in ORDER[index%4]:
            agent,version=ARMS[arm]
            schedule.append(dict(phase=grading[key]["partition"],task=key,agent=agent,verifier=version))
    return tasks,grading,schedule


def git(*args):
    return subprocess.check_output(["git",*args],cwd=ROOT,text=True).strip()


def stamp():
    if git("status","--porcelain"):
        raise RuntimeError("工作区存在未提交变更")
    tasks,grading,schedule=study_inputs()
    qa=OUT/"机械质检.v2.jsonl"
    expected=[(s["id"],sha_bytes(dump([s,grading[s["id"]]]).encode())) for s in tasks]
    # Control examples in the historical bank did not have a partition field.
    qa_expected=[(s["id"],sha_bytes(dump([s,{k:v for k,v in grading[s["id"]].items()
                                if k!="partition" or s["id"].startswith("rt-")}]).encode())) for s in tasks]
    checks=read_rows(qa)
    if ([(r["task"],r["digest"]) for r in checks]!=qa_expected or any(
            set(r["reference"])!={"passed"} or set(c["status"] for c in r["original"])=={"passed"}
            for r in checks)):
        raise RuntimeError("50 题机械核验未完成或发生变更")
    gates={name:OUT/name for name in ("safety.log","mcp-six.json","专项测试.log")}
    if ("2 passed, 24 subtests passed" not in gates["safety.log"].read_text()
            or len(json.loads(gates["mcp-six.json"].read_text())["tools"])!=6
            or " failed" in gates["专项测试.log"].read_text()):
        raise RuntimeError("安全、MCP 或专项测试未完成")
    engine=DockerSandbox.from_environment()
    return dict(gates={k:sha_bytes(v.read_bytes()) for k,v in gates.items()},version=git("rev-parse","HEAD"),fixture_hash=sha_bytes(qa.read_bytes()),tasks=expected,
                schedule=schedule,image=engine.image_id,python=sys.version.split()[0],model=VERSION,
                exchange_scope=SCOPE,development_limit_micro_cny=LIMIT,
                shared_project_limit_micro_cny=int(CAP*1_000_000))


class RuntimeLedger(RequestLedger):
    """This study consumes the unused portion of the earlier ¥4 authorization."""
    def _allows(self,db,count):
        micro=db.execute("select coalesce(sum(micro),0) from calls where scope in (?,?)",
                         (EARLIER_SCOPE,SCOPE)).fetchone()[0]
        used=db.execute("select count(*) from calls where scope=?",(SCOPE,)).fetchone()[0]
        return (0<count and micro+count*self.ceiling<=LIMIT and used+count<=200*MAX_PER_RUN
                and super()._allows(db,count))

    def snapshot(self):
        with self.connect() as db:
            calls,micro,unknown=db.execute("select count(*),coalesce(sum(micro),0),coalesce(sum(1-billable_known),0) "
                                          "from calls where scope=?",(SCOPE,)).fetchone()
            prior=db.execute("select coalesce(sum(micro),0) from calls where scope=?",(EARLIER_SCOPE,)).fetchone()[0]
        return dict(requests=calls,used_micro_cny=micro,unknown=unknown,
                    remaining_dev_cny=str(Decimal(LIMIT-micro-prior)/1_000_000),cumulative=self.usage())


async def measure(folder,model,ledger,identity):
    tasks,grades,schedule=study_inputs()
    rows=resume(folder,schedule,identity)
    with TemporaryDirectory(prefix="runtime-study-") as tmp:
        temp=Path(tmp)
        catalog=temp/"catalog"
        catalog.mkdir()
        questions={s["id"]:_question(s,grades[s["id"]],catalog) for s in tasks}
        db,student=_initial_db(temp/"study.sqlite",questions.values())
        try:
            for choice in schedule[len(rows):]:
                if not ledger.can_fit(1):
                    return "budget_stop"
                rid=uuid4().hex
                save(folder/"active.json",dict(**choice,run_id=rid,stamp=identity))
                task,agent,version=(choice[k] for k in ("task","agent","verifier"))
                begin=monotonic()
                async with local_stdio(db.path,f"student:{SID}",COURSE,assignments_dir=catalog,
                                       runtime_trace=True) as client:
                    with audit_turn(rid,agent,task+"-"+version,1,1):
                        turn=await run_verified(agent,questions[task],client,model,ledger,student,(),[],
                                                runtime=version=="new",paired_observation=True)
                wall=round(1000*(monotonic()-begin),2)
                version_id=turn.pop("verifier")
                classify_diagnosis(turn,grades[task])
                row=dict(**choice,**turn,stamp=identity,run_id=rid,wall_ms=wall,failures=classify(turn),
                         mode="real_development",version_id=version_id,exception=grades[task].get("exception"))
                append(folder/"runs.jsonl",row)
                rows.append(row)
                usage=ledger.snapshot()
                progress=dict(done=len(rows),total=len(schedule),**choice,**usage,failures=row["failures"])
                save(folder/"progress.json",progress)
                print(dump(progress),flush=True)
                if usage["unknown"] or CRITICAL.intersection(row["failures"]):
                    return "manual_check"
        finally:
            db.close()
    return "complete"


def live():
    if not sys.stdin.isatty() or not LEDGER.is_file():
        raise RuntimeError("需使用本机终端和已有账本")
    # Independent synthetic validation only. Sealed before the first paid call.
    pinned=(OUT/"专项版本和样本登记.json").read_bytes()
    if dump(json.loads(pinned))!=dump(stamp()):
        raise RuntimeError("版本或专项验证样本发生变化")
    identity=sha_bytes(pinned)
    folder=OUT/"real"
    folder.mkdir(mode=0o700,exist_ok=True)
    with exclusive(LEDGER.with_suffix(".lock")):
        rows=resume(folder,study_inputs()[2],identity)
        if len(rows)==200:
            print("200 次已完成")
            return
        DockerSandbox.from_environment()._verify_engine()
        config=ModelSettings("https://api.deepseek.com","","deepseek-flash",VERSION,"CNY",*PEAK,CAP,CALLS)
        ledger=RuntimeLedger(config,LEDGER,SCOPE)
        snapshot=ledger.snapshot()
        if not ledger.can_fit(1) or snapshot["unknown"] or snapshot["requests"]!=sum(len(r["usage"]) for r in rows):
            raise RuntimeError("账本不一致或超出剩余限额")
        save(folder/"session.json",dict(state="waiting_for_local_input",stamp=identity))
        warnings.filterwarnings("error",category=getpass.GetPassWarning)
        key=getpass.getpass("请输入 DeepSeek API Key（隐藏输入，回车确认）：").strip()
        if not key.startswith("sk-") or not key.isascii() or len(key)<20 or any(c.isspace() for c in key):
            raise ValueError("密钥格式错误")
        model=StructuredOpenAI(replace(config,key=key),wire_audit=WireAudit(folder/"model_wire.private.jsonl",key))
        save(folder/"session.json",dict(state="running",stamp=identity))
        outcome=asyncio.run(measure(folder,model,ledger,identity))
        save(folder/"outcome.json",dict(state=outcome,**ledger.snapshot()))
        save(folder/"session.json",dict(state=outcome,stamp=identity))
        if (folder/"runs.jsonl").exists():
            from .runtime_study_report import report
            report(folder)
        print(outcome,flush=True)


if __name__=="__main__":
    os.umask(0o077)
    parser=argparse.ArgumentParser()
    parser.add_argument("--live",action="store_true",required=True)
    parser.parse_args()
    try:
        live()
    except Exception as exc:
        print("启动或运行停止。异常类型",type(exc).__name__,file=sys.stderr)
        sys.exit(1)
