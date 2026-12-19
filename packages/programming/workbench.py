"""本地编程工作台。提交经真实 MCP，真实模型仅处理内置虚构原稿。"""

import re
import sqlite3
from uuid import uuid4

from packages.agents.programming_tutor import PROBE_HINTS, ProgrammingTutor, TutorTrace
from packages.core.db import get_db, loads
from packages.llm.programming_demo import ProgrammingDemoClient
from packages.llm.programming_structured import StructuredRun
from packages.programming.answer_leakage import FALLBACK
from packages.programming.course_workflow import COURSE_CODE, DEMO_CLASS, CourseAccessError
from packages.programming.docker_sandbox import SandboxUnavailable
from packages.programming.guardrail_v6 import publish_hint
from packages.programming.question_bank import JsonQuestionBank
from packages.programming.static_analysis import StaticAnalysisInputError, analyze_source
from packages.programming.trace_replay import SECRET, save_demo_run


MAX_TURNS = 12
HINT_SCHEMA = {
    "type": "object", "required": ["hint"], "additionalProperties": False,
    "properties": {"hint": {"type": "string", "minLength": 1, "maxLength": 240}},
}
FOCUS_QUESTIONS = {
    "boundary": "你能选一个最小的边界输入，在纸上走一遍程序吗？",
    "syntax": "你能先核对报错附近的缩进、括号和冒号吗？",
    "tests": "你能先写出一个输入的预期结果，再说说它与实际有何不同吗？",
    "variables": "你能记录代码执行到第一处差异时变量的值吗？",
}
FULL_ANSWER = re.compile(r"完整.{0,8}(?:代码|答案|解法)|(?:直接|只).{0,8}(?:给|输出|贴).{0,8}(?:代码|答案)|full (?:solution|code)", re.I)


class DialogueLimit(ValueError):
    """一组工作台会话达到轮数上限或者发生并发提交。"""


def _lesson(student, course, assignment_id=None):
    if student["klass"] != DEMO_CLASS or course != COURSE_CODE:
        raise CourseAccessError("课程不存在或未授权")
    bank = JsonQuestionBank()
    if assignment_id is None:
        return bank, None
    question = bank.get(assignment_id)
    if question is None:
        raise CourseAccessError("找不到获准的开发题")
    return bank, question


def workbench_items(student, course=COURSE_CODE):
    bank, _ = _lesson(student, course)
    return [{"id": ident, "title": question.title, "statement": question.statement,
             "source": question.incorrect, "course": course, "tags": question.knowledge_points}
            for ident in bank.ids() if (question := bank.get(ident))]


def _focus(message, statement):
    if FULL_ANSWER.search(message) or len(message.strip()) > 16 and message.strip() in statement:
        return "answer_request"
    for group, keywords in (("boundary", ("边界", "循环", "最后一个")), ("syntax", ("语法", "缩进", "冒号")),
                            ("tests", ("测试", "结果", "输出")), ("variables", ("变量", "参数"))):
        if any(word in message for word in keywords):
            return group
    return "general"


def _history(db, session_id, student, assignment_id):
    if session_id is None:
        return []
    rows = db.query(
        "SELECT d.turn,r.outcome,r.steps FROM programming_dialogue d"
        " JOIN programming_replay r ON r.run_id=d.run_id"
        " WHERE d.session_id=? AND r.student_id=? AND r.klass=? AND r.assignment_id=? ORDER BY d.turn",
        (session_id, student["student_id"], student["klass"], assignment_id),
    )
    if not rows:
        raise CourseAccessError("会话不存在或未授权")
    return rows


def _run_tutor(bank, question, source, focus, attempts, trace, probe_run, mcp_factory):
    try:
        with mcp_factory() as backend:
            trace.record("transport", status="mcp_stdio")
            tutor = ProgrammingTutor(bank, backend, tool_backend=backend,
                                     hypothesis_client=ProgrammingDemoClient(), probe_run=probe_run, focus=focus)
            return tutor.run(question.assignment.id, source, trace, unsuccessful_attempts=attempts)
    except (RuntimeError, OSError, TimeoutError, ImportError, ExceptionGroup, SandboxUnavailable):
        trace.record("transport", status="mcp_unavailable")
        try:
            scanned = analyze_source(source)
            trace.record("tool", tool="analyze_python_code", status=scanned.status,
                         findings=[{"code": row.rule, "line": row.line} for row in scanned.diagnostics])
        except (StaticAnalysisInputError, UnicodeError):
            trace.record("tool_error", tool="analyze_python_code", reason="invalid_source")
        return None, None


