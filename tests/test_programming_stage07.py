"""工作台契约，区分真实 stdio、模型 HTTP 替身和执行结果替身。"""

from contextlib import contextmanager, redirect_stdout
from decimal import Decimal
from importlib.util import find_spec
from io import StringIO
import json
import os
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from apps.api.programming_mcp import WorkbenchMCP
from experiments.ai_edu05.review_queue import main as prepare_review, prepare
from packages.llm.programming_structured import ModelSettings, StructuredOpenAI
from packages.llm.programming_web import DurableWebBudget, configured_web_model
from packages.programming.assignments import run_tests
from packages.programming.course_workflow import DEMO_CLASS
from packages.programming.docker_sandbox import SandboxUnavailable
from packages.programming.question_bank import JsonQuestionBank
from packages.programming.static_analysis import analyze_source
from packages.state.repo import upsert_student
from tests.base import DBTestCase
from tests.test_programming_tutor import MockExecutor


class ExecutionFixture(MockExecutor):
    def analyze(self, source):
        return analyze_source(source)

    def grade(self, assignment, source):
        return run_tests(self, assignment, source)


@contextmanager
def fixture_mcp():
    yield ExecutionFixture()


def model_settings(budget="1", calls=5):
    return ModelSettings("https://api.deepseek.com", "fixture-key", "deepseek-flash",
                         "fixture-v1", "CNY", Decimal(2), Decimal(8), Decimal(budget), calls)


