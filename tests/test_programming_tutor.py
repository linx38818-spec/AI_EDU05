"""程序编排、固定候选、权限边界和真实 Docker 闭环。"""

import json
import os
from dataclasses import replace
from unittest.mock import patch

from packages.agents.programming_tutor import NO_EVIDENCE, ProgrammingTutor, Stage, TutorTrace
from packages.core.config import CONFIG
from packages.llm import gateway
from packages.llm.base import LLMResponse
from packages.llm.programming_demo import ProgrammingDemoClient
from packages.programming.docker_sandbox import DockerSandbox, ExecutionResult, SandboxUnavailable
from packages.programming.question_bank import JsonQuestionBank
from packages.state import repo, tracker
from tests.base import DBTestCase, OfflineLLMMixin


class MockExecutor:
    def __init__(self, fallback=None, error_at=None):
        self.calls = []
        self.fallback = fallback
        self.error_at = error_at

    def run(self, source, stdin="", timeout_seconds=3):
        self.calls.append((source, stdin))
        if self.error_at == len(self.calls):
            raise SandboxUnavailable("fake-credential-marker")
        if self.fallback is not None:
            return self.fallback(source, stdin)
        n = int(stdin)
        value = sum(range(1, n + 1 if "range(1, n + 1)" in source else n))
        return ExecutionResult("ok", 0, f"{value}\n", "private-fake-output", False, 1)


class ModelWithResponse(ProgrammingDemoClient):
    def __init__(self, response):
        self.response = response

    def complete_sync(self, messages, **kwargs):
        if isinstance(self.response, Exception):
            raise self.response
        return LLMResponse(text=self.response, model_name="fixture", degraded=True)


