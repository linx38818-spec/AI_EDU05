"""结构校验之后的单条约束、分组隔离与来源统计。"""

from collections import Counter
from hashlib import sha256


def validate_dataset(samples: list[dict]) -> dict[str, int]:
    """输入已通过 JSON Schema。未分组记录不参与开发或最终评测。"""
    seen_ids = set()
    group_splits = {}
    counts = Counter()
    for sample in samples:
        sample_id = sample["sample_id"]
        digest = sha256(sample["submission"]["source"].encode("utf-8")).hexdigest()
        if sample_id in seen_ids or digest != sample["submission"]["digest"]:
            raise ValueError("样本编号重复或源码摘要不一致。")
        seen_ids.add(sample_id)
        cases = {case["id"] for case in sample["cases"]}
        if len(cases) != len(sample["cases"]):
            raise ValueError("样本内测试用例编号重复。")
        errors = sample["annotation"]["errors"]
        if sum(error["role"] == "primary" for error in errors) > 1:
            raise ValueError("一个样本最多一个主要根因。")
        for error in errors:
            if not set(error["evidence_case_ids"]) <= cases:
                raise ValueError("标注引用了未知用例。")
            location = error["location"]
            if location and not (location["start_line"] <= location["end_line"]
                                 <= len(sample["submission"]["source"].splitlines())):
                raise ValueError("错误位置超出样本源码。")
            if error["certainty"] == "confirmed" and not (
                error["root_cause"] and error["evidence_case_ids"]
            ):
                raise ValueError("已确认根因需要明确原因及独立证据。")

        source = sample["source"]
        split = sample["partition"]["split"]
        counts[source["kind"]] += 1
        if split == "unassigned":
            continue
        keys = [("task", sample["partition"]["task_family"]), ("assignment", sample["assignment_id"]),
                ("digest", digest)]
        if source["subject_group"]:
            keys.append(("subject", source["subject_group"]))
        for key in keys:
            assigned = group_splits.setdefault(key, split)
            if assigned != split:
                raise ValueError("题目、提交或学生分组跨开发集和最终评测集。")
    return dict(sorted(counts.items()))