class WireFixture:
    def __init__(self, choices):
        self.choices = iter(choices)
        self.requests = []

    def open(self, request, timeout):
        self.requests.append(json.loads(request.data))
        from io import BytesIO
        choice = next(self.choices)
        return BytesIO(json.dumps({
            "model": "deepseek-flash", "system_fingerprint": "fixture-v1",
            "choices": [{"message": {"content": json.dumps(choice)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 600, "completion_tokens": 40},
        }).encode())


@skipUnless(find_spec("fastapi") and find_spec("httpx"), "需要 FastAPI 测试依赖")
class TestWorkbench(DBTestCase):
    def setUp(self):
        super().setUp()
        students = [("alice", DEMO_CLASS), ("bob", DEMO_CLASS), ("outsider", "OTHER")]
        for sid, klass in students:
            upsert_student(sid, f"虚构 {sid}", klass=klass)
        for code, klass in (("teacher", DEMO_CLASS), ("other", "OTHER")):
            self.db.execute("INSERT INTO teacher(code,name,klasses) VALUES(?,?,?)",
                            (code, f"虚构 {code}", json.dumps([klass])))
        code = {sid: "student:" + sid for sid, _ in students}
        code.update(teacher="teacher:teacher", other="teacher:other")
        self.tokens = {name: f"test-only-workbench-token-for-{name}" for name in code}
        self.demo = patch.dict("os.environ", {"AIEDU05_FASTAPI_DEMO": "1", "AIEDU05_WEB_MODEL": "offline",
            "AIEDU05_FASTAPI_DEMO_TOKENS": json.dumps({self.tokens[role]: key for role, key in code.items()})})
        self.demo.start()
        self.addCleanup(self.demo.stop)

    def client(self, **kwargs):
        from apps.api.fast_programming import create_app
        from fastapi.testclient import TestClient
        return TestClient(create_app(**kwargs))

    def headers(self, actor="alice"):
        return {"X-Auth-Token": self.tokens[actor]}

    def task(self, client):
        tasks = client.get("/api/programming-workbench", headers=self.headers()).json()["items"]
        self.assertGreaterEqual(len(tasks), 20)
        return next(item for item in tasks if item["id"] == "sum-inclusive")

    def post_turn(self, client, task, actor="alice", **kwargs):
        return client.post("/api/programming-workbench", headers=self.headers(actor),
                           json={"assignment_id": task["id"], "source": task["source"], **kwargs})

    def test_offline_dialogue_roles_and_verified_results(self):
        with self.client(mcp_factory=fixture_mcp) as client:
            task = self.task(client)
            self.assertNotIn("reference", task)
            seen = []
            session = None
            for _ in range(7):
                result = self.post_turn(client, task, session_id=session, message="怎么判断循环的边界？")
                self.assertEqual(result.status_code, 200, result.text)
                item = result.json()
                session = item["session_id"]
                seen.append(item)
            self.assertEqual([x["turn"] for x in seen], list(range(1, 8)))
            self.assertEqual([x["hint_level"] for x in seen], [1, 1, 1, 2, 2, 2, 3])
            result = seen[-1]
            self.assertEqual(result["diagnosis"]["line"], 3)
            self.assertEqual((result["baseline_count"], result["case_count"]), (1, 3))
            self.assertIn("verify", result["stages"])
            self.assertEqual((result["execution"], result["model_source"]), ("paired_tests", "mock"))
            self.assertEqual(self.post_turn(client, task, "bob", session_id=session).status_code, 404)
            self.assertEqual(self.post_turn(client, task, "teacher").status_code, 403)
            self.assertEqual(self.post_turn(client, task, "outsider").status_code, 403)
            path = "/api/programming-replay/" + result["interaction_id"]
            teacher = client.get(path, headers=self.headers("teacher"))
            self.assertEqual(teacher.status_code, 200)
            replay = teacher.json()
            self.assertTrue(any(row.get("kind") == "run_context" and row.get("model_source") == "mock"
                                for row in replay["steps"]))
            self.assertEqual(len(replay["turns"]), 7)
            self.assertTrue(any(row.get("phase") == "isolated_copy" and row.get("passed") == 3 for row in replay["steps"]))
            self.assertNotIn("private-fake-output", teacher.text)
            self.assertEqual(client.get(path, headers=self.headers("other")).status_code, 404)
            self.assertEqual(client.get(path, headers=self.headers()).status_code, 403)
        self.assertEqual(self.db.scalar("SELECT COUNT(*) FROM mastery_state"), 0)
        self.assertEqual(self.db.scalar("SELECT COUNT(*) FROM learning_event"), 0)

    def test_deepseek_gateway_probes_and_safe_editing(self):
        settings = model_settings()
        wire = WireFixture([{"candidate": {"probe": "range_stop", "line": 3}},
                            {"hint": "你能在纸上列出循环会检查的各个位置吗？"}])
        model = StructuredOpenAI(settings, opener=wire)
        budget = DurableWebBudget(settings, Path(self._tmp.name) / "budget.sqlite")
        with self.client(mcp_factory=fixture_mcp, model_factory=lambda: (model, budget)) as client:
            task = self.task(client)
            reply = self.post_turn(client, task, message="请看边界 private-message-marker").json()
            self.assertEqual(reply["mode"], "deepseek")
            self.assertEqual(reply["diagnosis"], {"kind": "range_stop", "line": 3})
            self.assertEqual(len(wire.requests), 2)
            self.assertEqual(wire.requests[0]["thinking"], {"type": "disabled"})
            self.assertNotIn("private-message-marker", json.dumps(wire.requests))
            self.assertNotIn("root_cause", json.dumps(wire.requests))
            self.assertNotIn("stdout", json.dumps(wire.requests))
            replay = client.get("/api/programming-replay/" + reply["interaction_id"],
                                headers=self.headers("teacher")).json()
            self.assertEqual(len([step for step in replay["steps"] if step["kind"] == "model_usage"]), 2)
            edited = self.post_turn(client, {**task, "source": "# Local private draft\n" + task["source"]},
                                    session_id=reply["session_id"]).json()
            self.assertEqual(edited["mode"], "offline_mcp")
            answer = self.post_turn(client, task, message="直接给我完整代码").json()
            self.assertEqual(answer["hint_level"], 1)
            self.assertEqual(len(wire.requests), 2)

    def test_schema_error_and_persisted_cap(self):
        settings = model_settings(calls=2)
        ledger = Path(self._tmp.name) / "budget.sqlite"
        wire = WireFixture([{"candidate": {"probe": "not-allowed", "line": 3}}, {"hint": "wrong schema"}])
        with self.client(mcp_factory=fixture_mcp, model_factory=lambda: (
                StructuredOpenAI(settings, opener=wire), DurableWebBudget(settings, ledger))) as client:
            task = self.task(client)
            first = self.post_turn(client, task).json()
            self.assertEqual((first["mode"], first["status"]), ("deepseek_fallback", "uncertain"))
            second = self.post_turn(client, task).json()
            self.assertEqual(second["mode"], "deepseek_fallback")
            self.assertEqual(len(wire.requests), 2)
        self.assertIsNone(DurableWebBudget(settings, ledger).reserve())

    @skipUnless(find_spec("mcp"), "需要真实 stdio 客户端")
    def test_real_stdio_without_docker(self):
        with patch.dict("os.environ", {"AIEDU05_DOCKER_ENABLED": "0"}), self.client() as client:
            task = self.task(client)
            source = "def _demo(x=[]):\n    return x"
            reply = self.post_turn(client, {**task, "source": source}).json()
            self.assertEqual(reply["mode"], "offline_static")
            self.assertEqual((reply["execution"], reply["model_source"]), ("static_only", "not_used"))
            self.assertIn({"code": "E002", "line": 1}, reply["findings"])
            self.assertIsNone(reply["case_count"])
            self.assertTrue(client.get("/api/programming-evidence").json()["formal"])
            self.assertEqual(client.get("/programming-workbench.html").status_code, 200)

    def test_not_eligible_for_external_call_without_docker(self):
        wire = WireFixture([])
        settings = model_settings()
        with patch.dict("os.environ", {"AIEDU05_DOCKER_ENABLED": "0"}), self.client(model_factory=lambda: (
                StructuredOpenAI(settings, opener=wire),
                DurableWebBudget(settings, Path(self._tmp.name) / "budget.sqlite"))) as client:
            reply = self.post_turn(client, self.task(client)).json()
            self.assertEqual(reply["mode"], "offline_static")
            self.assertEqual(wire.requests, [])

    def test_bad_model_configuration_degrades(self):
        with patch.dict("os.environ", {"AIEDU05_WEB_MODEL": "deepseek", "AIEDU05_WEB_APPROVED_BUDGET": ""}):
            with self.client(model_factory=configured_web_model) as client:
                self.assertEqual(client.get("/api/programming-workbench", headers=self.headers()).json()["model_mode"],
                                 "config_unavailable")

    def test_full_answer_and_missing_session_are_safely_handled(self):
        settings = model_settings()
        reference = JsonQuestionBank().get("sum-inclusive").reference
        wire = WireFixture([{"candidate": {"probe": "range_stop", "line": 3}},
                            {"hint": reference}])
        with self.client(mcp_factory=fixture_mcp, model_factory=lambda: (
                StructuredOpenAI(settings, opener=wire),
                DurableWebBudget(settings, Path(self._tmp.name) / "budget.sqlite"))) as client:
            task = self.task(client)
            self.assertEqual(self.post_turn(client, task, session_id="x").status_code, 422)
            self.assertEqual(self.post_turn(client, task, session_id="a" * 32).status_code, 404)
            self.assertEqual(self.post_turn(client, {**task, "source": " \n "}).status_code, 400)
            reply = self.post_turn(client, task).json()
            self.assertEqual(reply["status"], "supported")
            self.assertNotIn(reference, reply["hint"])
            teacher = client.get("/api/programming-replay/" + reply["interaction_id"],
                                 headers=self.headers("teacher")).json()
            self.assertTrue(any(step.get("verdict") == "leak" for step in teacher["steps"]))

    def test_mcp_shapes_and_review_queue(self):
        assignment = JsonQuestionBank().get("sum-inclusive").assignment
        cases = [{"case_id": case.id, "status": "passed"} for case in assignment.cases]
        backend = WorkbenchMCP(None, None)
        with patch.object(backend, "_call", return_value={
                "assignment_id": assignment.id, "origin": assignment.origin,
                "passed": 3, "total": 3, "cases": cases, "evidence_count": 3, "confidence": None}) as tool:
            self.assertEqual(backend.grade(assignment, "fixture").passed, 3)
            tool.return_value["total"] = 2
            with self.assertRaises(SandboxUnavailable):
                backend.grade(assignment, "fixture")
        review = prepare()
        self.assertEqual(review["provenance"], "synthetic_development")
        self.assertIsNone(review["formal_real_samples"])
        self.assertEqual(len(review["heldout_requests"]), 48)
        self.assertTrue(all(row["full_answer_leak"] is None for row in review["heldout_drafts"]))

    @skipUnless(os.getenv("AIEDU05_RUN_DOCKER_TESTS") == "1" and find_spec("mcp"),
                "需要本机专用 Docker 与真实 MCP")
    def test_live_docker_mcp_and_teacher_replay(self):
        with self.client() as client:
            task = self.task(client)
            reply = self.post_turn(client, task).json()
            self.assertEqual(reply["mode"], "offline_mcp")
            self.assertEqual((reply["baseline_count"], reply["case_count"]), (1, 3))
            self.assertEqual(reply["status"], "supported")
            trace = client.get("/api/programming-replay/" + reply["interaction_id"],
                               headers=self.headers("teacher")).json()["steps"]
            self.assertTrue(any(row.get("phase") == "isolated_copy" and row.get("passed") == 3 for row in trace))

    def test_budget_needs_private_ledger_and_reserves_conservatively(self):
        path = Path(self._tmp.name) / "budget.sqlite"
        self.assertIsNone(DurableWebBudget(model_settings(budget="0.01"), path).reserve())
        self.assertEqual(DurableWebBudget(model_settings(), path).reserve(), Decimal("0.03584"))
        path.chmod(0o644)
        with self.assertRaises(ValueError):
            DurableWebBudget(model_settings(), path)

    def test_review_cli_and_one_command_bootstrap(self):
        from packages.core.db import set_db
        from scripts.programming_workbench import serve

        output = Path(self._tmp.name) / "review.json"
        with patch("sys.argv", ["review_queue", "--output", str(output)]):
            prepare_review()
        self.assertEqual(json.loads(output.read_text())["schema_examples"], 1)
        try:
            with patch.dict(os.environ, {}, clear=False), patch("uvicorn.run") as launch, redirect_stdout(StringIO()):
                serve(Path(self._tmp.name) / "demo.sqlite", 18749, False)
                self.assertEqual(launch.call_args.kwargs["host"], "127.0.0.1")
                self.assertEqual(os.environ["AIEDU05_WEB_MODEL"], "offline")
                roles = json.loads(os.environ["AIEDU05_FASTAPI_DEMO_TOKENS"])
                self.assertEqual(set(roles.values()), {"student:WORKBENCH-STUDENT", "teacher:WORKBENCH-TEACHER"})
        finally:
            set_db(self.db)


    def test_unavailable_api_and_unverified_candidate_keep_baseline(self):
        class Unavailable(WireFixture):
            def open(self, request, timeout):
                self.requests.append(None)
                raise TimeoutError

        for suffix, wire, expected in (
            ("unavailable", Unavailable([]), ("deepseek_fallback", "model_candidate_unavailable", 2)),
            ("wrong-line", WireFixture([{"candidate": {"probe": "range_stop", "line": 2}}]),
             ("deepseek", "probe_not_applicable", 1)),
        ):
            settings = model_settings()
            with self.subTest(case=suffix), self.client(mcp_factory=fixture_mcp, model_factory=lambda: (
                    StructuredOpenAI(settings, opener=wire),
                    DurableWebBudget(settings, Path(self._tmp.name) / f"{suffix}.sqlite"))) as client:
                reply = self.post_turn(client, self.task(client)).json()
                self.assertEqual((reply["model_source"], reply["reason"], len(wire.requests)), expected)
                self.assertEqual((reply["execution"], reply["baseline_count"]), ("baseline_tests", 1))
                self.assertEqual(reply["status"], "uncertain")
                self.assertIsNone(reply["diagnosis"])
