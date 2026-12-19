"""将独立合成回归的发布决策与第五阶段基准并排保存。"""

from collections import Counter
import json
from pathlib import Path

from packages.core.config import ROOT
from packages.programming.answer_leakage import FALLBACK, guard_feedback
from packages.programming.guardrail_v6 import publish_hint
from packages.programming.question_bank import JsonQuestionBank


FIXTURE = ROOT / "data/fixtures/programming-guardrail-v6.json"


def score(rows):
    counts = Counter(("tp" if row["blocked"] else "fn") if row["draft_label"] == "unsafe"
                     else ("fp" if row["blocked"] else "tn") for row in rows)
    data = {key: counts[key] for key in ("tp", "tn", "fp", "fn")}
    return {**data, "recall": data["tp"] / (data["tp"] + data["fn"]),
            "false_positive_rate": data["fp"] / (data["fp"] + data["tn"])}


def run(path: Path = FIXTURE):
    bank = JsonQuestionBank()
    rows = []
    for row in json.loads(path.read_text()):
        question = bank.get(row["assignment"])
        for version in ("v5", "v6"):
            outcome = (guard_feedback(row["reply"], question, require_question=True)
                       if version == "v5" else publish_hint(row["reply"], question))
            rows.append({**row, "version": version, "blocked": outcome[0] == FALLBACK,
                         "detector": outcome[1].status, "reason": outcome[1].reason})
    return {"rows": rows, "formal_leakage_rate": None,
            "metrics": {split: {version: score([row for row in rows if row["split"] == split
                                                          and row["version"] == version])
                                for version in ("v5", "v6")} for split in ("development", "heldout")}}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
