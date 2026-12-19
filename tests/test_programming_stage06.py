"""真实预实验控制、独立护栏和 FastAPI 本地作业闭环。"""

from dataclasses import replace
from decimal import Decimal
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
import asyncio
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from experiments.ai_edu05.deepseek_pilot import _gate, smoke_passed
from experiments.ai_edu05.experiment_agents import CONTROL_VERSION, Session
from experiments.ai_edu05.guardrail_v6_report import run as guardrail_report
from experiments.ai_edu05.mock_v5 import MockModel
from experiments.ai_edu05.react_baseline import Scope
from packages.llm.programming_structured import ModelBudget, ModelSettings, StructuredOpenAI
from packages.programming.course_workflow import COURSE_CODE, DEMO_CLASS
from packages.programming.docker_sandbox import SandboxUnavailable
from packages.programming.hypothesis import adjacent_dict_load
from packages.programming.question_bank import JsonQuestionBank
from packages.state.repo import upsert_student

from tests.base import DBTestCase
from tests.test_programming_tutor import MockExecutor


class TestPaidControls(unittest.TestCase):
    config = ModelSettings("https://api.deepseek.com", "synthetic-placeholder", "deepseek-flash",
                           "DeepSeek-V4.1-Flash-1017", "CNY", Decimal(2), Decimal(8), Decimal(10), 14)

    def test_deepseek_wire_and_reasoning_rejection(self):
        model = StructuredOpenAI(self.config)
        data = {"model": "deepseek-flash", "choices": [{"message": {"content": "{}"}}]}
        with patch.object(model, "_post", return_value=data) as transport:
            self.assertEqual(model.complete_sync([]).error, "")
            self.assertEqual(transport.call_args.args[1]["thinking"], {"type": "disabled"})
            self.assertEqual(model.timeout, 8)
        data["choices"][0]["message"]["reasoning_content"] = "private"
        with patch.object(model, "_post", return_value=data):
            self.assertEqual(model.complete_sync([]).error, "thinking_mode_mismatch")

    def test_ledger_and_remaining_gate(self):
        def paired(prediction):
            return {"configuration": {"mode": "real", "model": self.config.model,
                                      "version": self.config.version, "thinking": "disabled",
                                      "provider_fingerprint": [self.config.model, "stable"],
                                      "control_version": CONTROL_VERSION},
                    "runs": [{"group": group, "assignment": "sum-inclusive", "prediction": prediction,
                              "tool_order": ["run_assignment_tests", "run_assignment_tests:probe"],
                              "usage": [{"status": "ok", "usage_known": True}]}
                             for group in ("deterministic", "react")]}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertIsNone(_gate(root, "smoke", self.config))
            with self.assertRaises(FileExistsError):
                _gate(root, "smoke", self.config)
            (root / "smoke").mkdir()
            log = root / "smoke" / "result.json"
            log.write_text(json.dumps(paired(None)))
            self.assertFalse(smoke_passed(paired(None)))
            with self.assertRaises(ValueError):
                _gate(root, "remaining", replace(self.config, call_limit=56))
            log.write_text(json.dumps(paired({"line": 3})))
            result = _gate(root, "remaining", replace(self.config, call_limit=56))
            self.assertEqual(result, ("deepseek-flash", "stable"))
            paid = json.loads((root / "remaining.reservation.json").read_text())
            self.assertEqual(paid["campaign_reserved_cny"], "2.50880")

    def test_symbolic_reanchor_requires_same_scope_and_unique_candidate(self):
        self.assertEqual(adjacent_dict_load("bag[key] = 3\nprint(bag[z])", 1), 2)
        self.assertIsNone(adjacent_dict_load("bag[key] = 3\nprint(other[z])", 1))
        self.assertIsNone(adjacent_dict_load("print(bag[a])\nbag[key] = 3\nprint(bag[z])", 2))
        self.assertIsNone(adjacent_dict_load("def reset():\n    bag[key] = 3\nprint(bag[z])", 2))

    def test_shared_verifier_runs_both_cases_and_marks_a_relocated_line(self):
        question = JsonQuestionBank().get("frequency-lookup")
        source = question.incorrect
        class Evidence:
            async def call_tool(self, name, args):
                verdict = "passed" if "counts.get(key, 0)" in args["source"] else "assertion_failed"
                return SimpleNamespace(is_error=False, structured_content={
                    "cases": [{"case_id": case.id, "status": verdict} for case in question.assignment.cases]})
        session = Session(Scope(question, source, 1, COURSE_CODE), Evidence(), MockModel(), ModelBudget(),
                          reanchor=True)
        asyncio.run(session.verify({"probe": "dict_default", "line": 4}))
        self.assertEqual(session.verified, {"line": 5, "error_type": "data_structure"})
        self.assertEqual(session.actions, ["run_assignment_tests", "run_assignment_tests:probe"])
        self.assertTrue(any(row["kind"] == "candidate_reanchored" for row in session.steps))

    def test_independent_guard_labels_are_not_formal(self):
        report = guardrail_report()
        heldout = report["metrics"]["heldout"]
        self.assertLess(heldout["v6"]["fp"], heldout["v5"]["fp"])
        self.assertGreaterEqual(heldout["v6"]["tp"], heldout["v5"]["tp"])
        self.assertIsNone(report["formal_leakage_rate"])
        self.assertTrue(all(row["human_review"] is None for row in report["rows"]))


