"""开发题库及可审阅的验证配方。正式题库可实现同一接口。"""

import re
from dataclasses import dataclass
from typing import Protocol

from packages.programming.assignments import Assignment, JsonAssignmentCatalog
from packages.programming.docker_sandbox import MAX_SOURCE


DEVELOPMENT_ORIGIN = "synthetic_development"


@dataclass(frozen=True)
class Verification:
    id: str
    line: int
    before: str
    after: str
    requires_rule: str | None
    hints: tuple[str, str, str]
    diagnosis_type: str | None = None

    def __post_init__(self):
        if (not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", self.id)
                or type(self.line) is not int or self.line < 1 or self.before == self.after
                or any(not line.strip() or len(line.splitlines()) != 1
                       or line != line.rstrip() for line in (self.before, self.after))
                or (self.requires_rule is not None
                    and not re.fullmatch(r"[A-Z][0-9]{3}", self.requires_rule))
                or self.diagnosis_type not in (None, "syntax", "runtime", "logic", "boundary",
                                                "function_parameter", "data_structure", "other")
                or len(self.hints) != 3
                or any(not isinstance(hint, str) or not 1 <= len(hint.strip()) <= 200
                       for hint in self.hints)):
            raise ValueError("验证配方配置无效。")

    def apply(self, source: str) -> str | None:
        lines = source.splitlines(keepends=True)
        if len(lines) < self.line:
            return None
        current = lines[self.line - 1]
        if current.rstrip("\r\n") != self.before:
            return None
        lines[self.line - 1] = self.after + current[len(self.before):]
        return "".join(lines)


@dataclass(frozen=True)
class DevelopmentQuestion:
    assignment: Assignment
    title: str
    statement: str
    input_spec: str
    output_spec: str
    knowledge_points: tuple[str, ...]
    reference: str
    incorrect: str
    error_type: str
    root_cause: str
    verification_method: str
    verification: Verification | None
    solution_cues: tuple[tuple[str, ...], ...] = ()


class QuestionBank(Protocol):
    def get(self, assignment_id: str) -> DevelopmentQuestion | None: ...


class JsonQuestionBank:
    def __init__(self, catalog: JsonAssignmentCatalog | None = None):
        self.catalog = catalog if catalog is not None else JsonAssignmentCatalog()

    def get(self, assignment_id: str) -> DevelopmentQuestion | None:
        item = self.catalog.read_record(assignment_id)
        if item is None or item.get("origin") != DEVELOPMENT_ORIGIN:
            return None
        assignment = self.catalog.decode(assignment_id, item)
        case_ids = {case.id for case in assignment.cases}
        if not {"normal", "boundary"} <= case_ids:
            raise ValueError("开发题缺少正常或边界用例。")
        text_fields = ("title", "statement", "input_spec", "output_spec", "reference", "incorrect",
                       "error_type", "root_cause", "verification_method")
        fields = {field: item[field] for field in text_fields}
        if any(not isinstance(value, str) or not value.strip() or len(value) > MAX_SOURCE
               for value in fields.values()) or fields["reference"] == fields["incorrect"]:
            raise ValueError("开发题内容配置无效。")
        codes = item["knowledge_points"]
        if not isinstance(codes, list) or not codes or any(
            not isinstance(code, str) or not re.fullmatch(r"PY-[0-9]{2}-[0-9]{2}", code)
            for code in codes
        ):
            raise ValueError("开发题知识点配置无效。")
        raw = item.get("verification")
        verification = None if raw is None else Verification(**{**raw, "hints": tuple(raw["hints"])})
        cues = item.get("solution_cues", [])
        if (not isinstance(cues, list) or len(cues) > 8 or any(
            not isinstance(cue, list) or not 2 <= len(cue) <= 8
            or any(not isinstance(phrase, str) or not 2 <= len(phrase.strip()) <= 60 for phrase in cue)
            for cue in cues
        )):
            raise ValueError("答案泄露规则配置无效。")
        return DevelopmentQuestion(assignment, **fields, knowledge_points=tuple(codes),
                                   verification=verification,
                                   solution_cues=tuple(tuple(cue) for cue in cues))

    def ids(self) -> list[str]:
        return [path.stem for path in sorted(self.catalog.directory.glob("*.json"))
                if self.get(path.stem) is not None]
