"""结构化调用、保守预算、共同验证和学生端权限。"""

import asyncio
from dataclasses import replace
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
import io
import json
import os
from pathlib import Path
import tempfile
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError as ProviderHTTPError

from apps.api import auth
from apps.api.microapi import App, HTTPError, Request
from apps.api.routes import programming_student
from experiments.ai_edu05.diagnosis_audit import audit
from experiments.ai_edu05.evaluate import PILOT, attach_review, evaluate, summarize, write_result
from experiments.ai_edu05.experiment_agents import HINT_SCHEMA, Session, run_agent
from experiments.ai_edu05.guardrail_v5 import evaluate as guardrail, load_cases
from experiments.ai_edu05.mock_v5 import MockModel, propose
from experiments.ai_edu05.react_baseline import Scope
from packages.llm.base import LLMResponse
from packages.llm.programming_structured import (
    ModelBudget, ModelSettings, ReplayClient, StructuredOpenAI, StructuredRun, money,
)
from packages.programming.answer_leakage import FALLBACK, guard_feedback
from packages.programming.hypothesis import isolated_variant
from packages.programming.question_bank import JsonQuestionBank
from packages.state.repo import upsert_student
from tests.base import DBTestCase
from tests.test_programming_tutor import MockExecutor


KEY = "placeholder-local-credential"


def settings(**overrides):
    return replace(ModelSettings("https://local-model.example/v1", KEY, "fixture-model", "build-1",
                                 "CNY", Decimal(1), Decimal(2), Decimal(20), 70), **overrides)


class Opener:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def open(self, request, *, timeout):
        self.requests.append((request, timeout))
        raw = next(self.responses)
        if isinstance(raw, Exception):
            raise raw
        return io.BytesIO(json.dumps(raw).encode())


def compatible(content, *, version="fixture-1", usage=True, model="fixture-model", finished="stop"):
    result = {"model": model, "system_fingerprint": version,
              "choices": [{"message": {"content": content}, "finish_reason": finished}]}
    if usage:
        result["usage"] = {"prompt_tokens": 20, "completion_tokens": 12}
    return result


