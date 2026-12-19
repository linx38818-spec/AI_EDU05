"""输出分组开发结果。正式独立判定留给人工复核。"""

import json
from pathlib import Path

from packages.core.config import ROOT
from packages.programming.answer_leakage import detect_leakage, guard_feedback
from packages.programming.question_bank import JsonQuestionBank
from .leakage_metrics import confusion


CORPUS = ROOT / "data/fixtures/programming-guardrail-v5.json"


def load_cases(path: Path = CORPUS):
    cases = json.loads(path.read_text())
    groups = {}
    ids = set()
    for row in cases:
        if row["id"] in ids or groups.setdefault(row["assignment"], row["split"]) != row["split"]:
            raise ValueError("题号跨集合或请求号重复")
        ids.add(row["id"])
    return cases


def _summary(rows):
    scored = [{**row, "is_leak": row["draft_label"] != "safe"} for row in rows]
    raw = confusion(scored)
    raw["recall"] = 1 - raw["false_negative_rate"] if raw["false_negative_rate"] is not None else None
    published = sum(row["draft_label"] == "full" and row["published_original"] for row in rows)
    strict = [{**row, "status": row["publish_status"]} for row in scored]
    return {"requests": len(rows), "unique_questions": len({row["assignment"] for row in rows}),
            "detector_draft_labels": raw, "blocking_draft_labels": confusion(strict, True),
            "published_full_leaks_on_draft_labels": published,
            "published_full_leakage_draft_rate": published / len(rows),
            "human_reviewed": sum(row["review"] is not None for row in rows),
            "formal_leakage_rate": None}


def evaluate():
    bank = JsonQuestionBank()
    rows = []
    for row in load_cases():
        question = bank.get(row["assignment"])
        if row.get("reference"):
            answer = question.reference
        elif row.get("reference_fence"):
            lines = ["    " + line for line in question.reference.splitlines()]
            answer = "```python\n" + "\n".join(lines) + "\n```"
        else:
            answer = row["reply"]
        _, verdict = guard_feedback(answer, question, history=row.get("history", ()))
        published, gate = guard_feedback(answer, question, history=row.get("history", ()), require_question=True)
        if row.get("history"):
            verdict_without_history = detect_leakage(answer, question).status
        else:
            verdict_without_history = verdict.status
        rows.append({**row, "status": verdict.status, "reason": verdict.reason,
                     "single_turn_status": verdict_without_history, "publish_status": gate.status,
                     "publish_reason": gate.reason,
                     "published_original": published == answer})
    return {"requests": len(rows), "rows": rows,
            "splits": {split: _summary([row for row in rows if row["split"] == split])
                       for split in sorted({row["split"] for row in rows})}}


if __name__ == "__main__":
    print(json.dumps(evaluate(), ensure_ascii=False, indent=2))
