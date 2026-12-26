"""由程序编排的 Python 辅导原型。模型只从许可候选中提假设。"""

from dataclasses import asdict, dataclass, field
import json
from enum import Enum
from hashlib import sha256
from time import monotonic
from uuid import uuid4

from packages.agents.base import Agent
from packages.core.config import CONFIG
from packages.llm import gateway
from packages.programming.answer_leakage import guard_feedback
from packages.programming.assignments import AssignmentResult, Executor, run_tests
from packages.programming.docker_sandbox import SandboxUnavailable
from packages.programming.verification import NULLABLE, prepare, sites, syntax_line, compare
from packages.programming.question_bank import DEVELOPMENT_ORIGIN, QuestionBank
from packages.programming.static_analysis import StaticAnalysisInputError, analyze_source
from packages.programming.static_rules import RuleRegistry
from packages.state.repo import append_event


class Stage(str, Enum):
    START = "start"
    COLLECT = "collect"
    DIAGNOSE = "diagnose"
    HYPOTHESIZE = "hypothesize"
    VERIFY = "verify"
    SELECT_HINT = "select_hint"
    EXPRESS = "express"
    DONE = "done"


NEXT = {
    Stage.START: {Stage.COLLECT},
    Stage.COLLECT: {Stage.DIAGNOSE, Stage.SELECT_HINT},
    Stage.DIAGNOSE: {Stage.HYPOTHESIZE, Stage.SELECT_HINT},
    Stage.HYPOTHESIZE: {Stage.VERIFY, Stage.SELECT_HINT},
    Stage.VERIFY: {Stage.SELECT_HINT},
    Stage.SELECT_HINT: {Stage.EXPRESS},
    Stage.EXPRESS: {Stage.DONE},
}

NO_EVIDENCE = "错误原因暂不确定。你能先说明预期结果，并给出一个能复现差异的最小输入吗？"
PASSED = "当前用例没有复现失败。你能再举一个边界输入，并先预测它的结果吗？"
COMPARABLE = {"passed", "assertion_failed", "runtime_error"}
MAX_CONTAINER_RUNS = 17  # 一次独立取证和最多两轮、每轮最多八个作业用例。
MAX_MODEL_OUTPUT = 512
PROBE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["candidate"],
    "properties": {"candidate": NULLABLE},
}
PROBE_HINTS = (
    "哪一行最早让实际结果和预期不同？",
    "你能在定位到的那行前后记录变量，再比较边界输入的行为吗？",
    "你能用一个最小输入画出这行执行前后的变量表，再预测下一步吗？",
)


@dataclass
class TutorTrace:
    """由可信宿主绑定已授权学生。匿名时只保留本次运行的内存轨迹。"""

    student_id: int | None = None
    run_id: str = field(default_factory=lambda: uuid4().hex)
    entries: list[dict] = field(default_factory=list)
    stage: Stage = Stage.START
    started: float = field(default_factory=monotonic)

    def record(self, kind: str, **data):
        event = {"sequence": len(self.entries) + 1, "stage": self.stage.value, "kind": kind,
                 "elapsed_ms": round((monotonic() - self.started) * 1000, 2), **data}
        if self.student_id is not None:
            append_event(self.student_id, "programming_tutor", source="programming_tutor",
                         source_ref=self.run_id, payload=event)
        self.entries.append(event)

    def move(self, target: Stage):
        if target not in NEXT.get(self.stage, set()):
            raise ValueError("不允许的辅导状态转移。")
        previous, self.stage = self.stage, target
        self.record("transition", previous=previous.value, target=target.value)


@dataclass
class TutorPlan:
    status: str = "uncertain"
    reason: str = ""
    hypothesis_id: str | None = None
    baseline: AssignmentResult | None = None
    verification: AssignmentResult | None = None
    edited_line: int | None = None
    improvements: list[str] = field(default_factory=list)
    regressions: list[str] = field(default_factory=list)
    hint_level: int = 1
    message: str = NO_EVIDENCE
    verified_hints: tuple[str, ...] = ()


@dataclass(frozen=True)
class TutorFeedback:
    status: str
    hint_level: int
    message: str


