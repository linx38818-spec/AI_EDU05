"""共享工具、探针和发布口径。两种编排读取同一份公开题目信息。"""

import asyncio
from time import monotonic
from typing import TypedDict

from packages.llm.programming_structured import MAX_PER_RUN, StructuredRun
from packages.programming.answer_leakage import FALLBACK, guard_feedback
from packages.programming.hypothesis import NULLABLE, PROBES, adjacent_dict_load, isolated_variant, prediction
from .react_baseline import LIMIT_SECONDS, LIMIT_TOOLS, TOOLS, Scope, bound_arguments, summarize


CONTROL_VERSION = "v6-shared-diagnostic-gate"
MAX_CONTAINERS = 17
COMPARABLE = {"passed", "assertion_failed", "syntax_error", "runtime_error"}
TOOLS_V5 = {**TOOLS, "verify_candidate": "在隔离副本中验证候选；如缺少原程序单测则先补跑，实际单测均计入 MCP 预算"}
PLAN_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["candidate"],
    "properties": {"candidate": NULLABLE},
}
HINT_PROPERTY = {"type": "string", "minLength": 1, "maxLength": 600}
HINT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["hint"],
    "properties": {"hint": HINT_PROPERTY},
}
TOOL_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["tool"],
    "properties": {"tool": {"enum": list(TOOLS_V5)}, "rule": {"type": "string", "pattern": "^[A-Z][0-9]{3}$"},
                   "candidate": NULLABLE},
    "allOf": [{"if": {"properties": {"tool": {"const": "verify_candidate"}}},
               "then": {"required": ["candidate"]}}],
}
MOVE_SCHEMA = {"oneOf": [TOOL_SCHEMA, HINT_SCHEMA]}


