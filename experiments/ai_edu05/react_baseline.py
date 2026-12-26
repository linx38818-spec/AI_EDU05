"""独立 LangGraph ReAct 实验入口，按观察请求下一项绑定工具。"""

import asyncio
import json
import os
import re
import sys
from dataclasses import dataclass, field
from time import monotonic
from typing import TypedDict

from packages.agents.programming_tutor import MAX_CONTAINER_RUNS
from packages.core.config import ROOT
from packages.llm import gateway
from packages.programming.assignments import EXCEPTIONS
from packages.programming.answer_leakage import FALLBACK, guard_feedback


TOOLS = {
    "analyze_python_code": "收集静态线索",
    "run_python_sandbox": "检查单次运行状态",
    "run_assignment_tests": "复现或复测作业用例",
    "query_error_patterns": "查询静态规则含义",
    "query_student_state": "读取本次获准学生的状态",
    "search_course_materials": "定位获准课程资料",
}
TYPES = ("syntax", "runtime", "logic", "boundary", "function_parameter", "data_structure", "other")
STATUSES = ("budget_exhausted", "not_run_budget", "ok", "syntax_error", "runtime_error", "output_limit", "memory_limit",
            "timeout", "passed", "assertion_failed", "insufficient_evidence", "not_found", "knowledge_point_not_found")
STATIC_RULE = re.compile(r"[A-Z][0-9]{3}")
LIMIT_SECONDS = 30
LIMIT_ROUNDS = 7
LIMIT_TOOLS = 6
TOKEN_LIMIT = 384


@dataclass(frozen=True)
class Scope:
    question: object
    source: str
    student_id: int
    course: str


@dataclass
class Run:
    started: float = field(default_factory=monotonic)
    steps: list[dict] = field(default_factory=list)
    observations: list[dict] = field(default_factory=list)
    feedback: str = FALLBACK
    verdict: str = "uncertain"
    guard_reason: str = "no_feedback"
    prediction: dict | None = None
    outcome: str = "running"
    tool_calls: int = 0
    rounds: int = 0
    container_runs: int = 0

    def note(self, label, **payload):
        self.steps.append({"sequence": len(self.steps) + 1, "kind": label,
                           "elapsed_ms": round((monotonic() - self.started) * 1000, 2), **payload})


class GraphState(TypedDict, total=False):
    action: dict | None
    done: bool


def _rule_codes(observations):
    return sorted({item["code"] for observation in observations for item in observation.get("findings", [])})


def bound_arguments(action, scope, observations):
    """模型可提交工具名称、已观测规则号和受信变体标签。"""
    tool = action.get("tool")
    question = scope.question
    source = scope.source
    if tool in {"analyze_python_code", "run_python_sandbox", "run_assignment_tests"}:
        variant = action.get("variant", "original")
        if variant == "reviewed" and tool == "run_assignment_tests":
            recipe = question.verification
            if recipe is None or (recipe.requires_rule and recipe.requires_rule not in _rule_codes(observations)):
                raise ValueError("variant_not_authorized")
            source = recipe.apply(source)
            if source is None:
                raise ValueError("variant_not_authorized")
        elif variant != "original":
            raise ValueError("variant_not_authorized")
        if tool == "analyze_python_code":
            return {"source": source}
        if tool == "run_python_sandbox":
            return {"source": source, "stdin": question.assignment.cases[0].stdin}
        return {"source": source, "assignment_id": question.assignment.id}
    if tool == "query_error_patterns":
        rule = action.get("rule")
        if not isinstance(rule, str) or rule not in _rule_codes(observations):
            raise ValueError("rule_not_observed")
        return {"rule_code": rule}
    kp = question.knowledge_points[0]
    if tool == "query_student_state":
        return {"student_id": scope.student_id, "kp_code": kp}
    if tool == "search_course_materials":
        return {"course_code": scope.course, "query": kp, "limit": 3}
    raise ValueError("tool_not_allowed")