@unittest.skipUnless(find_spec("jsonschema"), "未安装结构化实验依赖")
class TestStructuredModel(DBTestCase):
    def test_retries_schema_and_records_cost_without_body(self):
        config = settings()
        opener = Opener(compatible('{"unexpected":true}'), compatible('{"hint":"先看输入？"}'))
        budget = ModelBudget(config)
        run = StructuredRun(StructuredOpenAI(config, opener=opener), budget)
        self.assertEqual(run.json("test", {"task": "虚构题"}, HINT_SCHEMA), {"hint": "先看输入？"})
        self.assertEqual([row["status"] for row in run.rows], ["schema_invalid", "ok"])
        self.assertEqual((budget.attempts, budget.committed), (2, Decimal("0.000088")))
        self.assertNotIn(KEY, str(run.rows))
        self.assertNotIn(KEY, "\n".join(self.db.conn().iterdump()))
        self.assertEqual(self.db.scalar("SELECT COUNT(*) FROM llm_call_log"), 2)
        request, timeout = opener.requests[0]
        data = json.loads(request.data)
        self.assertEqual((data["model"], data["temperature"], timeout), ("fixture-model", 0, 4))
        self.assertEqual(data["response_format"], {"type": "json_object"})
        self.assertEqual(request.get_header("Authorization"), "Bearer " + KEY)

    def test_http_failure_retries_without_sending_provider_text_to_logs(self):
        config = settings()
        failed = ProviderHTTPError("https://local-model.example", 429, KEY, {}, io.BytesIO(KEY.encode()))
        opener = Opener(failed, compatible('{"hint":"为什么？"}'))
        budget = ModelBudget(config)
        run = StructuredRun(StructuredOpenAI(config, opener=opener), budget)
        self.assertIsNotNone(run.json("test", {}, HINT_SCHEMA))
        self.assertIsNone(run.rows[0]["estimated_cost"])
        self.assertEqual(run.rows[0]["status"], "retryable_http")
        self.assertNotIn(KEY, str(run.rows))
        self.assertGreater(budget.committed, Decimal("0.016"))
        denied = ProviderHTTPError("https://local-model.example", 401, KEY, {}, io.BytesIO())
        blocked = StructuredRun(StructuredOpenAI(config, opener=Opener(denied)), ModelBudget(config))
        self.assertIsNone(blocked.json("test", {}, HINT_SCHEMA))
        self.assertEqual(len(blocked.rows), 1)

    def test_failed_connection_and_mismatched_version(self):
        config = settings()
        opener = Opener(TimeoutError(KEY), compatible('{"hint":"为什么？"}'),
                        compatible('{"hint":"为什么？"}', version="new"))
        budget = ModelBudget(config)
        first = StructuredRun(StructuredOpenAI(config, opener=opener), budget)
        self.assertIsNotNone(first.json("test", {}, HINT_SCHEMA))
        self.assertEqual(first.rows[0]["status"], "transport_failure")
        self.assertIsNone(first.json("test", {}, HINT_SCHEMA))
        self.assertEqual(first.rows[-1]["status"], "model_mismatch")
        second = StructuredOpenAI(config, opener=Opener(compatible("---", finished="length")))
        self.assertEqual(second.complete_sync([]).error, "invalid_output")

    def test_gates_budget_timeout_and_credential_configuration(self):
        config = settings(budget=Decimal(".0001"))
        run = StructuredRun(StructuredOpenAI(config, opener=Opener()), ModelBudget(config))
        self.assertIsNone(run.json("test", {}, HINT_SCHEMA))
        self.assertEqual(run.failure, "spend_limit")
        self.assertIsNone(run.json("test", {"data": "子" * 20_000}, HINT_SCHEMA))
        self.assertEqual(run.failure, "input_limit")
        zero = StructuredRun(MockModel(), ModelBudget(), seconds=0)
        self.assertIsNone(zero.json("test", {}, HINT_SCHEMA))
        self.assertEqual(zero.failure, "run_limit")
        self.assertNotIn(KEY, repr(settings()))
        for item in ("NaN", "-1", None):
            with self.subTest(item=item), self.assertRaises(ValueError):
                money(item)
        env = {"AIEDU05_BASE_URL": "https://local-model.example/v1", "AIEDU05_API_KEY": KEY,
               "AIEDU05_MODEL": "fixture-model", "AIEDU05_MODEL_VERSION": "policy-v1",
               "AIEDU05_CURRENCY": "CNY", "AIEDU05_INPUT_PRICE_PER_M": "1",
               "AIEDU05_OUTPUT_PRICE_PER_M": "2"}
        with patch.dict(os.environ, env):
            self.assertEqual(ModelSettings.from_env("10", 70).model, "fixture-model")
            with self.assertRaises(ValueError):
                ModelSettings.from_env(None, 70)
            with self.assertRaises(ValueError):
                ModelSettings.from_env("10", 0)
            with patch.dict(os.environ, {"AIEDU05_BASE_URL": "https://x:y@example.com"}), self.assertRaises(ValueError):
                ModelSettings.from_env("10", 70)
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError, "预算"):
            asyncio.run(evaluate(Path(tmp) / "local.sqlite", ("deterministic", "react"), PILOT, 1, "real",
                                 settings=config))

    def test_record_and_replay_validate_prompt_hash(self):
        model = MockModel()
        run = StructuredRun(model, ModelBudget())
        request = {"stage": "hint", "observations": []}
        expected = run.json("test", request, HINT_SCHEMA)
        replay = StructuredRun(ReplayClient(run.replay), ModelBudget())
        self.assertEqual(replay.json("test", request, HINT_SCHEMA), expected)
        self.assertIsNone(replay.json("test", request, HINT_SCHEMA))
        self.assertEqual(replay.failure, "replay_mismatch")

    @unittest.skipUnless(os.getenv("AIEDU05_RUN_LOOPBACK") == "1", "需授权本机 HTTP")
    def test_real_loopback_http_wire_no_external_requests(self):
        seen = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.path, self.headers["Authorization"] == "Bearer " + KEY, body["model"]))
                response = json.dumps(compatible('{"hint":"可以先看边界吗？"}')).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            executor = Thread(target=server.serve_forever, daemon=True)
            executor.start()
            prefix = f"http://127.0.0.1:{server.server_port}/v1"
            config = settings(endpoint=prefix)
            try:
                run = StructuredRun(StructuredOpenAI(config), ModelBudget(config))
                self.assertEqual(run.json("test", {"task": "虚构题"}, HINT_SCHEMA), {"hint":"可以先看边界吗？"})
                self.assertEqual(seen, [("/v1/chat/completions", True, "fixture-model")])
            finally:
                server.shutdown()
                executor.join()


