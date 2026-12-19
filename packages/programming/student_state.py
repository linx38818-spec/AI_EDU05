"""返回单一知识点的最小掌握状态。"""

from dataclasses import dataclass
from typing import Literal

from packages.core.config import CONFIG
from packages.state.repo import get_mastery


@dataclass
class StudentStateResult:
    status: Literal["ok", "insufficient_evidence", "knowledge_point_not_found"]
    kp_code: str
    p_mastery: float | None
    confidence: float | None
    evidence_count: int
    message: str


def query_mastery(student_id: int, kp_id: int, kp_code: str) -> StudentStateResult:
    """由调用方验证学生与课程权限后读取。"""
    row = get_mastery(student_id, kp_id)
    if row is None:
        return StudentStateResult("insufficient_evidence", kp_code, None, None, 0,
                                  "数据不足，仅供参考。")
    count = row["evidence_count"]
    if count < CONFIG.teaching.min_evidence_for_report:
        return StudentStateResult("insufficient_evidence", kp_code, row["p_mastery"],
                                  row["confidence"], count, "数据不足，仅供参考。")
    return StudentStateResult("ok", kp_code, row["p_mastery"], row["confidence"], count, "")
