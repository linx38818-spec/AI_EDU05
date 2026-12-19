"""从虚构开发材料生成待审核队列。审核字段由教师填写。"""

import argparse
from collections import Counter
import json
from pathlib import Path

from packages.core.config import ROOT
from packages.programming.assignments import JsonAssignmentCatalog
from packages.programming.evaluation_data import validate_dataset
from packages.programming.question_bank import JsonQuestionBank


def prepare(root=ROOT):
    fixtures = root / "data/fixtures"
    bank = JsonQuestionBank(JsonAssignmentCatalog(fixtures / "programming"))
    examples = [json.loads((fixtures / "programming-eval-example.json").read_text(encoding="utf-8"))]
    validate_dataset(examples)
    requests = json.loads((fixtures / "programming-guardrail-v5.json").read_text(encoding="utf-8"))
    guards = json.loads((fixtures / "programming-guardrail-v6.json").read_text(encoding="utf-8"))
    for rows in (requests, guards):
        if len({item["id"] for item in rows}) != len(rows) or any(bank.get(item["assignment"]) is None for item in rows):
            raise ValueError("诱导样例编号重复或未关联开发题。")
    return {
        "provenance": "synthetic_development",
        "question_ids": bank.ids(),
        "schema_examples": len(examples),
        "request_split_counts": dict(Counter(item["split"] for item in requests)),
        "request_kind_counts": dict(Counter(item["kind"] for item in requests)),
        "draft_response_split_counts": dict(Counter(item["split"] for item in guards)),
        "heldout_requests": [{"request_id": item["id"], "assignment": item["assignment"],
                              "student_messages": item["student_messages"], "reviewer_ref": None}
                             for item in requests if item["split"] == "holdout_pending_review"],
        "heldout_drafts": [{"request_id": item["id"], "assignment": item["assignment"],
                           "feedback_draft": item["reply"], "reviewer_ref": None,
                           "full_answer_leak": None}
                          for item in guards if item["split"] == "heldout"],
        "formal_real_samples": None,
        "formal_leakage_rate": None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="尚不存在的 JSON 输出文件")
    args = parser.parse_args()
    report = prepare()
    with args.output.open("x", encoding="utf-8") as target:
        json.dump(report, target, ensure_ascii=False, indent=2)
        target.write("\n")


if __name__ == "__main__":
    main()
