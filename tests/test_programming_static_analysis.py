"""静态分析适配层与真实 MCP stdio 子进程的契约验证。"""

import asyncio
import os
import sys
import unittest
from dataclasses import asdict
from importlib.util import find_spec
from unittest.mock import patch

from packages.agents.review import StaticAnalyzer
from packages.programming.static_analysis import (
    MAX_DIAGNOSTICS,
    MAX_SOURCE_CHARS,
    MAX_SOURCE_LINES,
    StaticAnalysisInputError,
    analyze_source,
)
from packages.state import repo, tracker
from tests.base import DBTestCase, ROOT


TOOL_NAME = "analyze_python_code"
MUTABLE_DEFAULT_SOURCE = (
    "def _collect(\n"
    "    item,\n"
    "    seen=[],\n"
    "):\n"
    "    seen.append(item)\n"
    "    return list(seen)\n"
)


class TestStaticAnalysis(unittest.TestCase):
    def test_clean_source(self):
        result = analyze_source("answer = 42\n")
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(result.evidence_count, 0)
        self.assertIsNone(result.confidence)
        self.assertFalse(result.truncated)

    def test_reuses_original_rule_and_position(self):
        original = StaticAnalyzer().analyze_source("submission.py", MUTABLE_DEFAULT_SOURCE)
        self.assertEqual([(item.rule, item.line) for item in original], [("E002", 3)])
        actual = analyze_source(MUTABLE_DEFAULT_SOURCE)
        fields = ("rule", "line", "category", "severity", "message", "suggestion")
        self.assertEqual(
            [asdict(item) for item in actual.diagnostics],
            [{field: getattr(item, field) for field in fields} for item in original],
        )
        self.assertEqual(actual.evidence_count, 1)

    def test_syntax_error_preserves_original_diagnostic(self):
        result = analyze_source("answer = 42\ndef (:\n")
        self.assertEqual(result.status, "syntax_error")
        self.assertEqual([(item.rule, item.line) for item in result.diagnostics], [("E000", 2)])
        self.assertTrue(result.diagnostics[0].message.startswith("语法错误："))

    def test_source_is_neither_imported_nor_executed(self):
        result = analyze_source("import aiedu05_fixture_not_installed\nraise AssertionError()\n")
        self.assertEqual(result.status, "ok")
        self.assertEqual([(item.rule, item.line) for item in result.diagnostics], [("E007", 1)])

    def test_rejects_blank_before_analysis(self):
        with patch.object(StaticAnalyzer, "analyze_source") as analyzer:
            for source in ("", " \t\n"):
                with self.subTest(source=source), self.assertRaisesRegex(
                    StaticAnalysisInputError, "空白",
                ):
                    analyze_source(source)
            analyzer.assert_not_called()

    def test_rejects_oversized_input_before_analysis(self):
        with patch.object(StaticAnalyzer, "analyze_source") as analyzer:
            with self.assertRaisesRegex(StaticAnalysisInputError, str(MAX_SOURCE_CHARS)):
                analyze_source("x" * (MAX_SOURCE_CHARS + 1))
            with self.assertRaisesRegex(StaticAnalysisInputError, str(MAX_SOURCE_LINES)):
                analyze_source("x=1\n" * (MAX_SOURCE_LINES + 1))
            analyzer.assert_not_called()

    def test_accepts_input_at_size_boundaries(self):
        self.assertEqual(analyze_source("#" * MAX_SOURCE_CHARS).status, "ok")
        self.assertEqual(analyze_source("x=1\n" * MAX_SOURCE_LINES).status, "ok")

    def test_caps_diagnostics_and_reports_full_count(self):
        result = analyze_source("x == None\n" * (MAX_DIAGNOSTICS + 1))
        self.assertEqual(len(result.diagnostics), MAX_DIAGNOSTICS)
        self.assertEqual(result.evidence_count, MAX_DIAGNOSTICS + 1)
        self.assertTrue(result.truncated)

    def test_reports_depth_limit(self):
        with patch.object(StaticAnalyzer, "analyze_source", side_effect=RecursionError):
            with self.assertRaisesRegex(StaticAnalysisInputError, "分析深度"):
                analyze_source("x = 1")

    def test_reports_invalid_unicode(self):
        with self.assertRaisesRegex(StaticAnalysisInputError, "Unicode"):
            analyze_source("# \ud800")