def _valid_position(value):
    return type(value) is int and 1 <= value <= 400


def _status(value):
    return value if value in STATUSES else "other"


def summarize(tool, data, question):
    """仅发布结构化状态。stdout、stderr、讲义原文和隐藏样例不进入模型或轨迹。"""
    row = {"tool": tool, "status": _status(data.get("status", "ok"))}
    if tool == "analyze_python_code":
        row["findings"] = [
            {"code": finding["rule"], "line": finding["line"]}
            for finding in data["diagnostics"][:100]
            if _valid_position(finding["line"]) and STATIC_RULE.fullmatch(finding["rule"])
        ]
    elif tool == "run_assignment_tests":
        allowed = {case.id for case in question.assignment.cases}
        row["cases"] = [{"id": case["case_id"], "status": _status(case["status"])}
                        for case in data["cases"] if case["case_id"] in allowed]
        if (len(row["cases"])!=len(data["cases"]) or len(row["cases"])!=len(allowed)
                or {c["id"] for c in row["cases"]}!=allowed
                or data.get("assignment_id",question.assignment.id)!=question.assignment.id):
            return {"tool":tool,"status":"tool_error"}
        for case, raw in zip(row["cases"],data["cases"],strict=True):
            if raw.get("exception_hint") in EXCEPTIONS and case["status"] in ("syntax_error","runtime_error"):
                case["exception_hint"]=raw["exception_hint"]
                if _valid_position(raw.get("trigger_line")):
                    case["trigger_line"]=raw["trigger_line"]
        row["passed"] = sum(case["status"] == "passed" for case in row["cases"])
    elif tool == "run_python_sandbox":
        row["exit_code"] = data["exit_code"]
    elif tool == "query_error_patterns":
        rule = data.get("rule")
        if rule and STATIC_RULE.fullmatch(rule["rule_code"]):
            row["code"] = rule["rule_code"]
    elif tool == "query_student_state":
        row["evidence_count"] = data["evidence_count"]
    elif tool == "search_course_materials":
        row["hit_count"] = len(data["hits"])
    return row


def _read_move(response):
    if response.error or not isinstance(response.text, str) or len(response.text) > 4096:
        raise ValueError("model_output_unavailable")
    move = json.loads(response.text)
    if not isinstance(move, dict):
        raise ValueError("model_output_invalid")
    if move.get("type") == "tool" and set(move) <= {"type", "tool", "rule", "variant"}:
        if isinstance(move.get("tool"), str) and move["tool"] in TOOLS:
            return move
    if move.get("type") == "finish" and set(move) <= {"type", "error_type", "line", "hint"}:
        if isinstance(move.get("hint"), str) and move.get("error_type") in (*TYPES, None):
            if move.get("line") is None or _valid_position(move["line"]):
                return move
    raise ValueError("model_output_invalid")


