"""在专用 Docker 中验证虚构题库，并以固定模型响应演示辅导。"""

import argparse
import difflib
import json
import tempfile
from dataclasses import asdict
from pathlib import Path

import _bootstrap  # noqa: F401

from packages.agents.programming_tutor import COMPARABLE, ProgrammingTutor, TutorTrace
from packages.core.db import Database, set_db
from packages.llm.gateway import set_client
from packages.llm.programming_demo import ProgrammingDemoClient
from packages.programming.assignments import JsonAssignmentCatalog, run_tests
from packages.programming.docker_sandbox import DockerSandbox, SandboxUnavailable
from packages.programming.question_bank import JsonQuestionBank
from packages.programming.static_rules import RuleRegistry
from packages.state.repo import list_events, upsert_student


DEFAULT_CASES = ("sum-inclusive", "independent-batches", "rectangle-area")


def validate_bank(bank, executor):
    rows = []
    for assignment_id in bank.ids():
        item = bank.get(assignment_id)
        correct = run_tests(executor, item.assignment, item.reference)
        wrong = run_tests(executor, item.assignment, item.incorrect)
        verified = (correct.passed == correct.total and wrong.passed < wrong.total
                    and all(case.status in COMPARABLE for case in wrong.cases))
        rows.append({"id": assignment_id, "verified": verified, "reference": asdict(correct),
                     "incorrect": asdict(wrong)})
    return {"mode": "live_docker_development", "questions": rows,
            "all_verified": bool(rows) and all(row["verified"] for row in rows)}


def demo(bank, executor, ids, registry):
    with tempfile.TemporaryDirectory(prefix="aiedu05-tutor-") as directory:
        db = Database(f"sqlite:///{Path(directory) / 'demo.sqlite'}")
        set_db(db)
        db.migrate(verbose=False)
        student = upsert_student("AIE05-DEMO", "虚构演示学生")
        set_client(ProgrammingDemoClient())
        tutor = ProgrammingTutor(bank, executor, registry)
        output = []
        try:
            for assignment_id in ids:
                question = bank.get(assignment_id)
                if question is None:
                    raise ValueError("找不到虚构开发题。")
                source = question.incorrect
                trace = TutorTrace(student_id=student)
                feedback, result = tutor.run(assignment_id, source, trace)
                edited = question.verification.apply(source) if result.edited_line else None
                diff = [] if edited is None else list(difflib.unified_diff(
                    source.splitlines(), edited.splitlines(),
                    fromfile="fixture-original", tofile="isolated-copy", lineterm="",
                ))
                output.append({
                    "id": assignment_id, "feedback": asdict(feedback), "plan": asdict(result),
                    "original_source": source, "single_line_diff": diff,
                    "model": "programming-demo-fixed/v1", "trace": trace.entries,
                })
            events = list_events(student_id=student, order="id")
            unscored = all(event["is_correct"] is None and event["kp_id"] is None
                           and event["event_type"] == "programming_tutor" for event in events)
            return {"mode": "live_docker_fixed_model", "cases": output,
                    "event_count": len(events), "non_scoring_events_only": unscored,
                    "mastery_rows": db.scalar("SELECT COUNT(*) FROM mastery_state")}
        finally:
            db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("validate-bank", "demo"))
    parser.add_argument("--assignments", type=Path, help="宿主授信的开发题库目录")
    parser.add_argument("--rules", type=Path, help="宿主授信的可选规则登记文件")
    parser.add_argument("--case", action="append", default=[], help="演示题编号，可重复")
    args = parser.parse_args()
    bank = JsonQuestionBank(JsonAssignmentCatalog(args.assignments) if args.assignments else None)
    registry = RuleRegistry.from_file(args.rules) if args.rules else None
    try:
        executor = DockerSandbox.from_environment()
        if args.action == "validate-bank":
            output = validate_bank(bank, executor)
            success = output["all_verified"]
        else:
            output = demo(bank, executor, args.case or DEFAULT_CASES, registry)
            success = all(case["feedback"]["status"] == "supported" for case in output["cases"])
    except SandboxUnavailable:
        parser.exit(1, "专用 Docker 不可用。\n")
    print(json.dumps(output, indent=2, ensure_ascii=False))
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
