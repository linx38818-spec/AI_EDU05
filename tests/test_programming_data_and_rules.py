"""数据规范、题库元数据和旧 MCP 客户端的规则扩展验证。"""

import asyncio
import json
import os
import tempfile
import unittest
from copy import deepcopy
from dataclasses import asdict
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path

from packages.programming.evaluation_data import validate_dataset
from packages.programming.question_bank import JsonQuestionBank, Verification
from packages.programming.static_analysis import analyze_source
from packages.programming.static_rules import ExpressionRule, RuleRegistry
from tests.base import ROOT
from tests.test_programming_readonly_mcp import QueryFixture


RULE_FILE = ROOT / "data/fixtures/programming-rules/floor-division.demo.json"
SCHEMA = ROOT / "data/schemas/programming-evaluation-v1.schema.json"


def example():
    item = JsonQuestionBank().get("sum-inclusive")
    case = item.assignment.cases[0]
    return {
        "schema_version": "1.0", "sample_id": "demo-1",
        "assignment_id": item.assignment.id,
        "prompt": {k: getattr(item, k) for k in ("title", "statement", "input_spec", "output_spec")},
        "submission": {"language": "python", "source": item.incorrect,
                       "digest": sha256(item.incorrect.encode()).hexdigest()},
        "reference": {"source": item.reference, "version": "dev-1"},
        "cases": [{"id": case.id, "role": "normal", "stdin": case.stdin,
                   "expected_stdout": case.stdout, "actual": {"status": "not_run", "stdout": None}}],
        "annotation": {"status": "draft", "human_review": "not_reviewed", "reviewer_ref": None,
                       "rubric_version": "1", "issues": [], "errors": [{
                           "kind": "boundary", "role": "primary", "rule_code": None,
                           "location": {"start_line": 3, "end_line": 3}, "root_cause": item.root_cause,
                           "knowledge_points": list(item.knowledge_points),
                           "evidence_case_ids": [case.id], "certainty": "plausible",
                       }]},
        "source": {"kind": "ai_synthetic", "generation_ref": "dev-fixture-v1",
                   "authorization": "development_only", "authorization_ref": None,
                   "deidentification": "not_applicable", "provenance_ref": "fixture",
                   "subject_group": None},
        "partition": {"split": "development", "task_family": "bounds", "dataset_version": "dev-1"},
    }


class TestEvaluationData(unittest.TestCase):
    def test_schema_example_and_final_guard(self):
        from jsonschema import Draft202012Validator

        schema = json.loads(SCHEMA.read_text())
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)
        sample = example()
        self.assertTrue(validator.is_valid(sample))
        self.assertEqual(validate_dataset([sample]), {"ai_synthetic": 1})
        sample["partition"]["split"] = "final_evaluation"
        self.assertFalse(validator.is_valid(sample))
        sample["source"].update(authorization="approved", authorization_ref="local-approval-ref")
        sample["annotation"].update(status="final", human_review="reviewed", reviewer_ref="teacher-ref")
        self.assertTrue(validator.is_valid(sample))
        sample["source"]["kind"] = "real_student"
        self.assertFalse(validator.is_valid(sample))

    def test_split_checks_groups_and_duplicate_ids(self):
        first = example()
        second = deepcopy(first)
        second["sample_id"] = "demo-2"
        second["partition"].update(split="final_evaluation", task_family="other-family")
        second["assignment_id"] = "other-assignment"
        with self.assertRaisesRegex(ValueError, "分组"):
            validate_dataset([first, second])
        second["partition"]["split"] = "unassigned"
        second["source"]["kind"] = "human_written"
        self.assertEqual(validate_dataset([first, second]), {"ai_synthetic": 1, "human_written": 1})
        with self.assertRaisesRegex(ValueError, "编号"):
            validate_dataset([first, first])

    def test_groups_follow_student_and_assignment_even_with_different_digest(self):
        first, second = example(), example()
        second["sample_id"] = "demo-2"
        second["partition"].update(split="final_evaluation", task_family="other-family")
        source = second["submission"]["source"] + "# 换行变体\n"
        second["submission"].update(source=source, digest=sha256(source.encode()).hexdigest())
        with self.assertRaisesRegex(ValueError, "分组"):
            validate_dataset([first, second])
        second["assignment_id"] = "other-assignment"
        for item in (first, second):
            item["source"]["subject_group"] = "student-group-sealed"
        with self.assertRaisesRegex(ValueError, "分组"):
            validate_dataset([first, second])

    def test_semantic_integrity(self):
        for field, value, message in (
            ("evidence_case_ids", ["missing"], "未知"),
            ("location", {"start_line": 5, "end_line": 9}, "位置"),
            ("root_cause", None, "证据"),
        ):
            sample = example()
            error = sample["annotation"]["errors"][0]
            error.update(certainty="confirmed")
            error[field] = value
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, message):
                validate_dataset([sample])
        sample = example()
        sample["annotation"]["errors"] *= 2
        with self.assertRaisesRegex(ValueError, "主要根因"):
            validate_dataset([sample])
        sample["cases"] *= 2
        with self.assertRaisesRegex(ValueError, "用例编号"):
            validate_dataset([sample])

    def test_full_bank_metadata_and_single_line_replacement(self):
        bank = JsonQuestionBank()
        self.assertEqual(len(bank.ids()), 20)
        self.assertIsNone(bank.get("demo-square"))
        for ident in bank.ids():
            item = bank.get(ident)
            self.assertEqual(item.assignment.origin, "synthetic_development")
            self.assertNotEqual(item.reference, item.incorrect)
            if item.verification:
                self.assertEqual(item.verification.apply(item.incorrect), item.reference)
                self.assertIsNone(item.verification.apply(""))
        recipe = bank.get("rectangle-area").verification
        with self.assertRaises(ValueError):
            Verification(**{**asdict(recipe), "after": "first\nsecond"})