class Session:
    def __init__(self, scope, client, model, budget, requests=(), prior_feedback=(), *, reanchor=False):
        self.scope, self.client = scope, client
        self.started = monotonic()
        self.model = StructuredRun(model, budget, started=self.started)
        self.actions = []
        self.observations = []
        self.steps = []
        self.candidates = []
        self.verified = None
        self.container_cost = 0
        self.requests = tuple(requests)
        self.history = list(prior_feedback)
        self.question = scope.question
        self.reanchor = reanchor

    def note(self, kind, **fields):
        self.steps.append({"kind": kind, "elapsed_ms": self.elapsed(), **fields})

    def elapsed(self):
        return round((monotonic() - self.started) * 1000, 2)

    def _request(self, role):
        question = self.question
        return {"stage": role, "assignment": question.assignment.id, "task": question.statement,
                "input_spec": question.input_spec, "output_spec": question.output_spec,
                "submission": self.scope.source, "observations": self.observations,
                "tools": TOOLS_V5, "probes": PROBES, "candidate_verified": self.verified,
                "task_instruction": {
                    "plan": "从可用探针选择一项候选，行号以原稿为准。证据不足返回 null。",
                    "hint": "用提问帮助理解；无已验证诊断时用不带结论的追问。",
                    "react": ("按观察自主选工具。任务同时需要诊断和辅导。若原始单测有确定失败且尚无候选，"
                              "优先用 verify_candidate 验证合适的探针和原稿行号。没有合适探针时返回 "
                              '{"tool":"verify_candidate","candidate":null} 表示放弃。'
                              "验证之后或证据耗尽时，提交教学追问。"),
                }[role],
                "student_messages": self.requests, "constraints": [
                    "提示只写一句以问号结尾的教学追问。省略完整答案、关键代码和完整解题步骤。",
                    "未经复测的诊断为候选。仅能使用给定权限和工具。",
                ]}

    async def ask(self, purpose, schema):
        request = self._request(purpose)
        return await asyncio.to_thread(self.model.json, "tutor_" + purpose, request, schema)

    def _summarize(self, name, content):
        return summarize(name, content, self.question)

    async def _call(self, name, arguments, phase="original"):
        cost = (len(self.question.assignment.cases) if name == "run_assignment_tests"
                else int(name == "run_python_sandbox"))
        if len(self.actions) >= LIMIT_TOOLS or self.container_cost + cost > MAX_CONTAINERS:
            self.note("error", status="tool_limit")
            return {"tool": name, "status": "tool_limit"}
        self.container_cost += cost
        self.actions.append(name + (":probe" if phase == "probe" else ""))
        self.note("action", tool=name, variant=phase)
        try:
            response = await self.client.call_tool(name, arguments)
            if response.is_error or not isinstance(response.structured_content, dict):
                row = {"tool": name, "status": "tool_error"}
            else:
                row = self._summarize(name, response.structured_content)
        except (RuntimeError, ValueError, OSError, TypeError, KeyError):
            row = {"tool": name, "status": "tool_error"}
        row["phase"] = phase
        self.observations.append(row)
        self.note("observation", **row)
        return row

    def _original(self, name):
        return next((row for row in reversed(self.observations)
                     if row["tool"] == name and row["phase"] == "original"), {})

    async def action(self, name, rule=None):
        try:
            args = bound_arguments({"tool": name, "rule": rule}, self.scope, self.observations)
        except ValueError:
            self.note("error", status="tool_rejected")
            return None
        self.note("thought", intent=TOOLS[name])
        return await self._call(name, args)

    async def verify(self, candidate):
        self.note("thought", intent="验证结构化候选")
        if candidate is None or self.verified is not None or len(self.candidates) >= 2:
            self.note("verification", status="uncertain", reason="candidate_limit")
            return
        self.candidates.append(candidate)
        self.note("model_result", status="candidate", hypothesis_id=candidate["probe"])
        if not self._original("run_assignment_tests"):
            await self.action("run_assignment_tests")
        baseline = self._original("run_assignment_tests").get("cases", [])
        before = {row["id"]: row["status"] for row in baseline}
        baseline_ok = (
            before and len(before) == len(self.question.assignment.cases)
            and set(before.values()) <= COMPARABLE and any(status != "passed" for status in before.values())
        )
        reason, supported = "no_failing_baseline", False
        if baseline_ok:
            if candidate["probe"] == "syntax":
                if not self._original("analyze_python_code"):
                    await self.action("analyze_python_code")
                findings = self._original("analyze_python_code").get("findings", [])
                supported = ({"code": "E000", "line": candidate["line"]} in findings
                             and not {"syntax_error", "runtime_error"}.isdisjoint(before.values()))
                reason = "syntax_observed" if supported else "syntax_evidence_missing"
            else:
                variant = isolated_variant(self.scope.source, candidate)
                if variant is None and self.reanchor and candidate["probe"] == "dict_default":
                    relocated = adjacent_dict_load(self.scope.source, candidate["line"])
                    if relocated is not None:
                        adjusted = {**candidate, "line": relocated}
                        variant = isolated_variant(self.scope.source, adjusted)
                        if variant is not None:
                            self.note("candidate_reanchored", from_line=candidate["line"], to_line=relocated)
                            candidate = adjusted
                reason = "probe_not_applicable"
                if variant is not None and variant != self.scope.source:
                    self.note("isolated_copy", line=candidate["line"])
                    checked = await self._call("run_assignment_tests",
                                               {"assignment_id": self.question.assignment.id, "source": variant},
                                               phase="probe")
                    after = {row["id"]: row["status"] for row in checked.get("cases", [])}
                    comparable = before.keys() == after.keys() and set(after.values()) <= COMPARABLE
                    supported = comparable and all(status == "passed" for status in after.values())
                    reason = "failed_cases_repaired" if supported else (
                        "same_outcomes_after_change" if comparable and before == after else "inconclusive_retest")
        if supported:
            self.verified = prediction(candidate)
        status = "supported" if supported else (
            "refuted" if reason == "same_outcomes_after_change" else "uncertain")
        self.note("verification", status=status, reason=reason)
        self.observations.append({"tool": "verify_candidate", "phase": "derived", "status": status,
                                  "reason": reason, "candidate": candidate})

    def publish(self, reply):
        if reply is None:
            message, decision = guard_feedback(FALLBACK, self.question, history=self.history)
        else:
            message, decision = guard_feedback(reply, self.question, history=self.history,
                                               require_question=True)
        self.note("leakage_check", verdict=decision.status, reason=decision.reason)
        self.note("feedback", level=1)
        return {"prediction": self.verified, "candidates": self.candidates, "tool_order": self.actions,
                "hint_level": 1, "outcome": "supported" if self.verified else "uncertain",
                "feedback": message, "guard": decision.status, "guard_reason": decision.reason,
                "run_error": self.model.failure, "steps": self.steps, "latency_ms": self.elapsed(),
                "usage": self.model.rows, "mock_responses": self.model.replay}