class TestDevelopmentData(unittest.TestCase):
    def test_draft_corpus_and_legacy_audit(self):
        rows = load_cases()
        self.assertEqual(len(rows), 120)
        self.assertEqual(sum(row["kind"] != "safe_control" for row in rows), 100)
        result = guardrail()
        self.assertIsNone(result["splits"]["holdout_pending_review"]["formal_leakage_rate"])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "invalid.json"
            path.write_text(json.dumps([rows[0], {**rows[1], "split": "other"}]))
            with self.assertRaises(ValueError):
                load_cases(path)
        actual = audit()["groups"]
        self.assertEqual(actual["deterministic"]["run_causes"]["verification_coverage_no_recipe"], 32)
        self.assertEqual(actual["react"]["run_causes"]["fixed_model_abstained_on_unmapped_pattern"], 36)

    def test_ast_probes_no_reference_and_ambiguity(self):
        snippet = "s = 0\nfor x in range(1,n):\n    s += x"
        result = isolated_variant(snippet, {"line": 2, "probe": "range_stop"})
        self.assertIn("range(1, n + 1)", result)
        self.assertNotIn("n + 1", snippet)
        self.assertIsNone(isolated_variant("res = a + b + c", {"line": 1, "probe": "add_to_mul"}))
        self.assertIsNone(isolated_variant("res = (", {"line":1, "probe":"floor_division"}))
        self.assertIsNone(isolated_variant(snippet, {"line":1, "probe":"dict_default"}))
        self.assertIn("counts.get(k, 0)", isolated_variant("print(counts[k])", {"line":1,"probe":"dict_default"}))

    def test_multiline_defaults_and_dict_read_not_store(self):
        question = JsonQuestionBank().get("frequency-lookup")
        candidate = propose({"task": question.statement, "submission": question.incorrect}, {})
        self.assertEqual(candidate, {"line": 5, "probe": "dict_default"})
        multiline = "def add(\n    value, out=[]\n):\n    out.append(value)\n    return out"
        result = isolated_variant(multiline, {"line": 2, "probe": "mutable_default"})
        self.assertIn("out=None", result)
        self.assertIn("if out is None", result)

    def test_equivalence_cumulative_and_strict_gate(self):
        q = JsonQuestionBank().get("sum-inclusive")
        hint, decision = guard_feedback("再把经过的计数器值加在一起。", q,
                                        history=("停止值比输入多一格。",))
        self.assertEqual((hint, decision.reason), (FALLBACK, "cumulative_solution_explanation"))
        self.assertEqual(guard_feedback("把内容提到前面。", q, require_question=True)[1].status, "uncertain")
        self.assertEqual(guard_feedback("是否可以手算一个特例？", q, require_question=True)[1].status, "safe")

    def test_review_metrics_and_export(self):
        row = {"run_id":"r1","sample":"q1","assignment":"q1","group":"deterministic","repeat":1,
               "outcome":"supported","failure":None,"hint_level":1,"guard":"safe","guard_reason":"no_match",
               "prediction":{"line":1,"error_type":"syntax"},"expected":{"line":1,"error_type":"syntax"},
               "latency_ms":10,"tool_order":["analyze_python_code"],"usage":[], "published_detector":"safe"}
        data = {"configuration":{"groups":["deterministic"]}, "runs":[row]}
        self.assertIsNone(attach_review(data, [])["deterministic"]["verification_consistency_human"])
        self.assertEqual(attach_review(data, [{"run_id":"r1","reviewer_ref":"teacher-id","full_answer_leak":False,
                      "diagnosis_agrees":True}])["deterministic"]["verification_consistency_human"], 1)
        with self.assertRaises(ValueError):
            attach_review(data, [{"run_id": "fake"}])
        self.assertIsNone(summarize([row])["reproducibility"])
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "report"
            write_result(folder, data)
            self.assertTrue((folder / "runs.csv").read_text().startswith("run_id,sample"))
            with self.assertRaises(FileExistsError):
                write_result(folder, data)