class TestTutor(OfflineLLMMixin, DBTestCase):
    seed_course = True

    def setUp(self):
        super().setUp()
        gateway.set_client(ProgrammingDemoClient())
        self.bank = JsonQuestionBank()
        self.item = self.bank.get("sum-inclusive")
        self.source = self.item.incorrect

    def run_tutor(self, executor=None, attempts=0, source=None, bank=None, ident=None):
        trace = TutorTrace(student_id=self.student)
        agent = ProgrammingTutor(bank or self.bank, executor or MockExecutor())
        feedback, plan = agent.run(ident or self.item.assignment.id,
                                   self.source if source is None else source, trace,
                                   unsuccessful_attempts=attempts)
        return feedback, plan, trace

    def test_supported_order_budget_and_student_state(self):
        tracker.record(student_id=self.student, kp_id=self.kp["A"], event_type="quiz", is_correct=True)
        row = repo.get_mastery(self.student, self.kp["A"])
        e = MockExecutor()
        feedback, plan, trace = self.run_tutor(e)
        self.assertEqual(feedback.status, "supported")
        self.assertEqual(plan.improvements, ["normal", "boundary"])
        self.assertEqual(len(e.calls), 7)
        self.assertEqual([code for code, _ in e.calls[:4]], [self.source] * 4)
        self.assertEqual([code for code, _ in e.calls[4:]], [self.item.reference] * 3)
        self.assertEqual(self.item.incorrect, self.source)
        self.assertEqual(trace.stage, Stage.DONE)
        events = repo.list_events(student_id=self.student, event_type="programming_tutor")
        self.assertEqual([item["payload"] for item in events], trace.entries)
        self.assertTrue(all(item["is_correct"] is None and item["kp_id"] is None for item in events))
        self.assertEqual(repo.count_events(student_id=self.student), len(events) + 1)
        self.assertEqual(repo.get_mastery(self.student, self.kp["A"]), row)
        self.assertEqual(self.db.scalar("SELECT COUNT(*) FROM llm_call_log"), 1)
        self.assertNotIn("private-fake-output", json.dumps(events))
        self.assertNotIn("return ", feedback.message)

    def test_three_levels_use_trusted_explanations_and_are_reproducible(self):
        threshold = CONFIG.teaching.escalation_attempts
        observed = [self.run_tutor(attempts=attempts)
                    for attempts in (0, threshold, 2 * threshold, 1000)]
        self.assertEqual([feedback.hint_level for feedback, _, _ in observed], [1, 2, 3, 3])
        self.assertEqual(len({feedback.message for feedback, _, _ in observed}), 3)
        again, _, trace = self.run_tutor()
        self.assertEqual(again, observed[0][0])
        stripped = lambda flow: [{k: v for k, v in entry.items() if k != "elapsed_ms"}
                                 for entry in flow.entries]
        self.assertEqual(stripped(trace), stripped(observed[0][2]))
        self.assertNotEqual(trace.run_id, observed[0][2].run_id)

    def test_refuted_and_mixed_comparisons(self):
        def unchanged(source, stdin):
            return ExecutionResult("ok", 0, "wrong\n", "", False, 1)

        def mixed(source, stdin):
            if source == self.item.reference and stdin == "5\n":
                return ExecutionResult("ok", 0, "15\n", "", False, 1)
            return unchanged(source, stdin)

        for function, status, reason in (
            (unchanged, "refuted", "same_outcomes_after_change"),
            (mixed, "uncertain", "mixed_verification"),
        ):
            with self.subTest(status=status):
                feedback, plan, _ = self.run_tutor(MockExecutor(function), attempts=100)
                self.assertEqual((feedback.status, plan.reason, feedback.hint_level),
                                 (status, reason, 1))
                self.assertEqual(feedback.message, NO_EVIDENCE)

    def test_mixed_retest_records_regression(self):
        def change(source, stdin):
            correct = {("5\n", self.item.reference): "15\n", ("0\n", self.source): "0\n"}
            return ExecutionResult("ok", 0, correct.get((stdin, source), "wrong\n"), "", False, 1)

        _, plan, _ = self.run_tutor(MockExecutor(change))
        self.assertEqual((plan.status, plan.reason), ("uncertain", "mixed_verification"))
        self.assertEqual(plan.improvements, ["normal"])
        self.assertEqual(plan.regressions, ["extra"])

    def test_input_mismatch_keeps_original_and_reports_uncertainty(self):
        executor = MockExecutor()
        feedback, plan, _ = self.run_tutor(executor, source="# 偏移\n" + self.source)
        self.assertEqual(feedback.status, "uncertain")
        self.assertEqual(plan.reason, "reviewed_line_does_not_match")
        self.assertEqual(len(executor.calls), 4)

    def test_model_output_and_failure_never_control_tools(self):
        for value in ("malformed", "0" * 513, '{"hypothesis_id":null}',
                      '{"hypothesis_id":"shell"}', '{"hypothesis_id":"range_upper_bound","line":2}',
                      None, RuntimeError("private-model-marker")):
            with self.subTest(value=type(value).__name__):
                gateway.set_client(ModelWithResponse(value))
                executor = MockExecutor()
                _, plan, trace = self.run_tutor(executor)
                self.assertEqual(plan.reason, "model_candidate_unavailable")
                self.assertEqual(len(executor.calls), 4)
                self.assertNotIn("private-model-marker", json.dumps(trace.entries))
        self.assertEqual(self.db.scalar("SELECT COUNT(*) FROM llm_call_log"), 6)

    def test_execution_failure_and_disabled_docker(self):
        for fail_at in (1, 2, 5, 6):
            with self.subTest(fail_at=fail_at):
                executor = MockExecutor(error_at=fail_at)
                feedback, plan, trace = self.run_tutor(executor)
                self.assertEqual(feedback.status, "uncertain")
                self.assertEqual(plan.reason, "execution_unavailable")
                self.assertNotIn("fake-credential-marker", json.dumps(trace.entries))
                self.assertEqual(len(executor.calls), fail_at)
        with patch.dict(os.environ, {"AIEDU05_DOCKER_ENABLED": "0"}):
            with self.assertRaises(SandboxUnavailable):
                DockerSandbox.from_environment()

    def test_timer_and_regression_yield_uncertainty(self):
        def fixture(source, stdin):
            if source == self.item.reference:
                status = "timeout" if stdin == "5\n" else "ok"
                return ExecutionResult(status, None, "15\n", "", False, 1)
            return ExecutionResult("ok", 0, "0\n", "", False, 1)

        _, plan, _ = self.run_tutor(MockExecutor(fixture))
        self.assertEqual(plan.reason, "incomplete_verification")
        _, plan, _ = self.run_tutor(MockExecutor(lambda *_: fixture(self.item.reference, "5\n")))
        self.assertEqual(plan.reason, "incomplete_baseline")

    def test_limits_unknown_assignment_and_no_recipe(self):
        executor = MockExecutor()
        self.assertEqual(self.run_tutor(executor, source=" ")[1].reason, "invalid_source")
        self.assertEqual(self.run_tutor(executor, ident="missing")[1].reason,
                         "assignment_outside_development_bank")
        self.assertEqual(self.run_tutor(executor, ident="../invalid")[1].reason, "assignment_invalid")
        self.assertFalse(executor.calls)
        self.assertEqual(self.run_tutor(source=self.item.reference)[0].status, "no_failure")
        with patch.object(self.bank, "get", return_value=replace(self.item, verification=None)):
            self.assertEqual(self.run_tutor()[1].reason, "no_reviewed_recipe")
        with patch("packages.agents.programming_tutor.MAX_CONTAINER_RUNS", 6):
            self.assertEqual(self.run_tutor(executor)[1].reason, "tool_budget_exceeded")
        self.assertFalse(executor.calls)

    def test_trace_denies_illegal_transitions_and_bad_attempts(self):
        trace = TutorTrace()
        with self.assertRaises(ValueError):
            trace.move(Stage.VERIFY)
        self.assertEqual(trace.entries, [])
        self.assertIs(trace.stage, Stage.START)
        with self.assertRaises(ValueError):
            self.run_tutor(attempts=True)

    def test_three_fixed_cases_live_docker(self):
        if os.getenv("AIEDU05_RUN_DOCKER_TESTS") != "1":
            self.skipTest("需要启用的专用 Docker")
        executor = DockerSandbox.from_environment()
        for ident in ("sum-inclusive", "independent-batches", "rectangle-area"):
            with self.subTest(assignment=ident):
                item = self.bank.get(ident)
                feedback, plan, trace = self.run_tutor(executor, ident=ident, source=item.incorrect)
                self.assertEqual(feedback.status, "supported")
                self.assertGreater(len(plan.improvements), 0)
                self.assertLess(plan.baseline.passed, plan.baseline.total)
                self.assertEqual(plan.verification.passed, plan.verification.total)
                if ident == "independent-batches":
                    findings = next(entry["findings"] for entry in trace.entries if "findings" in entry)
                    self.assertIn({"code": "E002", "line": 1}, findings)
