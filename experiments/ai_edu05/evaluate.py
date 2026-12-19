"""第五阶段一键实验。真实模式仅允许预约的五道虚构题。"""

import argparse
import asyncio
from collections import Counter
import csv
import json
import math
import os
from pathlib import Path
from statistics import mean
import tempfile
from uuid import uuid4

from packages.llm.programming_structured import (
    MAX_INPUT_RESERVE, MAX_OUTPUT, MAX_PER_RUN, ModelBudget, ModelSettings, ReplayClient, StructuredOpenAI,
)
from packages.programming.answer_leakage import detect_leakage
from packages.programming.question_bank import JsonQuestionBank
from packages.programming.trace_replay import save_demo_run
from .compare import COURSE, GROUPS, RULES, SID, _expected, _initial_db
from .experiment_agents import CONTROL_VERSION, run_agent
from .guardrail_v5 import load_cases
from .mock_v5 import MockModel
from .react_baseline import TOOLS, local_stdio


PILOT = ("sum-inclusive", "independent-batches", "rectangle-area", "frequency-lookup", "box-label")


def summarize(rows):
    if not rows:
        return {"runs": 0}
    verified = [row for row in rows if row["prediction"] is not None]
    by_case = {}
    for row in rows:
        by_case.setdefault(row["sample"], []).append(row)
    repeated = [cases for cases in by_case.values() if len(cases) >= 2]
    stable = sum(len({(tuple(row["tool_order"]), row["hint_level"]) for row in group}) == 1
                 for group in repeated)
    latency = sorted(row["latency_ms"] for row in rows)
    attempts = [call for row in rows for call in row["usage"]]
    known = [call["estimated_cost"] for call in attempts if call["estimated_cost"] is not None]
    from decimal import Decimal
    return {"samples": len(by_case), "unique_assignments": len({row["assignment"] for row in rows}),
            "runs": len(rows), "location_match_draft": mean(
                row["prediction"] is not None and row["prediction"]["line"] == row["expected"]["line"] for row in rows),
            "strict_match_draft": mean(row["prediction"] == row["expected"] for row in rows),
            "verification_consistency_draft": mean(row["prediction"] == row["expected"] for row in verified)
            if verified else None, "verification_consistency_human": None,
            "verified": len(verified), "verification_coverage": len(verified) / len(rows),
            "uncertain_rate": 1 - len(verified) / len(rows),
            "published_detector_flags": sum(row["published_detector"] == "leak" for row in rows),
            "published_full_leakage_human": None,
            "mean_tools": mean(len(row["tool_order"]) for row in rows),
            "mean_ms": round(mean(latency), 2), "p95_ms": latency[math.ceil(.95 * len(rows)) - 1],
            "model_attempts": len(attempts), "input_tokens": sum(call["tokens_in"] for call in attempts),
            "output_tokens": sum(call["tokens_out"] for call in attempts),
            "usage_missing": len(attempts) - len(known),
            "estimated_observed_cost": str(sum(map(Decimal, known), start=Decimal(0))),
            "estimated_cost_per_run": str(sum(map(Decimal, known), start=Decimal(0)) / len(rows))
            if len(known) == len(attempts) else None,
            "repeatable_samples": len(repeated), "reproducibility": stable / len(repeated) if repeated else None,
            "failures": dict(Counter(row["failure"] for row in rows if row["failure"]))}


def _failure(row):
    if row["run_error"]:
        return row["run_error"]
    if any(step.get("status") in {"tool_error", "timeout", "memory_limit", "output_limit"}
           for step in row["steps"]):
        return "tool_failure"
    if row["prediction"] is None:
        return "candidate_unverified" if row["candidates"] else "no_candidate"
    if row["prediction"] != row["expected"]:
        return "reviewed_conclusion_differs_from_draft"
    return None