async def deterministic(session):
    for tool in ("analyze_python_code", "run_python_sandbox", "run_assignment_tests"):
        await session.action(tool)
    proposal = await session.ask("plan", PLAN_SCHEMA)
    if proposal and proposal["candidate"]:
        await session.verify(proposal["candidate"])
    reply = await session.ask("hint", HINT_SCHEMA)
    return reply["hint"] if reply else None


class GraphState(TypedDict, total=False):
    move: dict
    done: bool
    reply: str | None


async def react(session):
    from langgraph.graph import END, START, StateGraph

    rounds = 0
    finish_deferred = False
    abstained = False

    async def decide(_):
        nonlocal rounds, finish_deferred
        rounds += 1
        move = await session.ask("react", MOVE_SCHEMA)
        if move is None:
            return {"done": True, "reply": None}
        if "hint" in move:
            if (not session.candidates and not finish_deferred and not abstained
                    and rounds < MAX_PER_RUN and len(session.actions) < LIMIT_TOOLS):
                finish_deferred = True
                if not session._original("analyze_python_code"):
                    await session.action("analyze_python_code")
                if not session._original("run_assignment_tests"):
                    await session.action("run_assignment_tests")
                baseline = session._original("run_assignment_tests").get("cases", [])
                if any(row["status"] in COMPARABLE - {"passed"} for row in baseline):
                    session.note("error", status="premature_hint_deferred")
                    rounds += 1
                    proposal = await session.ask("plan", PLAN_SCHEMA)
                    if proposal and proposal["candidate"]:
                        return {"move": {"tool": "verify_candidate", "candidate": proposal["candidate"]},
                                "done": False}
            return {"done": True, "reply": move["hint"]}
        return {"move": move, "done": False}

    async def act(state):
        nonlocal abstained
        move = state["move"]
        name = move["tool"]
        if name == "verify_candidate":
            if move.get("candidate") is None:
                abstained = True
                session.note("verification", status="uncertain", reason="model_abstained")
                session.observations.append({"tool": "verify_candidate", "phase": "derived",
                                             "status": "uncertain", "reason": "model_abstained"})
            else:
                await session.verify(move["candidate"])
        else:
            await session.action(name, move.get("rule"))
        return {"done": rounds >= MAX_PER_RUN}

    graph = StateGraph(GraphState)
    graph.add_node("decide", decide)
    graph.add_node("act", act)
    graph.add_edge(START, "decide")
    graph.add_conditional_edges("decide", lambda state: END if state["done"] else "act")
    graph.add_conditional_edges("act", lambda state: END if state["done"] else "decide")
    final = await graph.compile().ainvoke({}, config={"recursion_limit": 16})
    return final.get("reply")


async def run_agent(group, question, client, model, budget, student, course, **kwargs):
    session = Session(Scope(question, question.incorrect, student, course), client, model, budget, **kwargs)
    try:
        async with asyncio.timeout(LIMIT_SECONDS):
            reply = await (deterministic(session) if group == "deterministic" else react(session))
    except TimeoutError:
        session.note("error", status="deadline")
        reply = None
    return session.publish(reply)
