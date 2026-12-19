"""连接独立 stdio 进程，为同步辅导状态机提供受限工具接口。"""

import asyncio
from contextlib import contextmanager
import os
import sys

from packages.core.config import ROOT
from packages.programming.assignments import AssignmentResult, CaseResult
from packages.programming.docker_sandbox import ExecutionResult, SandboxUnavailable
from packages.programming.static_analysis import StaticAnalysisResult, StaticDiagnostic


class WorkbenchMCP:
    def __init__(self, client, portal):
        self.client = client
        self.portal = portal

    async def _request(self, name, arguments):
        async with asyncio.timeout(40):
            result = await self.client.call_tool(name, arguments)
        if result.is_error or not isinstance(result.structured_content, dict):
            raise SandboxUnavailable("MCP 工具未返回可用结果。")
        return result.structured_content

    def _call(self, name, arguments):
        from mcp.shared.exceptions import MCPError

        try:
            return self.portal.call(self._request, name, arguments)
        except (MCPError, TimeoutError, RuntimeError, OSError, ValueError, ExceptionGroup):
            raise SandboxUnavailable("MCP 工具暂时不可用。") from None

    def analyze(self, source):
        result = self._call("analyze_python_code", {"source": source})
        return StaticAnalysisResult(**{
            **result, "diagnostics": [StaticDiagnostic(**row) for row in result["diagnostics"]],
        })

    def run(self, source, stdin="", timeout_seconds=3):
        return ExecutionResult(**self._call("run_python_sandbox", {
            "source": source, "stdin": stdin, "timeout_seconds": timeout_seconds,
        }))

    def grade(self, assignment, source):
        result = self._call("run_assignment_tests", {"assignment_id": assignment.id, "source": source})
        cases = [CaseResult(**row) for row in result["cases"]]
        if (result["assignment_id"] != assignment.id or result["origin"] != assignment.origin
                or [row.case_id for row in cases] != [row.id for row in assignment.cases]
                or len(cases) != result["total"]
                or sum(row.status == "passed" for row in cases) != result["passed"]):
            raise SandboxUnavailable("MCP 单测结果与作业契约不一致。")
        return AssignmentResult(**{**result, "cases": cases})


@contextmanager
def open_mcp():
    from anyio.from_thread import start_blocking_portal
    from mcp import Client, StdioServerParameters
    from mcp.shared.exceptions import MCPError

    env = {key: os.environ[key] for key in (
        "PATH", "AIEDU05_DOCKER_ENABLED", "AIEDU05_DOCKER_SOCKET",
        "AIEDU05_DOCKER_IMAGE", "AIEDU05_RULES_FILE", "COVERAGE_PROCESS_START",
    ) if key in os.environ}
    server = StdioServerParameters(command=sys.executable, args=["-m", "apps.mcp.server"],
                                   cwd=ROOT, env=env)
    try:
        with start_blocking_portal() as portal:
            with portal.wrap_async_context_manager(Client(server, read_timeout_seconds=40)) as client:
                yield WorkbenchMCP(client, portal)
    except MCPError:
        raise SandboxUnavailable("MCP 会话暂时不可用。") from None
