"""通过 stdio 发布六类编程辅导工具。"""

from os import getenv
from pathlib import Path
from typing import Annotated

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError

from packages.programming.assignments import AssignmentResult, JsonAssignmentCatalog, run_tests
from packages.programming.course_search import CourseSearchResult, search_local_materials
from packages.programming.docker_sandbox import (
    MAX_SOURCE, MAX_STDIN, DockerSandbox, ExecutionResult, SandboxUnavailable,
)
from packages.programming.error_patterns import ErrorPatternResult, query_patterns, query_rule
from packages.programming.static_analysis import (
    MAX_SOURCE_CHARS,
    StaticAnalysisInputError,
    StaticAnalysisResult,
    analyze_source,
)
from packages.programming.static_rules import RuleRegistry
from packages.programming.student_state import StudentStateResult, query_mastery

from . import access


class ProgrammingServer(MCPServer):
    async def call_tool(self, name, arguments, context=None):
        try:
            return await super().call_tool(name, arguments, context)
        except UnexpectedToolError:
            # SDK 默认在 stderr 记录完整异常。这里只返回固定消息。
            raise ToolError("工具暂时不可用。") from None
        except ToolError as exc:
            if isinstance(exc.__cause__, ValidationError):
                # 保留契约信息，去掉 SDK 默认回显的提交值。
                limit = f"源码最多允许 {MAX_SOURCE_CHARS} 个字符。" if name == "analyze_python_code" else ""
                raise ToolError(f"参数不符合工具 Schema。{limit}") from None
            raise


server = ProgrammingServer("AI_EDU05")
registry = None
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
Code = Annotated[str, Field(strict=True, max_length=32, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")]
RuleCode = Annotated[str, Field(strict=True, pattern=r"^[A-Z][0-9]{3}$", max_length=4)]
Limit = Annotated[int, Field(strict=True, ge=1, le=20)]
StudentId = Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]


@server.tool(annotations=READ_ONLY)
def analyze_python_code(
    source: Annotated[str, Field(strict=True, min_length=1, max_length=MAX_SOURCE_CHARS)],
) -> StaticAnalysisResult:
    """使用 AI_EDU 已有规则静态分析 Python 源码。源码只作为文本，不执行。"""
    try:
        return analyze_source(source, registry)
    except StaticAnalysisInputError as exc:
        raise ToolError(str(exc)) from None


@server.tool(annotations=READ_ONLY)
def query_error_patterns(
    rule_code: RuleCode | None = None, kp_code: Code | None = None, limit: Limit = 5,
) -> ErrorPatternResult:
    """按静态规则编号查询规则目录，或按知识点查询教师确认的全库模式。"""
    if (rule_code is None) == (kp_code is None):
        raise ToolError("请提供 rule_code 或 kp_code 中的一项。")
    if rule_code is not None:
        return query_rule(rule_code, registry)
    try:
        access.require_global_teacher(access.require_principal())
        kp = access.authorized_kp(kp_code)
        if kp is None:
            return ErrorPatternResult("not_found", None, kp_code, [], 0)
        return query_patterns(kp.id, kp.code, kp.course_id, limit)
    except access.QueryAccessError as exc:
        raise ToolError(str(exc)) from None


@server.tool(annotations=READ_ONLY)
def query_student_state(student_id: StudentId, kp_code: Code) -> StudentStateResult:
    """读取已获授权学生的单个知识点掌握度、置信度和证据数。"""
    try:
        access.require_student(access.require_principal(), student_id)
        kp = access.authorized_kp(kp_code)
        if kp is None:
            return StudentStateResult("knowledge_point_not_found", kp_code, None, None, 0,
                                      "知识点不存在。")
        return query_mastery(student_id, kp.id, kp.code)
    except access.QueryAccessError as exc:
        raise ToolError(str(exc)) from None


@server.tool(annotations=READ_ONLY)
def search_course_materials(
    course_code: Code, query: Annotated[str, Field(strict=True, min_length=1, max_length=200)],
    limit: Limit = 5,
) -> CourseSearchResult:
    """离线检索获准课程的仓库讲义，返回原文片段、知识点标签及来源。"""
    if not query.strip():
        raise ToolError("检索词不能为空或全是空白。")
    try:
        access.require_course(course_code)
        return search_local_materials(course_code, query, limit)
    except access.QueryAccessError as exc:
        raise ToolError(str(exc)) from None


ExecutionSource = Annotated[str, Field(strict=True, min_length=1, max_length=MAX_SOURCE)]
EXECUTION = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)


@server.tool(annotations=EXECUTION)
def run_python_sandbox(
    source: ExecutionSource,
    stdin: Annotated[str, Field(strict=True, max_length=MAX_STDIN)] = "",
    timeout_seconds: Annotated[int, Field(strict=True, ge=1, le=5)] = 3,
) -> ExecutionResult:
    """在独立 Docker 容器中执行 Python，返回受限输出和运行状态。"""
    try:
        return DockerSandbox.from_environment().run(source, stdin, timeout_seconds)
    except (SandboxUnavailable, ValueError) as exc:
        raise ToolError(str(exc)) from None


@server.tool(annotations=EXECUTION)
def run_assignment_tests(
    assignment_id: Annotated[str, Field(strict=True, max_length=40, pattern=r"^[a-z0-9][a-z0-9-]*$")],
    source: ExecutionSource,
    budget_ms: Annotated[int, Field(strict=True, ge=250, le=4000)] | None = None,
) -> AssignmentResult:
    """逐用例在 Docker 中测试提交，仅返回用例编号与判定状态。"""
    directory = getenv("AIEDU05_ASSIGNMENTS_DIR")
    catalog = JsonAssignmentCatalog(Path(directory)) if directory else JsonAssignmentCatalog()
    assignment = catalog.get(assignment_id)
    if assignment is None:
        raise ToolError("找不到该作业。")
    try:
        # Structured traces require a host-enabled study scope and a teaching identity.
        trace_course=getenv("AIEDU_MCP_RUNTIME_COURSE","")
        allow_trace=False
        if directory and trace_course:
            try:
                access.require_course(trace_course)
                access.require_principal()
            except access.QueryAccessError:
                pass
            else:
                allow_trace=True
        return run_tests(DockerSandbox.from_environment(), assignment, source,
                         include_runtime_trace=allow_trace,budget_ms=budget_ms)
    except (SandboxUnavailable, ValueError) as exc:
        raise ToolError(str(exc)) from None


if __name__ == "__main__":
    rules_file = getenv("AIEDU05_RULES_FILE")
    if rules_file:
        try:
            registry = RuleRegistry.from_file(Path(rules_file))
        except (OSError, TypeError, ValueError, SyntaxError, RecursionError):
            raise SystemExit("编程静态规则登记配置无效。") from None
    access.configure_database()
    server.run(transport="stdio")