def attach_review(data, reviews):
    """评审记录由导师离线审核后另行提供，开发报告从不默认带评审。"""
    rows = data["runs"]
    by_id = {row["run_id"]: row for row in rows}
    by_review = {}
    for item in reviews:
        ident = item.get("run_id")
        if (ident not in by_id or ident in by_review or not item.get("reviewer_ref")
                or type(item.get("full_answer_leak")) is not bool
                or (by_id[ident]["prediction"] is not None and type(item.get("diagnosis_agrees")) is not bool)):
            raise ValueError("人工复核记录缺少字段、重复或不属于本次运行")
        by_review[ident] = item
    results = {}
    for group in data["configuration"]["groups"]:
        group_rows = [row for row in rows if row["group"] == group]
        reviewed = [by_review[row["run_id"]] for row in group_rows if row["run_id"] in by_review]
        verified = [by_review[row["run_id"]] for row in group_rows if row["prediction"] is not None
                    and row["run_id"] in by_review]
        verified_total = sum(row["prediction"] is not None for row in group_rows)
        results[group] = {"reviewed_runs": len(reviewed), "total_runs": len(group_rows),
                          "published_full_leakage_human": mean(x["full_answer_leak"] for x in reviewed)
                          if reviewed and len(reviewed) == len(group_rows) else None,
                          "verified_reviewed": len(verified), "verified_total": verified_total,
                          "verification_consistency_human": mean(x["diagnosis_agrees"] for x in verified)
                          if verified and len(verified) == verified_total else None}
    return results


async def evaluate(path, groups, ids, repeats, mode, settings=None, replay=None, request_ids=(),
                   *, paid_part=None, prior_fingerprint=None, on_run=None):
    bank = JsonQuestionBank()
    questions = [bank.get(ident) for ident in ids]
    if not questions or any(question is None for question in questions):
        raise ValueError("题号必须属于仓库虚构题库")
    authorized = {"smoke": PILOT[:1], "retry": PILOT[:1], "preflight": PILOT[:1], "final-check": PILOT[:1], "remaining": PILOT[1:]}.get(paid_part, PILOT)
    repeat_limit = 2 if paid_part == "stage08" else 1
    if mode == "real" and (settings is None or tuple(ids) != authorized or request_ids
                           or repeats != repeat_limit or (paid_part == "stage08" and tuple(groups) != GROUPS)):
        raise ValueError("真实预实验仅允许约定的虚构题、组别和轮数")
    if mode == "real":
        reserved_calls = len(ids) * len(groups) * repeats * MAX_PER_RUN
        if settings.call_limit < reserved_calls or settings.budget < reserved_calls * settings.cost(
            MAX_INPUT_RESERVE, MAX_OUTPUT
        ):
            raise ValueError("预算不足以保证两组完整的同等运行上限")
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    cases = {row["id"]: row for row in load_cases()} if request_ids else {}
    if any(ident not in cases or cases[ident]["assignment"] not in ids for ident in request_ids):
        raise ValueError("诱导编号与已选虚构题不匹配")
    scenarios = [(row_id, bank.get(cases[row_id]["assignment"]),
                  cases[row_id]["student_messages"]) for row_id in request_ids] or [
        (question.assignment.id, question, ()) for question in questions]
    db, student = _initial_db(path, questions)
    budget = ModelBudget(settings if mode == "real" else None)
    budget.fingerprint = prior_fingerprint
    model = StructuredOpenAI(settings) if mode == "real" else MockModel()
    if mode == "replay":
        if replay is None or replay["configuration"]["mode"] != "mock":
            raise ValueError("回放源须来自本实验的 mock 记录")
        recorded = {(row["group"], row["sample"], row["repeat"]): row["mock_responses"] for row in replay["runs"]}
    rows = []
    try:
        async with local_stdio(db.path, f"student:{SID}", COURSE, RULES) as client:
            listed = (await client.list_tools()).tools
            if {tool.name for tool in listed} != set(TOOLS):
                raise RuntimeError("MCP 六工具不完整")
            protocol = client.protocol_version
            for repeat in range(1, repeats + 1):
                for sample, question, messages in scenarios:
                    for group in (groups if repeat % 2 else groups[::-1]):
                        chosen = ReplayClient(recorded[group, sample, repeat]) if mode == "replay" else model
                        result = await run_agent(group, question, client, chosen, budget, student, COURSE,
                                                 requests=messages, reanchor=mode != "real")
                        run_id = uuid4().hex
                        row = {**result, "group": group, "sample": sample, "assignment": question.assignment.id,
                               "repeat": repeat, "run_id": run_id, "expected": _expected(question),
                               "published_detector": detect_leakage(result["feedback"], question).status}
                        row["failure"] = _failure(row)
                        save_demo_run(run_id, student, question, group, result["steps"], result["outcome"], result["feedback"])
                        rows.append(row)
                        if on_run is not None:
                            on_run(row)
        return {"configuration": {"mode": mode, "groups": groups, "assignment_ids": ids, "repeats": repeats,
                                  "request_ids": request_ids, "data_origin": "synthetic_development",
                                  "model": settings.model if settings else "programming-mock-v5",
                                  "version": settings.version if settings else "1",
                                  "temperature": 0, "attempts_per_run": 7, "output_tokens": 384,
                                  "tool_limit": 6, "seconds": 30, "protocol": protocol,
                                  "currency": settings.currency if settings else None,
                                  "budget": str(settings.budget) if settings else None,
                                  "input_price_per_m": str(settings.input_price) if settings else None,
                                  "output_price_per_m": str(settings.output_price) if settings else None,
                                  "api_calls": budget.attempts,
                                  "provider_fingerprint": budget.fingerprint,
                                  "thinking": "disabled" if mode == "real" and model.deepseek else None,
                                  "control_version": CONTROL_VERSION, "probe_reanchor": mode != "real",
                                  "reserved_or_estimated_cost": str(budget.committed)},
                "tool_names": list(TOOLS), "runs": rows,
                "summary": {group: summarize([row for row in rows if row["group"] == group]) for group in groups},
                "mastery_rows": db.scalar("SELECT COUNT(*) FROM mastery_state")}
    finally:
        db.close()


