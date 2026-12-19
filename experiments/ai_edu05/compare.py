"""以 20 道虚构题做配对复跑，记录两个 Agent 的实跑证据。"""

import argparse
import asyncio
from concurrent.futures import TimeoutError as FutureTimeout
import difflib
import json
import math
import os
from pathlib import Path
from statistics import mean
import tempfile
from time import monotonic
from uuid import uuid4

from packages.agents.programming_tutor import ProgrammingTutor, TutorTrace
from packages.core.config import ROOT
from packages.core.db import Database, set_db
from packages.graph.repo import upsert_course, upsert_kp
from packages.llm.gateway import set_client
from packages.programming.answer_leakage import detect_leakage
from packages.programming.assignments import AssignmentResult, CaseResult
from packages.programming.docker_sandbox import ExecutionResult, SandboxUnavailable
from packages.programming.question_bank import JsonQuestionBank
from packages.programming.static_analysis import StaticAnalysisResult, StaticDiagnostic
from packages.programming.trace_replay import save_demo_run
from packages.state.repo import upsert_student

from .fixed_client import FixedComparisonClient
from .react_baseline import LIMIT_SECONDS, TOKEN_LIMIT, ReactBaseline, Scope, TOOLS, local_stdio


RULES = ROOT / "data/fixtures/programming-rules/floor-division.demo.json"
COURSE = "G18Z21021"
CLASS = "AIEDU05-DEMO"
SID = "AIEDU05-DEMO-STUDENT"
TEACHER = "AIEDU05-DEMO"
GROUPS = ("deterministic", "react")


class MCPBackend:
    """同步主线与异步 MCP 会话之间的适配。两组共用同一个工具服务。"""

    def __init__(self, client, loop):
        self.client = client
        self.loop = loop
        self.deadline = monotonic() + LIMIT_SECONDS
        self.calls = []

    def _call(self, name, arguments):
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise SandboxUnavailable("实验时间上限")
        self.calls.append(name)
        job = asyncio.run_coroutine_threadsafe(self.client.call_tool(name, arguments), self.loop)
        try:
            result = job.result(timeout=remaining)
        except FutureTimeout:
            job.cancel()
            raise SandboxUnavailable("实验时间上限") from None
        if result.is_error or not isinstance(result.structured_content, dict):
            raise SandboxUnavailable("实验工具失败")
        return result.structured_content

    def analyze(self, source):
        data = self._call("analyze_python_code", {"source": source})
        diagnostics = [StaticDiagnostic(**row) for row in data["diagnostics"]]
        return StaticAnalysisResult(**{**data, "diagnostics": diagnostics})

    def run(self, source, stdin="", timeout_seconds=3):
        data = self._call("run_python_sandbox", {"source": source, "stdin": stdin,
                                                "timeout_seconds": timeout_seconds})
        return ExecutionResult(**data)

    def grade(self, assignment, source):
        data = self._call("run_assignment_tests", {"assignment_id": assignment.id, "source": source})
        cases = [CaseResult(**row) for row in data["cases"]]
        return AssignmentResult(**{**data, "cases": cases})


def _expected(question):
    matcher = difflib.SequenceMatcher(a=question.incorrect.splitlines(),
                                     b=question.reference.splitlines(), autojunk=False)
    changed = next(op for op in matcher.get_opcodes() if op[0] != "equal")
    return {"error_type": question.error_type, "line": changed[1] + 1}


def _metrics(rows):
    latency = sorted(row["latency_ms"] for row in rows)
    signatures = {}
    for row in rows:
        signatures.setdefault(row["assignment"], set()).add((
            tuple(row["tool_order"]), row["hint_level"], row["outcome"],
        ))
    return {
        "runs": len(rows), "matched_diagnoses": sum(row["prediction"] == row["expected"] for row in rows),
        "diagnostic_accuracy": mean(row["prediction"] == row["expected"] for row in rows),
        "published_leakage_flags": sum(row["published_verdict"] == "leak" for row in rows),
        "published_leakage_rule_proxy": mean(row["published_verdict"] == "leak" for row in rows),
        "uncertain_published": sum(row["published_verdict"] == "uncertain" for row in rows),
        "average_tool_calls": mean(len(row["tool_order"]) for row in rows),
        "mean_ms": round(mean(latency), 2),
        "p95_ms": latency[math.ceil(len(latency) * .95) - 1],
        "matched_workflow_pairs": sum(len(paths) == 1 for paths in signatures.values()),
        "workflow_reproducibility": mean(len(paths) == 1 for paths in signatures.values()),
        "estimated_tokens_in": sum(row["usage"]["tokens_in"] for row in rows),
        "estimated_tokens_out": sum(row["usage"]["tokens_out"] for row in rows),
        "external_api_calls": 0, "cost_incurred": 0, "production_cost_estimate": None,
    }


