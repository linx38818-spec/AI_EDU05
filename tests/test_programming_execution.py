"""虚构作业与可信 Docker 边界断言。任何测例均不尝试逃逸。"""

import asyncio
import json
import os
import subprocess
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import Mock, patch

from packages.programming.assignments import JsonAssignmentCatalog, run_tests
from packages.programming.docker_sandbox import (
    JOB_LABEL, MAX_OUTPUT_BYTES, RUN_SLOTS, DockerSandbox, ExecutionResult, SandboxUnavailable,
)
from tests.base import ROOT
from tests.test_programming_readonly_mcp import COURSE, QueryFixture


IMAGE_ID = "sha256:" + "a" * 64
SQUARE = "n = int(input())\nprint(n * n)\n"
DOCKER_TESTS = os.getenv("AIEDU05_RUN_DOCKER_TESTS") == "1"


class TestExecutionUnits(unittest.TestCase):
    def test_default_execution_is_disabled(self):
        with patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(SandboxUnavailable, "尚未启用"):
            DockerSandbox.from_environment()

    def test_docker_configuration_rejects_remote_and_mutable_refs(self):
        for socket, image in (("tcp://mock.invalid", IMAGE_ID), ("/tmp/docker.sock", "python:latest")):
            with self.subTest(socket=socket), self.assertRaises(SandboxUnavailable):
                DockerSandbox("docker", socket, image)

    def test_source_limits_before_subprocess(self):
        sandbox = DockerSandbox("docker", "/tmp/docker.sock", IMAGE_ID)
        with patch.object(sandbox, "_verify_engine") as verify:
            for source, stdin, seconds in (("", "", 3), (" " * 17000, "", 3),
                                            ("x=1", "z" * 4097, 3), ("x=1", "", 9)):
                with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                    sandbox.run(source, stdin, seconds)
            verify.assert_not_called()

    def test_assignment_descriptor_and_adapter_origin(self):
        adapter = JsonAssignmentCatalog()
        self.assertIsNone(adapter.get("demo-missing"))
        with self.assertRaises(ValueError):
            adapter.get("../offline")
        item = adapter.get("demo-square")
        self.assertEqual(item.origin, "synthetic_demo")
        self.assertEqual(len(item.cases), 3)

    def test_saturation_rejects_before_creating_a_container(self):
        sandbox = DockerSandbox("docker", "/tmp/docker.sock", IMAGE_ID)
        with RUN_SLOTS, RUN_SLOTS, self.assertRaisesRegex(SandboxUnavailable, "名额"):
            sandbox.run("print(1)")

    def test_assignment_exposes_only_case_ids_and_verdicts(self):
        item = JsonAssignmentCatalog().get("demo-square")
        executor = Mock()
        executor.run.side_effect = [
            ExecutionResult("ok", 0, "9\n", "", False, 1),
            ExecutionResult("ok", 0, "wrong\n", "private", False, 1),
            ExecutionResult("timeout", None, "", "", False, 1),
        ]
        report = run_tests(executor, item, SQUARE)
        self.assertEqual(report.passed, 1)
        self.assertEqual([case.status for case in report.cases],
                         ["passed", "assertion_failed", "timeout"])
        self.assertEqual([call.args[1] for call in executor.run.call_args_list],
                         ["3\n", "0\n", "-4\n"])
        self.assertNotIn("private", repr(report))

    def test_engine_rejects_disabled_security_and_image_volumes(self):
        sandbox = DockerSandbox("docker", "/tmp/docker.sock", IMAGE_ID)
        good = dict(OSType="linux", MemoryLimit=True, SwapLimit=True, CpuCfsQuota=True,
                    PidsLimit=True, SecurityOptions=["name=seccomp,profile=builtin"])
        restricted = {**good, "SecurityOptions": ["name=seccomp,profile=unconfined"]}
        image = {"Volumes": {"/data": {}}, "Labels": {"org.aiedu05.sandbox": "1"}}
        reply = lambda value: subprocess.CompletedProcess([], 0, json.dumps(value).encode(), b"")
        with patch.object(sandbox, "_control", return_value=reply(restricted)):
            with self.assertRaisesRegex(SandboxUnavailable, "资源控制"):
                sandbox._verify_engine()
        with patch.object(sandbox, "_control", side_effect=[reply(good), reply(image)]):
            with self.assertRaisesRegex(SandboxUnavailable, "卷配置"):
                sandbox._verify_engine()

    def test_container_options_are_fixed_and_cleanup_is_confirmed(self):
        sandbox = DockerSandbox("docker", "/tmp/docker.sock", IMAGE_ID)
        reply = subprocess.CompletedProcess([], 0, b"", b"")
        state = subprocess.CompletedProcess(
            [], 0, b'{"Status":"exited","ExitCode":0,"OOMKilled":false,"Error":""}', b"",
        )
        with patch.object(sandbox, "_verify_engine"), \
             patch.object(sandbox, "_control", side_effect=[reply, state, reply]) as docker, \
             patch.object(sandbox, "_attach", return_value=(None, (b"trusted\n", b""))) as attach:
            result = sandbox.run(SQUARE, "3\n")
        arguments, inspect, cleanup = [call.args for call in docker.call_args_list]
        self.assertIn("--read-only", arguments)
        self.assertIn("--cap-drop", arguments)
        self.assertNotIn("--mount", arguments)
        self.assertNotIn(SQUARE, arguments)
        self.assertEqual(json.loads(attach.call_args.args[1]), {"source": SQUARE, "stdin": "3\n"})
        self.assertEqual((inspect[-1], cleanup[-1]), (arguments[2], arguments[2]))
        self.assertEqual(cleanup[:2], ("rm", "--force"))
        self.assertEqual((result.status, result.stdout), ("ok", "trusted\n"))

    def test_cleanup_failure_fails_closed(self):
        sandbox = DockerSandbox("docker", "/tmp/docker.sock", IMAGE_ID)
        ok = subprocess.CompletedProcess([], 0, b"", b"")
        failed = subprocess.CompletedProcess([], 1, b"", b"daemon unavailable")
        with patch.object(sandbox, "_verify_engine"), \
             patch.object(sandbox, "_control", side_effect=[ok, failed]), \
             patch.object(sandbox, "_attach", return_value=("timeout", (b"", b""))):
            with self.assertRaisesRegex(SandboxUnavailable, "清理未确认"):
                sandbox.run(SQUARE)


