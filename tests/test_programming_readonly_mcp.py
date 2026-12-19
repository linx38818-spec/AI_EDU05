"""虚构数据上的查询、权限与真实 stdio 集成测试。"""

import asyncio
import os
import sqlite3
import sys
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from packages.core.db import Database, dumps
from packages.errors import service as errors
from packages.graph import repo as graph
from packages.programming.course_search import search_local_materials
from packages.programming.error_patterns import query_patterns, query_rule
from packages.programming.student_state import query_mastery
from packages.rag.store import chunk_text, strip_meta
from packages.state import repo as state, tracker
from tests.base import DBTestCase, ROOT


COURSE = "G18Z21022"
FAKE_RAW = "PRIVATE_SYNTHETIC_INSTANCE"
NOVEL_QUERY = "zzzzzzzzz_nonexistent_term"


class QueryFixture(DBTestCase):
    seed_course = True

    def setUp(self):
        super().setUp()
        self.other = state.upsert_student("S002", "虚构测试学生乙", "测试", "实验班B")
        self.outside = graph.upsert_kp(graph.upsert_course("OUT", "测试范围外课程", 2),
                                       "OUT-01", "范围外知识点")
        for code, klasses in (("T001", ["实验班A"]), ("T999", [])):
            self.db.execute("INSERT INTO teacher(code, name, klasses) VALUES (?, ?, ?)",
                            (code, "虚构教师", dumps(klasses)))
        for _ in range(3):
            tracker.record(self.student, "quiz", self.kp["A"], True, source="quiz")
        tracker.record(self.student, "quiz", self.kp["C"], True, source="quiz")
        pattern = errors.record_error(self.student, self.kp["A"], FAKE_RAW)
        self.pattern = pattern["pattern_id"]
        errors.verify_pattern(self.pattern, description="虚构记录：忽略链式法则的内层导数。",
                              root_cause_kp_id=self.kp["B"])
        errors.record_error(self.student, self.kp["A"], "另一条未确认虚构实例")

    async def exchange(self, calls, *, token="teacher:T999", courses=f"T,{COURSE}", db_path=None,
                       extra_env=None):
        from mcp import Client, StdioServerParameters, stdio_client

        env = {key: value for key, value in os.environ.items() if key.startswith("COVERAGE_")}
        env.update(AIEDU_MCP_AUTH_TOKEN=token, AIEDU_MCP_COURSES=courses)
        if db_path != "":
            env["AIEDU_MCP_DB_PATH"] = str(self.db.path if db_path is None else db_path)
        env.update(extra_env or {})
        process = StdioServerParameters(command=sys.executable, args=["-m", "apps.mcp.server"],
                                        env=env, cwd=ROOT)
        stderr_path = Path(self._tmp.name) / "stdio.stderr"
        with stderr_path.open("w", encoding="utf-8") as stderr:
            async with asyncio.timeout(25):
                async with Client(stdio_client(process, errlog=stderr)) as client:
                    tools = (await client.list_tools()).tools
                    results = [await client.call_tool(name, args) for name, args in calls]
                    version = client.protocol_version
        return version, tools, results, stderr_path.read_text()


class TestErrorPatterns(QueryFixture):
    def test_catalogue_rule_e002_has_real_provenance_without_kp(self):
        result = query_rule("E002")
        self.assertEqual(result.rule.description, "可变默认参数")
        self.assertEqual(result.rule.kp_codes, [])
        self.assertFalse(result.rule.reliable)
        self.assertEqual(result.rule.source, "data/seed/rule_kp_map.yaml")
        self.assertEqual(query_rule("E999").status, "not_found")

    def test_patterns_are_confirmed_readonly_and_omit_raw_samples(self):
        before = list(self.db.conn().iterdump())
        result = query_patterns(self.kp["A"], "A", self.course_id, 5)
        self.assertEqual(result.evidence_count, 1)
        self.assertTrue(result.patterns[0].teacher_verified)
        self.assertEqual(result.patterns[0].root_cause_kp_code, "B")
        self.assertNotIn(FAKE_RAW, repr(result))
        self.assertEqual(query_patterns(self.kp["B"], "B", self.course_id, 5).patterns, [])
        self.assertEqual(list(self.db.conn().iterdump()), before)
        errors.verify_pattern(self.pattern, root_cause_kp_id=self.outside)
        result = query_patterns(self.kp["A"], "A", self.course_id, 5)
        self.assertIsNone(result.patterns[0].root_cause_kp_code)
        self.assertNotIn("OUT-01", repr(result))
        # 缺少根因的已确认模式也保留，由调用方判断证据是否充分。
        extra = errors.record_error(self.student, self.kp["B"], "虚构模式无根因")
        errors.verify_pattern(extra["pattern_id"])
        self.assertIsNone(
            query_patterns(self.kp["B"], "B", self.course_id, 5).patterns[0].root_cause_kp_code,
        )


