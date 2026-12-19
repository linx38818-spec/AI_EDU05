"""stdio 启动配置与现有教学数据的授权边界。"""

from os import getenv
from pathlib import Path

from apps.api import auth
from apps.api.microapi import HTTPError, Request
from packages.core.db import Database, set_db
from packages.graph.models import KnowledgePoint
from packages.graph.repo import get_course_by_id, get_kp_by_code


class QueryAccessError(ValueError):
    """可安全返回给 MCP 调用方的访问错误。"""


_configured_db: Database | None = None


def configure_database() -> None:
    """仅由专用 stdio 进程启动时调用，数据库路径来自受信任的宿主配置。"""
    global _configured_db
    path = getenv("AIEDU_MCP_DB_PATH")
    if path:
        _configured_db = Database(f"sqlite:///{Path(path).resolve()}", read_only=True)
        set_db(_configured_db)


def require_course(course_code: str) -> None:
    allowed = {code.strip() for code in getenv("AIEDU_MCP_COURSES", "").split(",")}
    if course_code not in allowed:
        raise QueryAccessError("该课程未获授权。")


def require_principal() -> Request:
    token = getenv("AIEDU_MCP_AUTH_TOKEN", "")
    # 考试会话仅用于考试端，避免进入可能处理会话状态的解析路径。
    if _configured_db is None or token.partition(":")[0] not in {"student", "teacher"}:
        raise QueryAccessError("只读数据库或教学身份未配置。")
    try:
        return Request(principal=auth.resolve(token))
    except HTTPError:
        raise QueryAccessError("教学身份无效。") from None


def require_student(req: Request, student_id: int) -> None:
    try:
        auth.assert_can_view_student(req, student_id)
    except HTTPError as exc:
        message = "学生不存在。" if exc.status == 404 else "无权读取该学生的状态。"
        raise QueryAccessError(message) from None


def require_global_teacher(req: Request) -> None:
    # 错误模式库按全库聚合，只有负责全部班级的教师才能读取。
    if req.principal["role"] != "teacher" or req.principal["klasses"]:
        raise QueryAccessError("错误模式库聚合查询仅限全班级教师。")


def authorized_kp(kp_code: str) -> KnowledgePoint | None:
    kp = get_kp_by_code(kp_code)
    if kp is not None:
        course = get_course_by_id(kp.course_id)
        if course is None:
            raise QueryAccessError("找不到知识点的归属课程。")
        require_course(course["code"])
    return kp
