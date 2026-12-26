"""独立题库适配与容器作业测试。期望值只在宿主比较。"""

import json
import re
from time import monotonic
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from packages.core.config import ROOT
from packages.programming.docker_sandbox import MAX_STDIN, ExecutionResult
from packages.programming.runtime_evidence import runtime_trace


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
    def run(self, source: str, stdin: str = "", timeout_seconds: int = 3, *,
            deadline: float | None = None) -> ExecutionResult: ...


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    status: str
    exception_hint: str | None = None
    trigger_line: int | None = None
    runtime_trace: dict[str, str | list[int] | list[str]] | None = None


EXCEPTIONS = {"TypeError","ValueError","IndexError","KeyError","ZeroDivisionError","NameError",
              "AttributeError","UnboundLocalError","RecursionError","OverflowError","AssertionError",
              "StopIteration","EOFError","SyntaxError","IndentationError","TabError","MemoryError"}


def trace_hint(result):
    """Untrusted stderr is a clue only. Never copy exception text, source lines or test I/O."""
    if result.status not in ("runtime_error","syntax_error"):
        return None,None
    lines = result.stderr.strip().splitlines()
    kind = lines[-1].split(":",1)[0] if lines else ""
    if kind not in EXCEPTIONS:
        return None,None
    locations = re.findall(r'File "submission[.]py", line ([1-9][0-9]{0,2})\b', result.stderr)
    return kind, (int(locations[-1]) if locations and int(locations[-1])<=400 else None)


@dataclass(frozen=True)
class AssignmentResult:
    assignment_id: str
    origin: str
    passed: int
    total: int
    cases: list[CaseResult]
    evidence_count: int
    confidence: None = None


def run_tests(executor: Executor, assignment: Assignment, source: str, *,
              include_runtime_trace: bool = False, budget_ms: int | None = None) -> AssignmentResult:
    if budget_ms is not None and (type(budget_ms) is not int or not 250 <= budget_ms <= 4000):
        raise ValueError("复验时间额度须在 250 至 4000 毫秒内。")
    finish = None if budget_ms is None else monotonic() + budget_ms / 1000
    cases = []
    stopped = False
    for case in assignment.cases:
        if finish is not None and (stopped or finish - monotonic() < .18):
            cases.append(CaseResult(case.id,"not_run_budget"))
            continue
        if finish is None:
            result = executor.run(source, case.stdin)
        else:
            case_finish = min(finish, monotonic()+1.55)
            result = executor.run(source,case.stdin,deadline=case_finish)
        status = result.status
        if finish is not None and status in {"timeout","memory_limit","output_limit","budget_exhausted"}:
            stopped = True
        if status == "ok":
            status = "passed" if result.stdout == case.stdout else "assertion_failed"
        trace = runtime_trace(result.stderr,source) if include_runtime_trace and status=="runtime_error" else None
        cases.append(CaseResult(case.id, status, *trace_hint(result), runtime_trace=trace))
    passed = sum(case.status == "passed" for case in cases)
    observed = sum(case.status!="not_run_budget" for case in cases)
    return AssignmentResult(assignment.id, assignment.origin, passed, len(cases), cases, observed)