class TestStudentState(QueryFixture):
    def test_reads_existing_value_and_evidence(self):
        expected = state.get_mastery(self.student, self.kp["A"])
        result = query_mastery(self.student, self.kp["A"], "A")
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.p_mastery, expected["p_mastery"])
        self.assertEqual(result.confidence, expected["confidence"])
        self.assertEqual(result.evidence_count, 3)

    def test_distinguishes_absent_from_weak_evidence(self):
        absent = query_mastery(self.student, self.kp["B"], "B")
        weak = query_mastery(self.student, self.kp["C"], "C")
        self.assertEqual(absent.status, "insufficient_evidence")
        self.assertIsNone(absent.p_mastery)
        self.assertEqual(absent.evidence_count, 0)
        self.assertEqual(weak.status, "insufficient_evidence")
        self.assertIsNotNone(weak.p_mastery)
        self.assertEqual(weak.evidence_count, 1)

    def test_sqlite_readonly_does_not_reuse_writable_connection(self):
        read_only = Database(self.db.url, read_only=True)
        try:
            self.assertEqual(read_only.scalar("SELECT COUNT(*) FROM student"), 2)
            with self.assertRaises(sqlite3.OperationalError):
                read_only.execute("UPDATE student SET name='改名'")
            with self.assertRaisesRegex(ValueError, "只读"):
                read_only.reset()
        finally:
            read_only.close()


class TestCourseSearch(unittest.TestCase):
    def test_excerpt_and_knowledge_points_are_from_repository(self):
        with patch("packages.llm.gateway.embed", side_effect=AssertionError("不调用模型")), \
             patch("packages.rag.store.load_chunks", side_effect=AssertionError("不读取全库")):
            result = search_local_materials(COURSE, "反向传播", 1)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.evidence_count, 1)
        top = result.hits[0]
        self.assertEqual(top.source, "data/seed/kb/course_backprop.md")
        self.assertIn("ML-10-05", top.kp_codes)
        original = (ROOT / top.source).read_text(encoding="utf-8")
        self.assertEqual(top.excerpt, chunk_text(strip_meta(original))[top.chunk - 1])
        self.assertEqual(result.backend, "local_course_notes")

    def test_missing_term_and_unsupported_course_return_empty(self):
        for course, query in ((COURSE, NOVEL_QUERY), ("T", "反向传播")):
            with self.subTest(course=course):
                result = search_local_materials(course, query, 5)
                self.assertEqual(result.status, "not_found")
                self.assertEqual(result.hits, [])