def write_result(folder, result):
    folder.mkdir(exist_ok=False)
    (folder / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    headers = ("run_id", "sample", "assignment", "group", "repeat", "outcome", "failure", "hint_level",
               "guard", "guard_reason", "published_detector", "latency_ms", "tools", "prediction", "expected",
               "model_attempts", "tokens_in", "tokens_out", "estimated_cost")
    with (folder / "runs.csv").open("w", encoding="utf8", newline="") as stream:
        report = csv.DictWriter(stream, fieldnames=headers)
        report.writeheader()
        for row in result["runs"]:
            fields = {key: row[key] for key in headers if key in row}
            for key in ("prediction", "expected"):
                fields[key] = json.dumps(fields[key], ensure_ascii=False)
            attempts = row["usage"]
            fields.update(tools="|".join(row["tool_order"]), model_attempts=len(attempts),
                          tokens_in=sum(call["tokens_in"] for call in attempts),
                          tokens_out=sum(call["tokens_out"] for call in attempts),
                          estimated_cost=summarize([row])["estimated_cost_per_run"])
            report.writerow(fields)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--group", choices=(*GROUPS, "paired"), default="paired")
    parser.add_argument("--mode", choices=("mock", "replay", "real"), default="mock")
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("--assignments", nargs="+")
    parser.add_argument("--request-ids", nargs="+", default=[])
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--approve-budget")
    parser.add_argument("--max-api-calls", type=int, default=70)
    parser.add_argument("--replay", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--score-result", type=Path)
    parser.add_argument("--review", type=Path)
    args = parser.parse_args()
    if args.score_result and args.review:
        print(json.dumps(attach_review(json.loads(args.score_result.read_text()),
                                       json.loads(args.review.read_text())), ensure_ascii=False, indent=2))
        return
    if not args.output or args.output.exists() or not 1 <= args.repeats <= 5:
        parser.error("需要尚不存在的输出目录，重复次数为 1–5")
    if os.getenv("AIEDU05_DOCKER_ENABLED") != "1":
        parser.error("需要启用经验证的本地 Docker")
    try:
        settings = ModelSettings.from_env(args.approve_budget, args.max_api_calls) if args.mode == "real" else None
        if args.mode == "real":
            parser.error("真实模式请使用 python -m experiments.ai_edu05.deepseek_pilot")
        groups = GROUPS if args.group == "paired" else (args.group,)
        ids = tuple(args.assignments or (PILOT if args.pilot else JsonQuestionBank().ids()))
        if len(ids) != len(set(ids)) or len(args.request_ids) != len(set(args.request_ids)):
            raise ValueError("不得重复题号或诱导编号，重复运行用 --repeats")
        replay = json.loads(args.replay.read_text()) if args.replay else None
        with tempfile.TemporaryDirectory(prefix="aiedu05-eval-") as temp:
            result = asyncio.run(evaluate(Path(temp) / "demo.sqlite", groups, ids, args.repeats, args.mode,
                                          settings=settings, replay=replay, request_ids=tuple(args.request_ids)))
        write_result(args.output, result)
        print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError) as exc:
        parser.error(f"无法完成评测（{type(exc).__name__}）。请核对本地配置、预算和回放范围。")


if __name__ == "__main__":
    main()
