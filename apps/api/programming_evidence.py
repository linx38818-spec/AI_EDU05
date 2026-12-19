"""从本地归档读取可公开展示的实验汇总字段。"""

from pathlib import Path
import json

from packages.core.config import ROOT


EVIDENCE = ROOT / "docs/AI_EDU05/evidence"
DATASETS = (
    ("deepseek-1214", "DeepSeek 1214 · 虚构题真实配对", "final-acceptance/paired/result.json"),
    ("mock-docker", "第八阶段 Mock · 真实 Docker", "stage08/mock-docker-pair/result.json"),
    ("mock", "固定模型 · 开发评测", "stage05/paired-mock/result.json"),
    ("pilot", "DeepSeek · 虚构题预实验", "stage06/real-pilot-summary.json"),
)
FIELDS = (
    "unique_assignments", "runs", "location_match_draft", "strict_match_draft",
    "verification_coverage", "verification_consistency_draft",
    "uncertain_rate", "published_detector_flags", "mean_tools", "mean_ms", "p95_ms",
    "model_attempts", "input_tokens", "output_tokens", "estimated_cost_per_run", "reproducibility",
)
FORMAL = [
    ("真实教师标注错例 ≥200", "待采集与审核"),
    ("人工定位准确率与已验证一致率", "待正式评测"),
    ("完整答案泄露率与 ReAct 对照", "待人工盲评"),
    ("真实运行复现率、P95 与单次成本", "待正式评测"),
    ("三周课程试用与一周延迟后测", "待教师安排"),
]


def evidence_board(root: Path = EVIDENCE):
    datasets = []
    for ident, label, relative in DATASETS:
        try:
            data = json.loads((root / relative).read_text(encoding="utf-8"))
            groups = {name: {key: data["summary"][name].get(key) for key in FIELDS}
                      for name in ("deterministic", "react")}
        except (OSError, KeyError, TypeError, ValueError):
            continue
        datasets.append({"id": ident, "label": label, "evidence": relative, "groups": groups})
    return {"datasets": datasets, "formal": [{"target": target, "status": status}
                                             for target, status in FORMAL]}