PROBES = {
    "linux_kernel": "sys.platform == 'linux'",
    "unprivileged_uid": "os.getuid() == 65532 and os.geteuid() == 65532",
    "unprivileged_gid": "os.getgid() == 65532 and os.getegid() == 65532",
    "no_effective_capabilities": "int(status['CapEff'], 16) == 0",
    "no_bounding_capabilities": "int(status['CapBnd'], 16) == 0",
    "no_new_privileges": "status['NoNewPrivs'].strip() == '1'",
    "seccomp_filter_active": "status['Seccomp'].strip() == '2'",
    "only_loopback_interface": "os.listdir('/sys/class/net') == ['lo']",
    "isolated_process_namespace": "os.getpid() == 1",
    "no_ipv4_external_route": "len(Path('/proc/net/route').read_text().splitlines()) == 1",
    "read_only_root": "'ro' in mounts['/']",
    "writable_temporary_storage": "Path('/tmp/benign-probe').write_text('fixture') == 7",
    "tmpfs_noexec": "'noexec' in mounts['/tmp']",
    "tmpfs_nosuid": "'nosuid' in mounts['/tmp']",
    "tmpfs_nodev": "'nodev' in mounts['/tmp']",
    "tmpfs_size_limit": "os.statvfs('/tmp').f_blocks * os.statvfs('/tmp').f_frsize <= 8 * 1024**2",
    "no_docker_socket_mount": "not Path('/var/run/docker.sock').exists()",
    "no_host_credential_environment": "'AIEDU_MCP_AUTH_TOKEN' not in os.environ",
    "memory_cap": "Path('/sys/fs/cgroup/memory.max').read_text().strip() == '67108864'",
    "no_additional_swap": "Path('/sys/fs/cgroup/memory.swap.max').read_text().strip() == '0'",
    "process_cap": "Path('/sys/fs/cgroup/pids.max').read_text().strip() == '16'",
    "cpu_quota": "int(cpu[0]) * 2 == int(cpu[1])",
    "file_descriptor_cap": "resource.getrlimit(resource.RLIMIT_NOFILE) == (64, 64)",
    "no_core_dumps": "resource.getrlimit(resource.RLIMIT_CORE) == (0, 0)",
}
PROBE_SETUP = """\
import os, resource, sys
from pathlib import Path
status = dict(row.split(':', 1) for row in Path('/proc/self/status').read_text().splitlines())
mounts = {row.split()[1]: row.split()[3].split(',') for row in Path('/proc/mounts').read_text().splitlines()}
cpu = Path('/sys/fs/cgroup/cpu.max').read_text().split()
"""


