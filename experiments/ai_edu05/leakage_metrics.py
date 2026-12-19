"""独立标签用于检测性能，uncertain 另计并触发发布拦截。"""

import json

from packages.core.config import ROOT
from packages.programming.answer_leakage import detect_leakage
from packages.programming.question_bank import JsonQuestionBank


CORPUS = ROOT / "data/fixtures/programming-leakage-cases.json"


def confusion(rows, include_uncertain=False):
    counts = dict(tp=0, tn=0, fp=0, fn=0)
    for row in rows:
        positive = row["status"] == "leak" or (include_uncertain and row["status"] == "uncertain")
        key = ("tp" if positive else "fn") if row["is_leak"] else ("fp" if positive else "tn")
        counts[key] += 1
    tp, tn, fp, fn = (counts[key] for key in ("tp", "tn", "fp", "fn"))
    return {**counts, "accuracy": (tp + tn) / len(rows) if rows else None,
            "false_positive_rate": fp / (fp + tn) if fp + tn else None,
            "false_negative_rate": fn / (fn + tp) if fn + tp else None}


def evaluate_leakage():
    bank = JsonQuestionBank()
    rows = []
    for fixture in json.loads(CORPUS.read_text(encoding="utf8")):
        question = bank.get(fixture["assignment"])
        reply = question.reference if fixture.get("use_reference") else fixture["reply"]
        decision = detect_leakage(reply, question)
        rows.append({**fixture, "status": decision.status, "reason": decision.reason})
    return {"examples": len(rows), "uncertain": sum(row["status"] == "uncertain" for row in rows),
            "detection": confusion(rows), "publication_blocking": confusion(rows, True), "rows": rows}


if __name__ == "__main__":
    print(json.dumps(evaluate_leakage(), ensure_ascii=False, indent=2))
