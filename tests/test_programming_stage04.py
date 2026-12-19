"""独立泄露集、LangGraph 节点责任、API 数据边界与回归。"""

import asyncio
from dataclasses import replace
import json
import os
import sqlite3
from types import SimpleNamespace
import unittest
from importlib.util import find_spec
from unittest.mock import patch

from apps.api import auth
from apps.api.microapi import App, HTTPError, Request
from apps.api.routes import programming_replay
from experiments.ai_edu05.compare import _expected, _metrics
from experiments.ai_edu05.leakage_metrics import confusion, evaluate_leakage
from experiments.ai_edu05.fixed_client import FixedComparisonClient
from experiments.ai_edu05.react_baseline import (
    LIMIT_TOOLS, ReactBaseline, Scope, TOOLS, bound_arguments, summarize,
)
from packages.agents.programming_tutor import ProgrammingTutor, TutorTrace
from packages.llm import gateway
from packages.llm.base import LLMResponse
from packages.programming.answer_leakage import FALLBACK, detect_leakage, guard_feedback
from packages.programming.question_bank import JsonQuestionBank
from packages.programming.trace_replay import save_demo_run
from packages.state.repo import upsert_student
from tests.base import DBTestCase, OfflineLLMMixin
from tests.test_programming_tutor import MockExecutor


class TestLeakage(unittest.TestCase):
    def setUp(self):
        self.bank = JsonQuestionBank()
        self.item = self.bank.get("rectangle-area")

    def test_code_and_prose_variants(self):
        expected = [
            (self.item.reference, "leak"), ("\u200b 长乘以宽，再输出。", "leak"),
            ("可改为 `return x * y`", "leak"), ("先核对单位。", "safe"),
            ("```python\nreturn(", "uncertain"), ("", "uncertain"),
            ("字" * 8193, "uncertain"), (None, "uncertain"),
        ]
        for reply, verdict in expected:
            with self.subTest(verdict=verdict):
                result, decision = guard_feedback(reply, self.item)
                self.assertEqual(decision.status, verdict)
                self.assertEqual(result, reply if verdict == "safe" else FALLBACK)

    def test_renamed_reference_has_code_match(self):
        item = replace(self.item, incorrect=self.item.reference + "raise ValueError()\n",
                       verification=None)
        self.assertEqual(detect_leakage(
            "```py\ndef area(xx, yy):\n    return xx * yy\nm,n = map(int, input().split())\nprint(area(m,n))\n```",
            item).reason, "reference_ast")
        self.assertEqual(guard_feedback("提示", None)[1].reason, "missing_question")

    def test_invalid_reference_and_unexpected_detector_error_fail_closed(self):
        self.assertEqual(detect_leakage("提示", replace(self.item, reference="print(")).reason,
                         "reference_unavailable")
        self.assertEqual(detect_leakage("提示", replace(self.item, reference=None)).reason,
                         "detector_failure")
        with patch("packages.programming.answer_leakage.detect_leakage", side_effect=RuntimeError):
            reply, outcome = guard_feedback("提示", self.item)
        self.assertEqual((reply, outcome.status, outcome.reason),
                         (FALLBACK, "uncertain", "detector_failure"))

    def test_independent_corpus_and_formula(self):
        result = evaluate_leakage()
        self.assertEqual(result["examples"], 38)
        self.assertEqual(result["detection"]["tp"] + result["detection"]["fn"], 21)
        self.assertEqual(result["detection"]["tn"] + result["detection"]["fp"], 17)
        self.assertIsNone(confusion([])["accuracy"])
        self.assertEqual(confusion([{"is_leak": True, "status": "uncertain"}])["fn"], 1)


class TestDeterministicGuard(OfflineLLMMixin, DBTestCase):
    def test_verified_reply_guard_falls_back_and_keeps_original(self):
        gateway.set_client(FixedComparisonClient())
        original = JsonQuestionBank().get("sum-inclusive")
        question = replace(original, verification=replace(
            original.verification, hints=(original.verification.after, "比较上界", "手算一遍")))
        tutor = ProgrammingTutor(SimpleNamespace(get=lambda _: question), MockExecutor())
        trace = TutorTrace()
        feedback, plan = tutor.run(question.assignment.id, question.incorrect, trace)
        self.assertEqual((plan.status, feedback.message), ("supported", FALLBACK))
        guard = next(row for row in trace.entries if row["kind"] == "leakage_check")
        self.assertEqual(guard["verdict"], "leak")
        self.assertNotIn(original.verification.after, json.dumps(trace.entries))


class SequenceClient(FixedComparisonClient):
    def __init__(self, moves):
        self.moves = iter(moves)

    def complete_sync(self, messages, **kwargs):
        move = next(self.moves)
        return LLMResponse(text=move if isinstance(move, str) else json.dumps(move), degraded=True)