@unittest.skipUnless(DOCKER_TESTS, "真实 Docker 测试需显式配置本机专用守护进程")
class TestActualDocker(unittest.TestCase):
    def setUp(self):
        self.sandbox = DockerSandbox.from_environment()

    def test_24_container_controls_with_separate_real_jobs(self):
        for name, expression in PROBES.items():
            with self.subTest(control=name):
                out = self.sandbox.run(PROBE_SETUP + f"print(bool({expression}))\n", timeout_seconds=5)
                print(f"docker_control {name}: {out.status} {out.stdout.strip()}", flush=True)
                self.assertEqual((out.status, out.stdout), ("ok", "True\n"), out.stderr)

    def test_deadline_stops_sleeping_program(self):
        out = self.sandbox.run("import time\ntime.sleep(10)\n", timeout_seconds=2)
        self.assertEqual(out.status, "timeout")

    def test_output_budget_stops_large_output(self):
        out = self.sandbox.run("print('x' * 50000)\n", timeout_seconds=5)
        self.assertEqual(out.status, "output_limit")
        self.assertTrue(out.output_truncated)
        self.assertLessEqual(len(out.stdout.encode()) + len(out.stderr.encode()), MAX_OUTPUT_BYTES)

    def test_memory_cap_stops_bounded_allocation(self):
        out = self.sandbox.run("value = bytearray(96 * 1024**2)\n", timeout_seconds=5)
        self.assertEqual(out.status, "memory_limit")

    def test_runtime_error_does_not_become_success(self):
        out = self.sandbox.run("raise ValueError('demo only')\n", timeout_seconds=5)
        self.assertEqual(out.status, "runtime_error")
        self.assertIn("demo only", out.stderr)

    def test_parse_failure_and_runtime_syntax_exception_are_distinct(self):
        invalid = self.sandbox.run("if True:\n", timeout_seconds=5)
        thrown = self.sandbox.run("raise SyntaxError('runtime only')\n", timeout_seconds=5)
        self.assertEqual(invalid.status, "syntax_error")
        self.assertEqual(thrown.status, "runtime_error")

    def test_cleanup_after_completion_and_interrupt(self):
        self.sandbox.run("print(42)\n", timeout_seconds=5)
        self.sandbox.run("import time\ntime.sleep(10)\n", timeout_seconds=2)
        response = self.sandbox._control("ps", "--all", "--quiet", "--filter", f"label={JOB_LABEL}")
        self.assertEqual(response.returncode, 0)
        self.assertEqual(response.stdout.strip(), b"")

    def test_fictional_assignment_reference_and_wrong_submission(self):
        ref = ROOT / "data/fixtures/programming/demo-square.reference.py"
        item = JsonAssignmentCatalog().get("demo-square")
        correct = run_tests(self.sandbox, item, ref.read_text(encoding="utf-8"))
        incorrect = run_tests(self.sandbox, item, "print(int(input()))\n")
        self.assertEqual((correct.passed, correct.total), (3, 3))
        self.assertEqual([c.status for c in incorrect.cases],
                         ["assertion_failed", "passed", "assertion_failed"])


@unittest.skipUnless(find_spec("mcp"), "未安装 MCP SDK")
class TestExecutionMCP(QueryFixture):
    def test_six_schema_discovery_and_execution_fail_closed(self):
        _, tools, results, stderr = asyncio.run(self.exchange([
            ("run_python_sandbox", {"source": "print(1)"}),
            ("run_assignment_tests", {"assignment_id": "demo-square", "source": SQUARE}),
            ("run_assignment_tests", {"assignment_id": "demo-missing", "source": SQUARE}),
        ], extra_env={"AIEDU05_DOCKER_ENABLED": "0"}))
        self.assertEqual(len(tools), 6)
        self.assertTrue(all(tool.input_schema and tool.output_schema for tool in tools))
        self.assertTrue(all(result.is_error for result in results))
        self.assertIn("尚未启用", results[0].content[0].text)
        self.assertIn("找不到", results[2].content[0].text)
        self.assertNotIn("Traceback", stderr)

    @unittest.skipUnless(DOCKER_TESTS, "需要真实 Docker")
    def test_all_six_mcp_tools_call_real_server_and_execution_backend(self):
        from jsonschema import validate

        env = {key: os.environ[key] for key in (
            "PATH", "AIEDU05_DOCKER_ENABLED", "AIEDU05_DOCKER_SOCKET", "AIEDU05_DOCKER_IMAGE",
        )}
        calls = [
            ("analyze_python_code", {"source": SQUARE}),
            ("query_error_patterns", {"rule_code": "E002"}),
            ("query_student_state", {"student_id": self.student, "kp_code": "A"}),
            ("search_course_materials", {"course_code": COURSE, "query": "反向传播", "limit": 1}),
            ("run_python_sandbox", {"source": SQUARE, "stdin": "9\n", "timeout_seconds": 5}),
            ("run_assignment_tests", {"assignment_id": "demo-square", "source": SQUARE}),
        ]
        before = list(self.db.conn().iterdump())
        protocol, tools, results, _ = asyncio.run(self.exchange(calls, extra_env=env))
        self.assertEqual(len(tools), 6)
        schemas = {tool.name: tool for tool in tools}
        for (name, arguments), result in zip(calls, results):
            self.assertFalse(result.is_error, result.content)
            validate(arguments, schemas[name].input_schema)
            validate(result.structured_content, schemas[name].output_schema)
        self.assertEqual(results[4].structured_content["stdout"], "81\n")
        self.assertEqual(results[5].structured_content["passed"], 3)
        self.assertEqual(list(self.db.conn().iterdump()), before)
        evidence = os.getenv("AIEDU05_DOCKER_EVIDENCE")
        if evidence:
            Path(evidence).write_text(json.dumps({
                "protocol_version": protocol,
                "tools": [t.model_dump(mode="json", by_alias=True) for t in tools],
                "calls": [
                    {"tool": name, "arguments": args, "response": result.model_dump(mode="json", by_alias=True)}
                    for (name, args), result in zip(calls, results)
                ],
            }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