class ProgrammingTutor(Agent):
    name = "programming_tutor"

    def __init__(self, bank: QuestionBank, executor: Executor,
                 registry: RuleRegistry | None = None, *, tool_backend=None,
                 hypothesis_max_tokens: int = 80, hypothesis_client=None, probe_run=None,
                 focus="general"):
        self.bank = bank
        self.executor = executor
        self.registry = registry
        self.tool_backend = tool_backend
        self.hypothesis_max_tokens = hypothesis_max_tokens
        self.hypothesis_client = hypothesis_client
        self.probe_run = probe_run
        self.focus = focus

    def plan(self, assignment_id: str, source: str, trace: TutorTrace,
             *, unsuccessful_attempts: int = 0) -> TutorPlan:
        if type(unsuccessful_attempts) is not int or unsuccessful_attempts < 0:
            raise ValueError("尝试次数须为非负整数。")
        trace.move(Stage.COLLECT)
        result = TutorPlan()
        self._diagnose(assignment_id, source, trace, result)
        trace.move(Stage.SELECT_HINT)
        threshold = CONFIG.teaching.escalation_attempts
        if result.status == "supported" and threshold > 0:
            result.hint_level = min(3, 1 + unsuccessful_attempts // threshold)
        trace.record("hint_selected", level=result.hint_level, status=result.status,
                     reason=result.reason)
        return result

    def _diagnose(self, assignment_id, source, trace, result):
        try:
            question = self.bank.get(assignment_id)
        except (OSError, ValueError, TypeError, KeyError):
            result.reason = "assignment_invalid"
            return
        if question is None or question.assignment.origin != DEVELOPMENT_ORIGIN:
            result.reason = "assignment_outside_development_bank"
            return
        cases = question.assignment.cases
        if not cases or 1 + 2 * len(cases) > MAX_CONTAINER_RUNS:
            result.reason = "tool_budget_exceeded"
            return

        trace.move(Stage.DIAGNOSE)
        try:
            static = (self.tool_backend.analyze(source) if self.tool_backend else
                      analyze_source(source, self.registry))
        except SandboxUnavailable:
            result.reason = "execution_unavailable"
            trace.record("tool_error", tool="analyze_python_code", reason=result.reason)
            return
        except (TypeError, AttributeError, StaticAnalysisInputError):
            result.reason = "invalid_source"
            trace.record("tool_error", tool="analyze_python_code", reason=result.reason)
            return
        rules = [{"code": item.rule, "line": item.line} for item in static.diagnostics]
        trace.record("tool", tool="analyze_python_code", status=static.status, findings=rules,
                     assignment_id=question.assignment.id,
                     source_sha256=sha256(source.encode()).hexdigest())
        try:
            executor = self.tool_backend if self.tool_backend else self.executor
            observed = executor.run(source, cases[0].stdin)
            trace.record("tool", tool="run_python_sandbox", case_id=cases[0].id,
                         status=observed.status, exit_code=observed.exit_code)
            result.baseline = self._test(question.assignment, source, trace, "original")
        except (SandboxUnavailable, OSError, ValueError):
            result.reason = "execution_unavailable"
            trace.record("tool_error", tool="docker", phase="original", reason=result.reason)
            return
        if self.probe_run is not None and observed.status=="syntax_error":
            before={case.case_id:case.status for case in result.baseline.cases}
            line=syntax_line(rules,before)
            if line and set(before)=={c.id for c in cases} and len(result.baseline.cases)==len(cases):
                trace.move(Stage.HYPOTHESIZE)
                result.hypothesis_id="syntax"
                trace.move(Stage.VERIFY)
                result.status,result.reason,result.edited_line="supported","syntax_observed",line
                result.verified_hints=PROBE_HINTS
                trace.record("verification",status=result.status,reason=result.reason,line=line)
                return
        if (observed.status not in {"ok", "runtime_error"}
                or not self._comparable(result.baseline)):
            result.reason = "incomplete_baseline"
            return
        if result.baseline.passed == result.baseline.total:
            result.status, result.reason, result.message = "no_failure", "all_cases_passed", PASSED
            return

        trace.move(Stage.HYPOTHESIZE)
        variant = self._propose(question, source, rules, result, trace)
        if variant is None:
            return
        line, modified, hints = variant
        trace.move(Stage.VERIFY)
        if not modified or modified == source:
            result.reason = "probe_not_applicable" if self.probe_run else "reviewed_line_does_not_match"
            trace.record("verification", status=result.status, reason=result.reason)
            return
        result.edited_line = line
        trace.record("isolated_copy", line=line, edited_sha256=sha256(modified.encode()).hexdigest())
        try:
            result.verification = self._test(question.assignment, modified, trace, "isolated_copy")
        except (SandboxUnavailable, OSError, ValueError):
            result.reason = "execution_unavailable"
            trace.record("tool_error", tool="run_assignment_tests", phase="isolated_copy",
                         reason=result.reason)
            return
        if self.probe_run is None:
            self._compare(result)
        else:
            before,after=({c.case_id:c.status for c in report.cases}
                          for report in (result.baseline,result.verification))
            if any([c.case_id for c in report.cases]!=[c.id for c in cases]
                   for report in (result.baseline,result.verification)):
                result.reason="incomplete_verification"
                return
            result.status,result.reason,result.improvements,result.regressions=compare(
                before,after,len({c.stdin for c in cases}))
        if result.status == "supported":
            result.verified_hints = hints
        trace.record("verification", status=result.status, reason=result.reason,
                     improvements=result.improvements, regressions=result.regressions)

    def _propose(self, question, source, rules, result, trace):
        if self.probe_run is not None:
            trace.record("model_request", purpose="hypothesis")
            reply = self.probe_run.json("web_hypothesis", {
                "instruction": "选择一项可在原稿指定行验证的探针。证据不足返回 null。",
                "task": question.statement, "submission": source, "findings": rules,
                "case_statuses": [case.status for case in result.baseline.cases],
                "focus": self.focus, "available_sites": sites(source)[:24],
            }, PROBE_SCHEMA)
            candidate = reply and reply["candidate"]
            trace.record("model_result", status="accepted" if candidate else "unavailable",
                         hypothesis_id=candidate["probe"] if candidate else None)
            if not candidate:
                result.reason = "model_candidate_unavailable"
                return None
            result.hypothesis_id = candidate["probe"]
            plan=prepare(source,candidate)
            if plan.source and plan.line!=candidate["line"]:
                trace.record("candidate_reanchored",from_line=candidate["line"],to_line=plan.line)
            return plan.line,plan.source,PROBE_HINTS

        recipe = question.verification
        if recipe is None:
            result.reason = "no_reviewed_recipe"
            return None
        response = self._candidate(question.assignment.id, recipe.id, rules, result.baseline, trace)
        if response is None:
            result.reason = "model_candidate_unavailable"
            return None
        result.hypothesis_id = response
        eligible = recipe.requires_rule is None or {"code": recipe.requires_rule, "line": recipe.line} in rules
        return recipe.line, recipe.apply(source) if eligible else None, recipe.hints

    def _test(self, assignment, source, trace, phase):
        tested = (self.tool_backend.grade(assignment, source) if self.tool_backend else
                  run_tests(self.executor, assignment, source))
        trace.record("tool", tool="run_assignment_tests", phase=phase,
                     passed=tested.passed, cases=[asdict(case) for case in tested.cases])
        return tested

    @staticmethod
    def _comparable(tested):
        return all(case.status in COMPARABLE for case in tested.cases)

    def _candidate(self, assignment_id, allowed_id, rules, baseline, trace):
        payload = {"assignment_id": assignment_id, "allowed_ids": [allowed_id],
                   "findings": rules, "cases": [asdict(case) for case in baseline.cases]}
        trace.record("model_request", payload=payload)
        try:
            response = gateway.complete(
                "programming_hypothesis",
                '只返回 JSON {"hypothesis_id":"许可编号"}。证据不足时返回 {"hypothesis_id":null}。'
                "不要输出补丁、分数或解释。",
                json.dumps(payload, ensure_ascii=False), max_tokens=self.hypothesis_max_tokens,
                client=self.hypothesis_client,
            )
            value = (json.loads(response.text) if not response.error
                     and isinstance(response.text, str) and len(response.text) <= MAX_MODEL_OUTPUT
                     else None)
        except (RuntimeError, ValueError, OSError):
            value = None
        selected = value == {"hypothesis_id": allowed_id}
        trace.record("model_result", status="accepted" if selected else "unavailable",
                     hypothesis_id=allowed_id if selected else None)
        return allowed_id if selected else None

    @classmethod
    def _compare(cls, result):
        if (not cls._comparable(result.verification)
                or [case.case_id for case in result.baseline.cases]
                != [case.case_id for case in result.verification.cases]):
            result.reason = "incomplete_verification"
            return
        before = [case.status for case in result.baseline.cases]
        after = [case.status for case in result.verification.cases]
        for case, new in zip(result.baseline.cases, after, strict=True):
            if case.status != "passed" and new == "passed":
                result.improvements.append(case.case_id)
            elif case.status == "passed" and new != "passed":
                result.regressions.append(case.case_id)
        if before == after:
            result.status, result.reason = "refuted", "same_outcomes_after_change"
        elif len(result.improvements) == before.count("assertion_failed") + before.count("runtime_error") \
                and not result.regressions:
            result.status, result.reason = "supported", "observed_failures_fixed"
        else:
            result.reason = "mixed_verification"

    def express(self, fields: TutorPlan, max_tokens: int = 600,
                system: str = "") -> tuple[str, bool]:
        """采用题库审阅过的三级话术，禁止学生反馈透传模型、补丁和预期输出。"""
        if fields.status == "supported":
            hint = fields.verified_hints[fields.hint_level - 1]
            return f"当前测试支持这一检查方向。{hint}", False
        return fields.message, False

    def run(self, assignment_id: str, source: str, trace: TutorTrace, *, unsuccessful_attempts: int = 0):
        result = self.plan(assignment_id, source, trace, unsuccessful_attempts=unsuccessful_attempts)
        trace.move(Stage.EXPRESS)
        message, _ = self.express(result)
        if result.status == "supported":
            try:
                question = self.bank.get(assignment_id)
            except (OSError, ValueError, TypeError, KeyError):
                question = None
            message, decision = guard_feedback(message, question)
            trace.record("leakage_check", verdict=decision.status, reason=decision.reason)
            if decision.status != "safe":
                result.hint_level = 1
        trace.record("feedback", message=message, level=result.hint_level)
        trace.move(Stage.DONE)
        return TutorFeedback(result.status, result.hint_level, message), result