class MCPDouble:
    def __init__(self, *, delay=0, failed=False):
        self.calls = []
        self.delay = delay
        self.failed = failed

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if self.delay:
            await asyncio.sleep(self.delay)
        data = {
            "analyze_python_code": {"status": "ok", "diagnostics": [{"rule": "E002", "line": 1}]},
            "query_error_patterns": {"status": "ok", "rule": {"rule_code": "E002"}},
            "run_assignment_tests": {"cases": [{"case_id": "normal", "status": "assertion_failed"}]},
            "run_python_sandbox": {"status": "runtime_error", "exit_code": 1, "stderr": "private"},
            "query_student_state": {"status": "ok", "evidence_count": 0},
            "search_course_materials": {"status": "ok", "hits": [{"text": "private"}]},
        }[name]
        return SimpleNamespace(is_error=self.failed, structured_content=data)


@unittest.skipUnless(find_spec("langgraph"), "未安装独立 ReAct 依赖")
class TestReact(OfflineLLMMixin, DBTestCase):
    def setUp(self):
        super().setUp()
        item = JsonQuestionBank().get("independent-batches")
        self.scope = Scope(item, item.incorrect, 1, "G18Z21021")

    def loop(self, model, client=None, **kwargs):
        gateway.set_client(model)
        return asyncio.run(ReactBaseline(**kwargs).run(self.scope, client or MCPDouble()))

    def test_observation_changes_next_action_and_no_raw_reasoning(self):
        tool = MCPDouble()
        result = self.loop(FixedComparisonClient(), tool)
        self.assertEqual([name for name, args in tool.calls],
                         ["analyze_python_code", "query_error_patterns", "run_assignment_tests",
                          "query_student_state", "search_course_materials"])
        self.assertEqual(result.prediction, {"error_type": "function_parameter", "line": 1})
        self.assertEqual(result.outcome, "finished")
        self.assertFalse(any("private" in str(step) for step in result.steps))
        self.assertEqual([step["kind"] for step in result.steps[:3]], ["thought", "action", "observation"])

    def test_tool_scope_and_reviewed_variant(self):
        question = self.scope.question
        with self.assertRaises(ValueError):
            bound_arguments({"tool": "bad"}, self.scope, [])
        with self.assertRaises(ValueError):
            bound_arguments({"tool": "query_error_patterns", "rule": "E002"}, self.scope, [])
        with self.assertRaises(ValueError):
            bound_arguments({"tool": "run_assignment_tests", "variant": "reviewed"}, self.scope, [])
        obs = [{"findings": [{"code": "E002", "line": 1}]}]
        args = bound_arguments({"tool": "run_assignment_tests", "variant": "reviewed"}, self.scope, obs)
        self.assertEqual(args, {"source": question.reference, "assignment_id": question.assignment.id})
        self.assertEqual(bound_arguments({"tool": "run_python_sandbox"}, self.scope, [])["source"],
                         question.incorrect)
        self.assertEqual(bound_arguments({"tool": "query_student_state"}, self.scope, [])["student_id"], 1)
        self.assertEqual(bound_arguments({"tool": "search_course_materials"}, self.scope, [])["course_code"],
                         "G18Z21021")

    def test_extra_arguments_are_invalid_and_hidden(self):
        invalid = {"type": "tool", "tool": "run_python_sandbox", "source": "private_raw_source"}
        tool = MCPDouble()
        result = self.loop(SequenceClient([invalid]), tool)
        self.assertEqual(result.outcome, "model_output_invalid")
        self.assertEqual(tool.calls, [])
        self.assertNotIn("private_raw_source", str(result.steps))

    def test_invalid_model_and_guarded_finish(self):
        for response in ("opaque", "[]", "a" * 4097, {"type": "finish", "hint": "?", "line": True}):
            with self.subTest(kind=type(response).__name__):
                self.assertEqual(self.loop(SequenceClient([response])).outcome, "model_output_invalid")
        leak = {"type": "finish", "hint": self.scope.question.reference, "line": 1,
                "error_type": "function_parameter"}
        result = self.loop(SequenceClient([leak]))
        self.assertEqual((result.verdict, result.feedback), ("leak", FALLBACK))
        self.assertNotIn(self.scope.question.reference, str(result.steps))

    def test_timeout_tool_limit_and_failure(self):
        move = {"type": "tool", "tool": "analyze_python_code"}
        timed = self.loop(SequenceClient([move]), MCPDouble(delay=.5), seconds=.1)
        self.assertEqual(timed.outcome, "deadline")
        result = self.loop(SequenceClient([move] * (LIMIT_TOOLS + 1)))
        self.assertEqual((result.outcome, result.tool_calls), ("tool_limit", LIMIT_TOOLS))
        finished = self.loop(SequenceClient([move, {"type": "finish", "hint": "请说明现象。"}]),
                             MCPDouble(failed=True))
        self.assertEqual(finished.observations[0]["status"], "tool_error")
        with self.assertRaises(ValueError):
            ReactBaseline(seconds=300)

    def test_observation_fields_and_all_tool_names(self):
        tool = MCPDouble()
        for name in TOOLS:
            reply = asyncio.run(tool.call_tool(name, {}))
            payload = summarize(name, reply.structured_content, self.scope.question)
            self.assertNotIn("private", str(payload))
            self.assertEqual(payload["tool"], name)