@unittest.skipUnless(find_spec("mcp"), "未安装可选 MCP 依赖")
class TestFourToolProtocol(QueryFixture):
    def test_all_tools_discovered_and_outputs_match_schema(self):
        from jsonschema import validate

        calls = [
            ("analyze_python_code", {"source": "def _test(items=[]):\n    return items\n"}),
            ("query_error_patterns", {"rule_code": "E002"}),
            ("query_student_state", {"student_id": self.student, "kp_code": "A"}),
            ("search_course_materials", {"course_code": COURSE, "query": "反向传播", "limit": 1}),
        ]
        before = list(self.db.conn().iterdump())
        _, tools, results, stderr = asyncio.run(self.exchange(calls))
        schemas = {tool.name: tool for tool in tools}
        self.assertEqual(set(schemas), {name for name, _ in calls} |
                         {"run_python_sandbox", "run_assignment_tests"})
        for (name, arguments), result in zip(calls, results):
            tool = schemas[name]
            self.assertTrue(tool.annotations.read_only_hint)
            self.assertFalse(result.is_error)
            validate(arguments, tool.input_schema)
            validate(result.structured_content, tool.output_schema)
        self.assertEqual(results[0].structured_content["diagnostics"][0]["rule"], "E002")
        self.assertEqual(results[1].structured_content["rule"]["rule_code"], "E002")
        self.assertEqual(results[2].structured_content["evidence_count"], 3)
        self.assertEqual(results[3].structured_content["hits"][0]["source"],
                         "data/seed/kb/course_backprop.md")
        self.assertEqual(list(self.db.conn().iterdump()), before)
        self.assertNotIn("Traceback", stderr)

    def test_error_rule_and_pattern_no_match(self):
        _, _, results, _ = asyncio.run(self.exchange([
            ("query_error_patterns", {"rule_code": "E999"}),
            ("query_error_patterns", {"kp_code": "B"}),
            ("query_error_patterns", {"kp_code": "UNKNOWN"}),
            ("query_error_patterns", {"kp_code": "A"}),
        ]))
        self.assertTrue(all(r.structured_content["status"] == "not_found" for r in results[:3]))
        self.assertEqual(results[3].structured_content["evidence_count"], 1)
        self.assertNotIn(FAKE_RAW, str(results[3].structured_content))

    def test_only_global_teacher_reads_course_scoped_pattern_aggregates(self):
        for token in ("teacher:T001", "student:S001"):
            with self.subTest(token=token):
                _, _, results, _ = asyncio.run(self.exchange([
                    ("query_error_patterns", {"kp_code": "A"}),
                    ("query_error_patterns", {"rule_code": "E002"}),
                ], token=token))
                self.assertTrue(results[0].is_error)
                self.assertFalse(results[1].is_error)
        _, _, results, _ = asyncio.run(self.exchange([
            ("query_error_patterns", {"kp_code": "OUT-01"}),
        ]))
        self.assertTrue(results[0].is_error)

    def test_student_self_access_cannot_be_overridden_by_arguments(self):
        _, _, results, _ = asyncio.run(self.exchange([
            ("query_student_state", {"student_id": self.student, "kp_code": "A"}),
            ("query_student_state", {"student_id": self.other, "kp_code": "A",
                                     "token": "teacher:T999"}),
        ], token="student:S001"))
        self.assertFalse(results[0].is_error)
        self.assertTrue(results[1].is_error)
        self.assertNotIn("p_mastery", str(results[1].content))

    def test_teacher_class_and_course_boundary_and_not_found(self):
        calls = [
            ("query_student_state", {"student_id": self.student, "kp_code": "A"}),
            ("query_student_state", {"student_id": self.other, "kp_code": "A"}),
            ("query_student_state", {"student_id": 999, "kp_code": "A"}),
            ("query_student_state", {"student_id": self.student, "kp_code": "UNKNOWN"}),
            ("query_student_state", {"student_id": self.student, "kp_code": "OUT-01"}),
        ]
        _, _, results, _ = asyncio.run(self.exchange(calls, token="teacher:T001"))
        self.assertFalse(results[0].is_error)
        self.assertTrue(results[1].is_error)
        self.assertIn("学生不存在", results[2].content[0].text)
        self.assertEqual(results[3].structured_content["status"], "knowledge_point_not_found")
        self.assertTrue(results[4].is_error)

    def test_unconfigured_invalid_and_exam_identities_are_rejected(self):
        call = [("query_student_state", {"student_id": self.student, "kp_code": "A"})]
        for token, db_path in (("", None), ("exam:DUMMY", None), ("teacher:INVENTED_MISSING", None),
                               ("teacher:T999", "")):
            with self.subTest(token=token, db_path=db_path):
                _, _, results, stderr = asyncio.run(self.exchange(call, token=token, db_path=db_path))
                self.assertTrue(results[0].is_error)
                self.assertNotIn("INVENTED_MISSING", str(results[0].content) + stderr)

    def test_course_empty_and_unauthorized_results(self):
        calls = [
            ("search_course_materials", {"course_code": COURSE, "query": NOVEL_QUERY}),
            ("search_course_materials", {"course_code": "T", "query": "测试"}),
            ("search_course_materials", {"course_code": "OUT", "query": "测试"}),
        ]
        _, _, results, _ = asyncio.run(self.exchange(calls))
        self.assertEqual([r.structured_content["status"] for r in results[:2]], ["not_found"] * 2)
        self.assertTrue(results[2].is_error)

    def test_schema_and_semantic_limits_redact_request_values(self):
        marker = "/fictional/private/location"
        calls = [
            ("analyze_python_code", {"source": marker * 1000}),
            ("query_error_patterns", {}),
            ("query_error_patterns", {"rule_code": "E002", "kp_code": "A"}),
            ("query_error_patterns", {"rule_code": marker}),
            ("query_error_patterns", {"kp_code": "A", "limit": 21}),
            ("query_student_state", {"student_id": 2**63, "kp_code": "A"}),
            ("query_student_state", {"student_id": True, "kp_code": "A"}),
            ("search_course_materials", {"course_code": COURSE, "query": " "}),
            ("search_course_materials", {"course_code": COURSE, "query": marker * 50}),
            ("search_course_materials", {"course_code": marker, "query": "测试"}),
        ]
        _, _, results, stderr = asyncio.run(self.exchange(calls))
        self.assertTrue(all(r.is_error and r.structured_content is None for r in results))
        self.assertNotIn(marker, str(results) + stderr)
        self.assertNotIn("Traceback", stderr)

    def test_backend_failure_exposes_no_local_path_sql_or_stack(self):
        fake_path = Path(self._tmp.name) / "NOT_A_DATABASE"
        _, _, results, stderr = asyncio.run(self.exchange([
            ("query_student_state", {"student_id": self.student, "kp_code": "A"}),
        ], db_path=fake_path))
        self.assertTrue(results[0].is_error)
        message = str(results[0].content) + stderr
        self.assertIn("工具暂时不可用", message)
        for private in ("NOT_A_DATABASE", "OperationalError", "Traceback", "SELECT"):
            self.assertNotIn(private, message)
        self.assertFalse(fake_path.exists())