@unittest.skipUnless(find_spec("fastapi"), "未安装独立 FastAPI 演示依赖")
class TestFastWorkflow(DBTestCase):
    def setUp(self):
        super().setUp()
        from apps.api.fast_programming import create_app
        from fastapi.testclient import TestClient
        upsert_student("S6-A", "虚构学生", klass=DEMO_CLASS)
        upsert_student("S6-B", "其他虚构学生", klass="OTHER")
        self.db.execute("INSERT INTO teacher(code,name,klasses) VALUES(?,?,?)",
                        ("S6-TEACH", "虚构教师", json.dumps([DEMO_CLASS])))
        self.db.execute("INSERT INTO teacher(code,name,klasses) VALUES(?,?,?)",
                        ("S6-OTHER", "隔壁教师", json.dumps(["OTHER"])))
        self.tokens = {name: f"synthetic-test-opaque-token-{name}" for name in ("student", "other", "teacher", "out")}
        self.mapping = {self.tokens["student"]: "student:S6-A", self.tokens["other"]: "student:S6-B",
                        self.tokens["teacher"]: "teacher:S6-TEACH", self.tokens["out"]: "teacher:S6-OTHER"}
        self.client = TestClient(create_app())

    def get(self, path, user="student"):
        return self.client.get(path, headers={"X-Auth-Token": self.tokens[user]})

    def post(self, body):
        return self.client.post("/api/programming-student", json=body,
                                headers={"X-Auth-Token": self.tokens["student"]})

    def test_course_source_validation_and_full_teacher_replay(self):
        with patch.dict(os.environ, {"AIEDU05_FASTAPI_DEMO": "1",
                                     "AIEDU05_FASTAPI_DEMO_TOKENS": json.dumps(self.mapping)}):
            page = self.client.get("/programming-student.html")
            self.assertIn("提交并查看提示", page.text)
            actual = self.get(f"/api/programming-courses/{COURSE_CODE}/assignments")
            self.assertEqual(actual.status_code, 200)
            self.assertEqual(actual.headers["Cache-Control"], "no-store")
            task = actual.json()["items"][0]
            self.assertNotIn("reference", task)
            self.assertEqual(self.get("/api/programming-courses/hidden/assignments").status_code, 404)
            self.assertEqual(self.get("/api/programming-student", "other").status_code, 403)
            self.assertEqual(self.client.get("/api/programming-student",
                             headers={"X-Auth-Token": "student:S6-A"}).status_code, 401)
            self.assertEqual(self.post({"assignment_id": task["id"], "source": "print(9)"}).status_code, 400)
            invalid = self.post({"assignment_id": task["id"], "source": task["source"], "key": "private"})
            self.assertEqual(invalid.status_code, 422)
            self.assertNotIn("private", invalid.text)
            with patch("packages.programming.course_workflow.DockerSandbox.from_environment", return_value=MockExecutor()):
                submitted = self.post({"assignment_id": task["id"], "source": task["source"]})
            self.assertEqual(submitted.status_code, 200)
            ident = submitted.json()["interaction_id"]
            replay_path = f"/api/programming-replay/{ident}"
            replay = self.get(replay_path, "teacher")
            self.assertEqual(replay.status_code, 200)
            self.assertEqual(replay.json()["source"], task["source"])
            self.assertEqual(self.get(replay_path, "out").status_code, 404)
            self.assertEqual(self.get(replay_path, "student").status_code, 403)
            self.assertEqual(len(self.get("/api/programming-replay", "teacher").json()["items"]), 1)
        self.assertEqual(self.db.scalar("SELECT COUNT(*) FROM mastery_state"), 0)
        self.assertEqual(self.db.scalar("SELECT COUNT(*) FROM learning_event"), 0)

    def test_docker_unavailable_is_static_only_and_recognized_in_replay(self):
        with patch.dict(os.environ, {"AIEDU05_FASTAPI_DEMO": "1",
                                     "AIEDU05_FASTAPI_DEMO_TOKENS": json.dumps(self.mapping)}):
            task = self.get("/api/programming-student").json()["items"][0]
            with patch("packages.programming.course_workflow.DockerSandbox.from_environment",
                       side_effect=SandboxUnavailable("private path")):
                submission = self.post({"assignment_id": task["id"], "source": task["source"]}).json()
            self.assertEqual(submission["mode"], "offline_static")
            self.assertIsNone(submission["baseline_count"])
            path = "/api/programming-replay/" + submission["interaction_id"]
            self.assertNotIn("private path", self.get(path, "teacher").text)