class ReactBaseline:
    def __init__(self, *, seconds=LIMIT_SECONDS):
        if not 0 < seconds <= LIMIT_SECONDS:
            raise ValueError("invalid_deadline")
        self.seconds = seconds

    async def run(self, scope, client):
        from langgraph.graph import END, START, StateGraph

        run = Run()

        async def decide(_):
            if run.rounds >= LIMIT_ROUNDS:
                run.outcome = "round_limit"
                return {"action": None, "done": True}
            run.rounds += 1
            payload = {"mode": "react", "assignment": scope.question.assignment.id,
                       "task": scope.question.statement, "tools": TOOLS,
                       "observations": run.observations, "error_types": TYPES,
                       "allowed_rules": _rule_codes(run.observations)}
            try:
                response = await asyncio.to_thread(
                    gateway.complete, "programming_react",
                    "按实际观察决定下一步。工具格式 {type:tool,tool,rule?,variant?}，"
                    "作业变体为 original 或 reviewed。停止格式 {type:finish,error_type,line,hint}，"
                    "未知字段用 null。仅输出合法 JSON，不输出私密推理。学员提示避免直接给答案。",
                    json.dumps(payload, ensure_ascii=False), TOKEN_LIMIT,
                )
                move = _read_move(response)
            except (ValueError, OSError, RuntimeError):
                run.outcome = "model_output_invalid"
                run.note("error", status=run.outcome)
                return {"action": None, "done": True}
            if move["type"] == "finish":
                run.note("thought", intent="结束并生成提示")
                if move.get("error_type") and move.get("line"):
                    run.prediction = {"error_type": move["error_type"], "line": move["line"]}
                run.feedback, decision = guard_feedback(move["hint"], scope.question)
                run.verdict, run.guard_reason = decision.status, decision.reason
                run.outcome = "finished"
                run.note("action", action="finish")
                run.note("observation", status=run.verdict, reason=run.guard_reason)
                return {"action": None, "done": True}
            if run.tool_calls >= LIMIT_TOOLS:
                run.outcome = "tool_limit"
                return {"action": None, "done": True}
            run.note("thought", intent=TOOLS[move["tool"]])
            return {"action": move, "done": False}

        async def act(state):
            move = state["action"]
            name = move["tool"]
            run.tool_calls += 1
            variant = "reviewed" if move.get("variant") == "reviewed" else "original"
            run.note("action", tool=name, variant=variant)
            try:
                arguments = bound_arguments(move, scope, run.observations)
                cost = {"run_assignment_tests": len(scope.question.assignment.cases),
                        "run_python_sandbox": 1}.get(name, 0)
                if run.container_runs + cost > MAX_CONTAINER_RUNS:
                    raise ValueError("container_limit")
                run.container_runs += cost
                reply = await client.call_tool(name, arguments)
                if reply.is_error or not isinstance(reply.structured_content, dict):
                    observation = {"tool": name, "status": "tool_error"}
                else:
                    observation = summarize(name, reply.structured_content, scope.question)
            except (ValueError, OSError, RuntimeError, TypeError, KeyError):
                observation = {"tool": name, "status": "tool_rejected"}
            run.observations.append(observation)
            run.note("observation", **observation)
            return {"action": None}

        builder = StateGraph(GraphState)
        builder.add_node("decide", decide)
        builder.add_node("act", act)
        builder.add_edge(START, "decide")
        builder.add_conditional_edges("decide", lambda value: END if value["done"] else "act")
        builder.add_edge("act", "decide")
        try:
            async with asyncio.timeout(self.seconds):
                await builder.compile().ainvoke({}, config={"recursion_limit": 2 * LIMIT_ROUNDS + 2})
        except TimeoutError:
            run.outcome = "deadline"
            run.note("error", status=run.outcome)
        if run.outcome != "finished":
            run.feedback, run.verdict, run.prediction = FALLBACK, "uncertain", None
        return run


def local_stdio(db_path, token, course, rules_file=None, *, assignments_dir=None, runtime_trace=False):
    """整个实验只使用本机 stdio 和本地虚构库。"""
    from mcp import Client, StdioServerParameters

    env = {key: os.environ[key] for key in (
        "PATH", "AIEDU05_DOCKER_ENABLED", "AIEDU05_DOCKER_SOCKET", "AIEDU05_DOCKER_IMAGE",
    ) if key in os.environ}
    env.update(AIEDU_MCP_DB_PATH=str(db_path), AIEDU_MCP_AUTH_TOKEN=token, AIEDU_MCP_COURSES=course)
    if rules_file is not None:
        env["AIEDU05_RULES_FILE"] = str(rules_file)
    if runtime_trace:
        env["AIEDU_MCP_RUNTIME_COURSE"]=course
    if assignments_dir is not None:
        env["AIEDU05_ASSIGNMENTS_DIR"] = str(assignments_dir)
    return Client(StdioServerParameters(command=sys.executable, args=["-m", "apps.mcp.server"],
                                        cwd=ROOT, env=env))
