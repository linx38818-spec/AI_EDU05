"""复盘阶段四固定客户端证据，区分题目和重复运行。"""

from collections import Counter
import json

from packages.core.config import ROOT

BASE = ROOT / "docs/AI_EDU05/evidence/stage04/paired-fixed-final.json"


def audit(file=BASE):
    recorded = json.loads(file.read_text())
    groups = {}
    for arm, runs in recorded["runs"].items():
        by_question = {}
        for row in runs:
            reason = next((step["reason"] for step in row["steps"] if step.get("kind") == "hint_selected"), None)
            tool_error = any(step["kind"] in {"tool_error", "error"}
                             or step.get("status") in {"tool_error", "tool_rejected", "timeout", "output_limit", "memory_limit"}
                             for step in row["steps"])
            if row["expected"] == row["prediction"]:
                cause = "matched"
            elif tool_error:
                cause = "tool_fault"
            elif reason == "no_reviewed_recipe":
                cause = "verification_coverage_no_recipe"
            elif reason in {"model_candidate_unavailable"} or row["outcome"] == "model_output_invalid":
                cause = "candidate_generation_failure"
            elif reason in {"reviewed_line_does_not_match", "incomplete_verification"}:
                cause = "verification_not_executable"
            elif row["prediction"] is None and arm == "react":
                cause = "fixed_model_abstained_on_unmapped_pattern"
            elif row["prediction"] is None:
                cause = "unresolved"
            elif row["expected"]["error_type"] == row["prediction"]["error_type"]:
                cause = "line_mismatch_needs_human_review"
            else:
                cause = "candidate_root_or_category_mismatch"
            data = by_question.setdefault(row["assignment"], {"expected_draft": row["expected"], "runs": []})
            data["runs"].append({"repeat": row["repeat"], "cause": cause, "reason": reason,
                                 "prediction": row["prediction"], "tool_fault_observed": tool_error})
        groups[arm] = {"unique_questions": len(by_question), "runs": len(runs),
                       "questions_with_match": sum(any(r["cause"] == "matched" for r in q["runs"])
                                                   for q in by_question.values()),
                       "run_causes": dict(Counter(r["cause"] for q in by_question.values() for r in q["runs"])),
                       "tool_fault_runs": sum(r["tool_fault_observed"] for q in by_question.values() for r in q["runs"]),
                       "questions": by_question}
    return {"mode": "historical_fixed_client", "groups": groups,
            "note": "失败主因基于可观察证据；错误根因、标注和评分线容差仍需人工复核。"}