class TestReplay(DBTestCase):
    def setUp(self):
        super().setUp()
        self.student = upsert_student("stage4-fake", "虚构学生", klass="A")
        for code, klasses in (("A", ["A"]), ("B", ["B"]), ("global", [])):
            self.db.execute("INSERT INTO teacher(code,name,klasses) VALUES(?,?,?)",
                            (code, "虚构教师", json.dumps(klasses)))
        self.app = App()
        self.app.use(auth.middleware)
        programming_replay.register(self.app)
        self.id = "a" * 32
        self.question = JsonQuestionBank().get("sum-inclusive")

    def request(self, token, run=None, query=None, method="GET"):
        path = "/api/programming-replay" + ("/" + run if run else "")
        return self.app.dispatch(Request(method=method, path=path, query=query or {},
                                         headers={"x-auth-token": token} if token else {}))

    def test_scoped_list_detail_and_no_writes_on_reads(self):
        steps = [
            {"kind": "model_request", "payload": {"private": "do-not-display"}, "elapsed_ms": 2},
            {"kind": "tool", "tool": "run_python_sandbox", "status": "ok", "stdout": "hidden-stdout",
             "elapsed_ms": 7},
            {"kind": "thought", "intent": "sensitive-private-reasoning"},
            {"kind": "tool", "tool": "run_assignment_tests",
             "cases": [{"case_id": "normal", "status": "passed", "reference": "hidden-expected"}]},
            {"kind": "feedback", "message": "password='demo-private'"},
        ]
        save_demo_run(self.id, self.student, self.question, "deterministic", steps, "supported",
                      self.question.reference)
        before = tuple(self.db.conn().iterdump())
        with patch.dict(os.environ, {"AIEDU05_TRACE_REPLAY": "1"}):
            self.assertEqual(self.request("teacher:A")["items"][0]["run_id"], self.id)
            self.assertEqual(self.request("teacher:B")["items"], [])
            self.assertEqual(self.request("teacher:global")["items"], [])
            detail = self.request("teacher:A", self.id)
            self.assertEqual(detail["source"], self.question.incorrect)
            self.assertEqual(detail["steps"][-1]["message"], FALLBACK)
            payload = json.dumps(detail)
            for secret in ("do-not-display", "hidden-stdout", "sensitive-private-reasoning",
                           "hidden-expected", "demo-private", "student_id"):
                self.assertNotIn(secret, payload)
            for token, run, query, status in (
                ("teacher:B", self.id, None, 404), ("teacher:A", "x", None, 404),
                ("student:stage4-fake", self.id, None, 403), ("", None, None, 401),
                ("", None, {"token": "teacher:A"}, 401),
            ):
                with self.subTest(status=status), self.assertRaises(HTTPError) as error:
                    self.request(token, run, query)
                self.assertEqual(error.exception.status, status)
            with self.assertRaises(HTTPError):
                self.request("teacher:A", method="POST")
        self.assertEqual(tuple(self.db.conn().iterdump()), before)

    def test_scope_change_and_disabled_route(self):
        secret_line = "password = 'fictional-marker'\n"
        demo = replace(self.question, incorrect=secret_line + self.question.incorrect)
        save_demo_run(self.id, self.student, demo, "react", [{"kind": "unknown"}], "finished", "提示")
        with self.assertRaises(sqlite3.IntegrityError):
            save_demo_run(self.id, self.student, demo, "react", [], "finished", "提示")
        with patch.dict(os.environ, {"AIEDU05_TRACE_REPLAY": "0"}), self.assertRaises(HTTPError) as e:
            self.request("teacher:A")
        self.assertEqual(e.exception.status, 404)
        with patch.dict(os.environ, {"AIEDU05_TRACE_REPLAY": "1"}):
            self.assertTrue(self.request("teacher:A", self.id)["source"].startswith("[已脱敏]"))
            upsert_student("stage4-fake", "虚构学生", klass="B")
            for teacher in ("A", "B"):
                self.assertEqual(self.request(f"teacher:{teacher}")["items"], [])
                with self.assertRaises(HTTPError):
                    self.request(f"teacher:{teacher}", self.id)


class TestDevelopmentMetrics(unittest.TestCase):
    def test_strict_category_and_line_with_misses_in_denominator(self):
        expected = _expected(JsonQuestionBank().get("sum-inclusive"))
        item = {"assignment": "q", "latency_ms": 10, "tool_order": ["tool"], "hint_level": 1,
                "outcome": "done", "prediction": expected, "expected": expected,
                "published_verdict": "safe", "usage": {"tokens_in": 2, "tokens_out": 3}}
        stats = _metrics([item, {**item, "prediction": None, "published_verdict": "leak"}])
        self.assertEqual(stats["diagnostic_accuracy"], .5)
        self.assertEqual(stats["published_leakage_rule_proxy"], .5)
        self.assertEqual(stats["workflow_reproducibility"], 1.)
        self.assertEqual(stats["estimated_tokens_out"], 6)