class TestRegistry(unittest.TestCase):
    def test_structure_positive_negative_nested_and_validation(self):
        registry = RuleRegistry.from_file(RULE_FILE)
        self.assertEqual([(d.rule, d.line) for d in analyze_source("print(n / 10)\n", registry).diagnostics],
                         [("P901", 1)])
        self.assertFalse(analyze_source("print(n // 10)\n", registry).diagnostics)
        self.assertFalse(analyze_source("print(n / 10)\n").diagnostics)
        self.assertEqual(analyze_source("print(n / 10\n", registry).status, "syntax_error")
        rule = registry.rules["P901"]
        with self.assertRaises(ValueError):
            RuleRegistry([rule, rule])
        with self.assertRaises(ValueError):
            RuleRegistry([ExpressionRule("E002", "n / 10", "E", "H")])
        with self.assertRaises(SyntaxError):
            RuleRegistry([ExpressionRule("P902", "n /", "E", "H")])


    def test_registry_file_bounds(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rules.json"
            for data in (b" " * 16_385, b"{}"):
                path.write_bytes(data)
                with self.assertRaises(ValueError):
                    RuleRegistry.from_file(path)


@unittest.skipUnless(find_spec("mcp"), "未安装可选 MCP 依赖")
class TestRegistryProtocol(QueryFixture):
    def test_old_client_discovers_rule_in_both_tools_after_registration(self):
        calls = [
            ("query_error_patterns", {"rule_code": "P901"}),
            ("analyze_python_code", {"source": "n = int(input())\nprint(n / 10)\n"}),
            ("analyze_python_code", {"source": "n = int(input())\nprint(n // 10)\n"}),
            ("query_error_patterns", {"rule_code": "E002"}),
        ]
        exchanges = [asyncio.run(self.exchange(calls, extra_env=env)) for env in
                     ({}, {"AIEDU05_RULES_FILE": str(RULE_FILE)})]
        result = []
        for protocol, tools, replies, _ in exchanges:
            self.assertEqual(len(tools), 6)
            self.assertTrue(all(not reply.is_error for reply in replies))
            result.append({"protocol": protocol,
                           "tools": [tool.model_dump(mode="json", by_alias=True) for tool in tools],
                           "calls": [{"name": name, "arguments": args, "result": reply.structured_content}
                                     for (name, args), reply in zip(calls, replies, strict=True)]})
        self.assertEqual(result[0]["tools"], result[1]["tools"])
        before, after = ([call["result"] for call in row["calls"]] for row in result)
        self.assertEqual(before[0]["status"], "not_found")
        self.assertFalse(before[1]["diagnostics"])
        self.assertEqual(after[0]["rule"]["rule_code"], "P901")
        self.assertFalse(after[0]["rule"]["reliable"])
        self.assertEqual([(d["rule"], d["line"]) for d in after[1]["diagnostics"]], [("P901", 2)])
        self.assertFalse(after[2]["diagnostics"])
        self.assertEqual(after[3]["rule"]["rule_code"], "E002")
        evidence = os.getenv("AIEDU05_PATTERN_EVIDENCE")
        if evidence:
            Path(evidence).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