@unittest.skipUnless(find_spec("mcp"), "未安装可选 MCP 依赖")
class TestMCPStaticAnalysis(DBTestCase):
    seed_course = True

    async def _exchange(self, *arguments):
        from mcp import Client, StdioServerParameters

        env = {key: value for key, value in os.environ.items() if key.startswith("COVERAGE_")}
        env["AIEDU_DB_URL"] = f"sqlite:///{self.db.path}"
        server = StdioServerParameters(
            command=sys.executable,
            args=["-m", "apps.mcp.server"],
            env=env,
            cwd=ROOT,
        )
        async with asyncio.timeout(20):
            async with Client(server) as client:
                listing = await client.list_tools()
                results = [await client.call_tool(TOOL_NAME, case) for case in arguments]
        return listing.tools, results

    def test_stdio_tool_discovery_and_schemas(self):
        tools, _ = asyncio.run(self._exchange())
        (tool,) = [tool for tool in tools if tool.name == TOOL_NAME]
        self.assertEqual(tool.input_schema["required"], ["source"])
        source = tool.input_schema["properties"]["source"]
        self.assertEqual(source["type"], "string")
        self.assertEqual(source["minLength"], 1)
        self.assertEqual(source["maxLength"], MAX_SOURCE_CHARS)
        self.assertIn("diagnostics", tool.output_schema["required"])
        self.assertTrue(tool.annotations.read_only_hint)

    def test_stdio_call_returns_schema_valid_diagnostics(self):
        from jsonschema import validate

        tools, results = asyncio.run(self._exchange(
            {"source": "answer = 42\n"},
            {"source": MUTABLE_DEFAULT_SOURCE},
            {"source": "answer = 42\ndef (:\n"},
        ))
        (tool,) = [tool for tool in tools if tool.name == TOOL_NAME]
        for result in results:
            self.assertFalse(result.is_error)
            validate(result.structured_content, tool.output_schema)
        clean, mutable, syntax = [result.structured_content for result in results]
        self.assertEqual(clean["diagnostics"], [])
        self.assertEqual(mutable, asdict(analyze_source(MUTABLE_DEFAULT_SOURCE)))
        self.assertEqual(mutable["diagnostics"][0]["rule"], "E002")
        self.assertEqual(mutable["diagnostics"][0]["line"], 3)
        self.assertEqual(syntax["status"], "syntax_error")
        self.assertEqual(syntax["diagnostics"][0]["rule"], "E000")
        self.assertEqual(syntax["diagnostics"][0]["line"], 2)

    def test_stdio_rejects_bad_schema_and_recovers(self):
        _, results = asyncio.run(self._exchange(
            {}, {"source": 42}, {"source": ""}, {"source": "x = 1"},
        ))
        for result in results[:-1]:
            self.assertTrue(result.is_error)
            self.assertIsNone(result.structured_content)
        self.assertFalse(results[-1].is_error)

    def test_stdio_rejects_whitespace_and_resource_limits(self):
        _, results = asyncio.run(self._exchange(
            {"source": " \t\n"},
            {"source": "#" * (MAX_SOURCE_CHARS + 1)},
            {"source": "x=1\n" * (MAX_SOURCE_LINES + 1)},
        ))
        for result, expected in zip(results, ("空白", str(MAX_SOURCE_CHARS), str(MAX_SOURCE_LINES))):
            self.assertTrue(result.is_error)
            self.assertIn(expected, result.content[0].text)

    def test_stdio_leaves_student_state_and_model_log_unchanged(self):
        tracker.record(self.student, "quiz", kp_id=self.kp["A"], is_correct=True, source="quiz")
        mastery = repo.get_mastery(self.student, self.kp["A"])
        events = repo.list_events(student_id=self.student)
        self.assertIsNotNone(mastery)
        self.assertTrue(events)

        _, results = asyncio.run(self._exchange({"source": MUTABLE_DEFAULT_SOURCE}))

        self.assertFalse(results[0].is_error)
        self.assertEqual(repo.get_mastery(self.student, self.kp["A"]), mastery)
        self.assertEqual(repo.list_events(student_id=self.student), events)
        self.assertEqual(self.db.query("SELECT * FROM llm_call_log"), [])
