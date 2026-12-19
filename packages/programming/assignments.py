"""独立题库适配与容器作业测试。期望值只在宿主比较。"""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from packages.core.config import ROOT
from packages.programming.docker_sandbox import MAX_STDIN, ExecutionResult


@dataclass(frozen=True)
class AssignmentCase:
    id: str
    stdin: str
    stdout: str


@dataclass(frozen=True)
class Assignment:
    id: str
    origin: str
    cases: tuple[AssignmentCase, ...]


class AssignmentCatalog(Protocol):
    def get(self, assignment_id: str) -> Assignment | None: ...


class JsonAssignmentCatalog:
    def __init__(self, directory: Path = ROOT / "data/fixtures/programming"):
        self.directory = directory

    def read_record(self, assignment_id: str) -> dict | None:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", assignment_id):
            raise ValueError("作业编号无效。")
        try:
            return json.loads((self.directory / f"{assignment_id}.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
    def get(self, assignment_id: str) -> Assignment | None:
        data = self.read_record(assignment_id)
        return None if data is None else self.decode(assignment_id, data)

    @staticmethod
    def decode(assignment_id: str, data: dict) -> Assignment:
        cases = tuple(AssignmentCase(**case) for case in data["cases"])
        if (data["id"] != assignment_id or not 1 <= len(cases) <= 8
                or len({case.id for case in cases}) != len(cases)
                or any(not isinstance(case.stdin, str) or len(case.stdin) > MAX_STDIN
                       or not isinstance(case.stdout, str) for case in cases)):
            raise ValueError("作业配置不符合要求。")
        return Assignment(assignment_id, data["origin"], cases)


class Executor(Protocol):
    def run(self, source: str, stdin: str = "", timeout_seconds: int = 3) -> ExecutionResult: ...


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    status: str


@dataclass(frozen=True)
class AssignmentResult:
    assignment_id: str
    origin: str
    passed: int
    total: int
    cases: list[CaseResult]
    evidence_count: int
    confidence: None = None


def run_tests(executor: Executor, assignment: Assignment, source: str) -> AssignmentResult:
    cases = []
    for case in assignment.cases:
        result = executor.run(source, case.stdin)
        status = result.status
        if status == "ok":
            status = "passed" if result.stdout == case.stdout else "assertion_failed"
        cases.append(CaseResult(case.id, status))
    passed = sum(case.status == "passed" for case in cases)
    return AssignmentResult(assignment.id, assignment.origin, passed, len(cases), cases, len(cases))
