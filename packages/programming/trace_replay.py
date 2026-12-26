"""独立、限班级的虚构编程辅导轨迹快照。"""

import re

from packages.core.db import dumps, get_db, loads
from packages.core.timeutil import now_str
from packages.programming.answer_leakage import FALLBACK, guard_feedback
from packages.programming.question_bank import DEVELOPMENT_ORIGIN


RUN_ID = re.compile(r"[0-9a-f]{32}")
SECRET = re.compile(
    r"(?i)\b(?:api[_-]?key|password|secret|token)\s*=|-----BEGIN .*PRIVATE KEY|\bsk-[a-z0-9_-]{16,}"
)
SAFE_FIELDS = {
    "transition": ("previous", "target"),
    "tool": ("tool", "status", "case_id", "exit_code", "phase", "passed"),
    "tool_error": ("tool", "phase", "reason"),
    "model_result": ("status", "hypothesis_id"),
    "model_request": ("purpose",),
    "model_usage": ("status", "model", "version", "tokens_in", "tokens_out",
                    "latency_ms", "estimated_cost", "usage_known", "attempt"),
    "student_focus": ("focus",),
    "run_context": ("execution", "model_source", "reason"),
    "transport": ("status",),
    "isolated_copy": ("line",),
    "candidate_reanchored": ("from_line","to_line"),
    "verification": ("status", "reason", "line", "improvements", "regressions"),
    "hint_selected": ("level", "status", "reason"),
    "leakage_check": ("verdict", "reason"),
    "feedback": ("level",),
    "thought": ("intent",),
    "action": ("action", "tool", "variant"),
    "observation": ("tool", "status", "reason", "code", "exit_code", "evidence_count", "hit_count", "passed"),
    "error": ("status",),
    "conclusion": ("error_type", "line"),
}


def _allow_fields(raw, keys):
    selected = {}
    for key in keys:
        if key not in raw:
            continue
        value = raw[key]
        if isinstance(value, str) and (len(value) > 128 or SECRET.search(value)):
            continue
        if isinstance(value, list):
            value = [part for part in value if isinstance(part, str)
                     and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", part)]
        if value is None or isinstance(value, (str, int, float, list)):
            selected[key] = value
    return selected


def _project(steps):
    allowed = []
    for row in steps[:100]:
        kind = row.get("kind")
        if kind not in SAFE_FIELDS:
            continue
        if kind == "thought" and row.get("intent") not in {
            "收集静态线索", "检查单次运行状态", "复现或复测作业用例", "查询静态规则含义",
            "读取本次获准学生的状态", "定位获准课程资料", "结束并生成提示",
        }:
            continue
        item = {"sequence": len(allowed) + 1, "kind": kind,
                **_allow_fields(row, ("stage", "elapsed_ms", *SAFE_FIELDS[kind]))}
        if kind in {"tool", "observation"}:
            if "findings" in row:
                item["findings"] = [_allow_fields(value, ("code", "line")) for value in row["findings"]]
            if "cases" in row:
                item["cases"] = [_allow_fields(value, ("id", "case_id", "status")) for value in row["cases"]]
        allowed.append(item)
    return allowed


def save_demo_run(run_id, student_id, question, agent, steps, outcome, feedback, *, source=None):
    """受信 CLI 将已知题目错例存入启用的本地演示数据库。"""
    if (not RUN_ID.fullmatch(run_id) or question.assignment.origin != DEVELOPMENT_ORIGIN
            or len(steps) >= 99):
        raise ValueError("回放仅允许有界的虚构开发会话。")
    db = get_db()
    student = db.query_one("SELECT klass FROM student WHERE id=?", (student_id,))
    if student is None or not student["klass"]:
        raise ValueError("回放需要已分班的演示学生。")
    if source is None:
        source = question.incorrect
    source = "[已脱敏]" if SECRET.search(source) else source
    rows = _project(steps)
    safe_message, _ = guard_feedback(feedback, question)
    rows.append({"kind": "published_feedback", "sequence": len(rows) + 1,
                 "message": safe_message if not SECRET.search(safe_message) else FALLBACK})
    db.execute(
        "INSERT INTO programming_replay(run_id,student_id,klass,assignment_id,agent,source,steps,"
        "outcome,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (run_id, student_id, student["klass"], question.assignment.id, agent, source,
         dumps(rows), outcome, now_str()),
    )


def teacher_list(klasses):
    if not klasses:
        return []
    marks = ",".join("?" for _ in klasses)
    return get_db().query(
        "SELECT r.run_id,r.assignment_id,r.agent,r.outcome,r.created_at,d.session_id,d.turn,d.mode"
        " FROM programming_replay r LEFT JOIN programming_dialogue d ON d.run_id=r.run_id"
        " JOIN student s ON s.id=r.student_id AND s.klass=r.klass"
        f" WHERE r.klass IN ({marks}) ORDER BY r.created_at DESC,r.run_id LIMIT 100",
        klasses,
    )


def teacher_detail(run_id, klasses):
    if not RUN_ID.fullmatch(run_id) or not klasses:
        return None
    row = get_db().query_one(
        "SELECT r.run_id,r.klass,r.assignment_id,r.agent,r.source,r.steps,r.outcome,r.created_at,"
        " d.session_id,d.turn,d.mode"
        " FROM programming_replay r LEFT JOIN programming_dialogue d ON d.run_id=r.run_id"
        " JOIN student s ON s.id=r.student_id AND s.klass=r.klass"
        " WHERE r.run_id=?", (run_id,),
    )
    if row is None or row.pop("klass") not in klasses:
        return None
    row["steps"] = loads(row["steps"], [])
    if row["session_id"]:
        row["turns"] = get_db().query(
            "SELECT r.run_id,d.turn,r.outcome FROM programming_dialogue d"
            " JOIN programming_replay r ON d.run_id=r.run_id"
            " JOIN programming_replay current ON current.run_id=?"
            " WHERE d.session_id=? AND r.student_id=current.student_id"
            " AND r.klass=current.klass AND r.assignment_id=current.assignment_id ORDER BY d.turn",
            (run_id, row["session_id"]),
        )
    return row