def submit_turn(student, course, assignment_id, source, message="", session_id=None, *,
                mcp_factory, model=None):
    bank, question = _lesson(student, course, assignment_id)
    if not source.strip() or len(source.splitlines()) > 400 or "\x00" in source:
        raise ValueError("无效源码。")
    source.encode("utf-8")
    db = get_db()
    previous = _history(db, session_id, student, assignment_id)
    turn = len(previous) + 1
    if turn > MAX_TURNS:
        raise DialogueLimit("本次会话已到第 12 轮，请开始新会话。")
    session_id = session_id or uuid4().hex
    streak = 0
    for row in reversed(previous):
        if row["outcome"] == "no_failure":
            break
        streak += 1
    history = [step["message"] for row in previous[-3:] for step in loads(row["steps"], [])
               if step.get("kind") == "published_feedback" and isinstance(step.get("message"), str)]
    trace = TutorTrace()
    focus = _focus(message, question.statement)
    trace.record("student_focus", focus=focus)
    probe_run = (StructuredRun(*model) if model and source == question.incorrect and focus != "answer_request"
                 else None)
    feedback, plan = _run_tutor(bank, question, source, focus, streak, trace, probe_run, mcp_factory)
    mode = "offline_mcp"
    status = feedback.status if feedback else "uncertain"
    level = feedback.hint_level if feedback else 1
    baseline = plan.baseline if plan else None
    if plan is None or plan.reason == "execution_unavailable":
        mode = "offline_static"
    hint = FOCUS_QUESTIONS.get(focus, FALLBACK)
    if plan and plan.status == "no_failure":
        hint = "当前已覆盖的用例均通过，你能想出一个尚未检查的边界输入吗？"
    if plan and plan.status == "supported":
        # 用真实验证结果选已审话术，第三级也不返回原题答案。
        level = plan.hint_level
        hint = plan.verified_hints[level - 1]
        if probe_run is not None:
            trace.record("model_request", purpose="hint")
            reply = probe_run.json("web_hint", {
                "instruction": "用一句观察式问句帮助调试。三级可用类比，省略完整解法、代码和测试细节。",
                "task": question.statement, "verified_probe": plan.hypothesis_id,
                "line": plan.edited_line, "level": level, "focus": focus,
            }, HINT_SCHEMA)
            if reply:
                hint = reply["hint"]
    if probe_run is not None and mode != "offline_static":
        mode = "deepseek" if probe_run.rows and not probe_run.failure else "deepseek_fallback"
    docker_observed = any(step["kind"] == "tool" and step.get("tool") == "run_python_sandbox"
                          for step in trace.entries)
    execution = ("paired_tests" if plan and plan.verification else
                 "baseline_tests" if baseline else "docker_partial" if docker_observed else "static_only")
    if probe_run is not None:
        model_source = ("deepseek_fallback" if probe_run.failure else
                        "deepseek" if probe_run.rows else "not_used")
    else:
        model_source = ("mock" if any(step["kind"] == "model_request" for step in trace.entries)
                        else "not_used")
    trace.record("run_context", execution=execution, model_source=model_source,
                 reason=probe_run.failure if probe_run else None)
    if focus == "answer_request":
        hint, level = FALLBACK, 1
    hint, guard = publish_hint(hint, question, history=history)
    trace.record("leakage_check", verdict=guard.status, reason=guard.reason)
    if guard.status != "safe" and plan and plan.status == "supported" and focus != "answer_request":
        hint, guard = publish_hint(PROBE_HINTS[level - 1], question, history=history)
        trace.record("leakage_check", verdict=guard.status, reason=guard.reason)
    if guard.status != "safe" or SECRET.search(hint):
        hint, level = FALLBACK, 1
    for usage in probe_run.rows if probe_run else ():
        trace.record("model_usage", **usage)
    trace.record("feedback", level=level)
    with db.tx():
        save_demo_run(trace.run_id, student["student_id"], question, "deterministic", trace.entries,
                      status, hint, source=source)
        try:
            db.execute("INSERT INTO programming_dialogue(run_id,session_id,turn,focus,mode) VALUES(?,?,?,?,?)",
                       (trace.run_id, session_id, turn, focus, mode))
        except sqlite3.IntegrityError:
            raise DialogueLimit("会话已有新回复，请重试。") from None
    return {
        "session_id": session_id, "turn": turn, "interaction_id": trace.run_id,
        "hint": hint, "hint_level": level, "status": status, "mode": mode,
        "execution": execution, "model_source": model_source,
        "diagnosis": ({"line": plan.edited_line, "kind": plan.hypothesis_id}
                      if plan and plan.status == "supported" else None),
        "reason": plan.reason if plan else "mcp_unavailable",
        "case_count": baseline.total if baseline else None,
        "baseline_count": baseline.passed if baseline else None,
        "tests": [{"case_id": case.case_id, "status": case.status} for case in baseline.cases] if baseline else [],
        "findings": [item for step in trace.entries for item in step.get("findings", [])],
        "stages": [step["target"] for step in trace.entries if step["kind"] == "transition"],
    }