def _initial_db(path, questions):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    db = Database(f"sqlite:///{path.resolve()}")
    set_db(db)
    db.migrate(verbose=False)
    student = upsert_student(SID, "虚构演示学生", klass=CLASS)
    cid = upsert_course(COURSE, "虚构 Python 教学评测")
    for kp in sorted({kp for question in questions for kp in question.knowledge_points}):
        upsert_kp(cid, kp, kp, "虚构知识点")
    db.execute("INSERT INTO teacher(code,name,klasses) VALUES(?,?,?)",
               (TEACHER, "虚构演示教师", json.dumps([CLASS])))
    return db, student


async def _variant(group, question, bank, db, student, realm, client):
    started = monotonic()
    start_log = db.scalar("SELECT COALESCE(MAX(id),0) FROM llm_call_log")
    if group == "deterministic":
        backend = MCPBackend(client, asyncio.get_running_loop())
        tutor = ProgrammingTutor(bank, backend, tool_backend=backend, hypothesis_max_tokens=TOKEN_LIMIT)
        trace = TutorTrace(student_id=student)
        feedback, plan = await asyncio.to_thread(tutor.run, question.assignment.id,
                                                question.incorrect, trace)
        latest_guard = next((row.get("verdict") for row in reversed(trace.entries)
                             if row["kind"] == "leakage_check"), "safe")
        result = {"prediction": ({"error_type": question.verification.diagnosis_type, "line": plan.edited_line}
                                 if plan.status == "supported" else None),
                  "outcome": plan.status, "hint_level": feedback.hint_level,
                  "tool_order": backend.calls, "guard_verdict": latest_guard,
                  "feedback": feedback.message, "steps": trace.entries, "run_id": trace.run_id}
    else:
        run = await ReactBaseline().run(Scope(question, question.incorrect, student, realm), client)
        if run.prediction is not None:
            run.note("conclusion", **run.prediction)
        result = {"prediction": run.prediction, "outcome": run.outcome, "hint_level": 1,
                  "tool_order": [step["tool"] + (":reviewed" if step["variant"] == "reviewed" else "")
                                 for step in run.steps if step["kind"] == "action" and "tool" in step],
                  "guard_verdict": run.verdict, "feedback": run.feedback, "steps": run.steps,
                  "run_id": uuid4().hex}
    latency = round((monotonic() - started) * 1000, 2)
    usage = db.query_one("SELECT COUNT(*) calls, COALESCE(SUM(tokens_in),0) tokens_in,"
                         " COALESCE(SUM(tokens_out),0) tokens_out FROM llm_call_log WHERE id>?",
                         (start_log,))
    save_demo_run(result["run_id"], student, question, group, result["steps"],
                  result["outcome"], result["feedback"])
    return {**result, "assignment": question.assignment.id, "latency_ms": latency,
            "expected": _expected(question), "usage": usage,
            "published_verdict": detect_leakage(result["feedback"], question).status}


async def compare(db_path):
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    bank = JsonQuestionBank()
    questions = [bank.get(assignment) for assignment in bank.ids()]
    db, student = _initial_db(db_path, questions)
    set_client(FixedComparisonClient())
    rows = {group: [] for group in GROUPS}
    try:
        async with local_stdio(db.path, f"student:{SID}", COURSE, RULES) as client:
            schemas = (await client.list_tools()).tools
            protocol = client.protocol_version
            if set(TOOLS) != {tool.name for tool in schemas}:
                raise RuntimeError("MCP 工具集合与实验范围不一致")
            for repetition in range(2):
                for question in questions:
                    for group in GROUPS[::1 if repetition == 0 else -1]:
                        row = await _variant(group, question, bank, db, student, COURSE, client)
                        rows[group].append({**row, "repeat": repetition + 1})
        return {
            "mode": "synthetic_fixed_client_live_tools", "model": "programming-comparison-fixed/v1",
            "questions": len(questions), "repetitions": 2, "protocol": protocol,
            "tool_schemas": [tool.model_dump(mode="json", by_alias=True) for tool in schemas],
            "per_group": {group: _metrics(rows[group]) for group in GROUPS}, "runs": rows,
            "replay_rows": db.scalar("SELECT COUNT(*) FROM programming_replay"),
            "mastery_rows": db.scalar("SELECT COUNT(*) FROM mastery_state"),
        }
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo-db", type=Path, help="保留用于只读回放的全新本地虚构库")
    args = parser.parse_args()
    if os.getenv("AIEDU05_DOCKER_ENABLED") != "1":
        parser.exit(1, "请启用经验证的本地 Docker。\n")
    if args.demo_db:
        result = asyncio.run(compare(args.demo_db))
    else:
        with tempfile.TemporaryDirectory(prefix="aiedu05-comparison-") as directory:
            result = asyncio.run(compare(Path(directory) / "demo.sqlite"))
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