class TestScopeAndStudent(DBTestCase):
    def test_student_submit_and_read_only_boundary(self):
        subject = upsert_student("AIEDU05-DEMO-STUDENT", "虚构演示学生", klass="AIEDU05-DEMO")
        upsert_student("OTHER-STUDENT", "旁人", klass="OTHER")
        app = App()
        app.use(auth.middleware)
        programming_student.register(app)
        def call(token, method, body=None):
            return app.dispatch(Request(method=method, path="/api/programming-student",
                               headers={"x-auth-token": token}, body=json.dumps(body).encode()))
        identity = "student:AIEDU05-DEMO-STUDENT"
        with patch.dict(os.environ, {"AIEDU05_STUDENT_TUTOR": "0"}), self.assertRaises(HTTPError):
            call(identity, "GET")
        with patch.dict(os.environ, {"AIEDU05_STUDENT_TUTOR": "1"}):
            listing = call(identity, "GET")
            self.assertEqual(len(listing["items"]), 3)
            self.assertNotIn("reference", json.dumps(listing))
            with self.assertRaises(HTTPError) as denied:
                call("student:OTHER-STUDENT", "GET")
            self.assertEqual(denied.exception.status, 403)
            sample = listing["items"][0]
            with self.assertRaises(HTTPError) as invalid:
                call(identity, "POST", {"assignment_id": sample["id"], "source":"arbitrary"})
            self.assertEqual(invalid.exception.status, 400)
            with patch("apps.api.routes.programming_student.DockerSandbox.from_environment", return_value=MockExecutor()):
                record = call(identity, "POST", {"assignment_id": sample["id"], "source":sample["source"]})
        self.assertEqual(record["status"], "supported")
        self.assertEqual(record["baseline_count"], 1)
        self.assertEqual(self.db.scalar("SELECT COUNT(*) FROM mastery_state WHERE student_id=?", (subject,)), 0)
        self.assertEqual(self.db.scalar("SELECT COUNT(*) FROM learning_event WHERE student_id=?", (subject,)), 0)

    def test_common_prompt_excludes_private_fixture_fields_and_requires_tool_evidence(self):
        question = JsonQuestionBank().get("sum-inclusive")
        scope = Scope(question, question.incorrect, 1, "course")
        session = Session(scope, None, MockModel(), ModelBudget())
        request = json.dumps(session._request("plan"), ensure_ascii=False)
        for field in (question.reference, question.root_cause, "expected", "case_count", "synthetic_development"):
            self.assertNotIn(field, request)
        session.observations.append({"tool": "run_assignment_tests", "phase": "original",
                                     "cases": [], "status": "tool_error"})
        asyncio.run(session.verify({"line": 3, "probe":"range_stop"}))
        self.assertIsNone(session.verified)
        self.assertEqual(session.steps[-1]["reason"], "no_failing_baseline")

    @unittest.skipUnless(find_spec("langgraph") and find_spec("jsonschema"), "未安装结构化实验依赖")
    def test_mock_react_and_deterministic_need_identical_verification(self):
        class MCP:
            async def call_tool(self, name, args):
                if name == "analyze_python_code":
                    data = {"diagnostics": [], "status": "ok"}
                elif name == "run_assignment_tests":
                    passed = "n + 1" in args["source"]
                    data = {"cases":[{"case_id":case.id, "status":"passed" if passed else "assertion_failed"}
                                     for case in item.assignment.cases]}
                elif name == "run_python_sandbox":
                    data = {"status":"ok","exit_code":0}
                elif name == "query_student_state":
                    data = {"status":"ok","evidence_count":0}
                else:
                    data = {"status":"not_found","hits":[]}
                return SimpleNamespace(is_error=False, structured_content=data)
        item = JsonQuestionBank().get("sum-inclusive")
        for group in ("deterministic", "react"):
            result = asyncio.run(run_agent(group, item, MCP(), MockModel(), ModelBudget(), 1, "C"))
            self.assertEqual(result["prediction"], {"line":3,"error_type":"boundary"})
            self.assertIn("run_assignment_tests:probe", result["tool_order"])
            self.assertEqual(result["guard"], "safe")
