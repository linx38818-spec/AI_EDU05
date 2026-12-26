"""Docker 执行的宿主端控制器。所有源码通过 stdin 进入固定镜像。"""

import ast
import json
import os
import re
import selectors
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from threading import BoundedSemaphore
from typing import Literal
from uuid import uuid4


MAX_SOURCE = 16_384
MAX_STDIN = 4_096
MAX_OUTPUT_BYTES = 16_384
JOB_LABEL = "edu.aiedu05.sandbox=true"
RUN_SLOTS = BoundedSemaphore(2)
EngineStatus = Literal["budget_exhausted", "ok", "syntax_error", "runtime_error", "timeout", "memory_limit", "output_limit"]


class ExecutionBudgetExpired(RuntimeError):
    """A caller may end optional verification without treating a candidate as false."""


class SandboxUnavailable(RuntimeError):
    """执行环境、启动或清理失败。"""


@dataclass(frozen=True)
class ExecutionResult:
    status: EngineStatus
    exit_code: int | None
    stdout: str
    stderr: str
    output_truncated: bool
    evidence_count: int
    confidence: None = None


class DockerSandbox:
    def __init__(self, docker: str, socket_path: str, image_id: str) -> None:
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
            raise SandboxUnavailable("沙箱镜像必须使用已审核的本地镜像 ID。")
        if not Path(socket_path).is_absolute():
            raise SandboxUnavailable("需要指定绝对路径的本地 Docker Unix 套接字。")
        self.command = [docker, "--host", f"unix://{socket_path}"]
        self.image_id = image_id

    @classmethod
    def from_environment(cls) -> "DockerSandbox":
        if os.getenv("AIEDU05_DOCKER_ENABLED") != "1":
            raise SandboxUnavailable("Docker 执行尚未启用。")
        docker = shutil.which("docker")
        if not docker:
            raise SandboxUnavailable("Docker CLI 不可用。")
        return cls(docker, os.getenv("AIEDU05_DOCKER_SOCKET", ""), os.getenv("AIEDU05_DOCKER_IMAGE", ""))

    def _control(self, *args: str, deadline: float | None = None) -> subprocess.CompletedProcess:
        remaining = 10 if deadline is None else min(10, deadline - time.monotonic())
        if remaining <= 0:
            raise ExecutionBudgetExpired
        try:
            return subprocess.run(
                [*self.command, *args], stdin=subprocess.DEVNULL, capture_output=True,
                timeout=remaining, check=False, env={},
            )
        except subprocess.TimeoutExpired:
            if deadline is not None:
                raise ExecutionBudgetExpired from None
            raise SandboxUnavailable("Docker 控制请求未完成。") from None
        except OSError:
            raise SandboxUnavailable("Docker 控制请求未完成。") from None

    def _verify_engine(self, *, deadline: float | None = None) -> None:
        bound = {} if deadline is None else {"deadline":deadline}
        info = self._control("info", "--format", "{{json .}}", **bound)
        if info.returncode:
            raise SandboxUnavailable("Docker 守护进程不可用。")
        data = json.loads(info.stdout)
        required = ("MemoryLimit", "SwapLimit", "CpuCfsQuota", "PidsLimit")
        seccomp = any("name=seccomp" in entry and "profile=unconfined" not in entry
                      for entry in data.get("SecurityOptions") or [])
        if data.get("OSType") != "linux" or not seccomp or not all(data.get(key) for key in required):
            raise SandboxUnavailable("Docker 缺少必需的 Linux 隔离或资源控制。")
        inspected = self._control("image", "inspect", "--format", "{{json .Config}}", self.image_id, **bound)
        if inspected.returncode:
            raise SandboxUnavailable("未找到配置的沙箱镜像。")
        config = json.loads(inspected.stdout)
        if config.get("Volumes") or (config.get("Labels") or {}).get("org.aiedu05.sandbox") != "1":
            raise SandboxUnavailable("沙箱镜像来源或卷配置不符合要求。")

    def _create_args(self, name: str) -> list[str]:
        return [
            "create", "--name", name, "--label", JOB_LABEL, "--pull", "never",
            "--interactive", "--network", "none", "--ipc", "none", "--cgroupns", "private",
            "--read-only", "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=8m,mode=1777",
            "--user", "65532:65532", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges=true", "--memory", "64m",
            "--memory-swap", "64m", "--cpus", "0.5", "--pids-limit", "16",
            "--ulimit", "nofile=64:64", "--ulimit", "core=0:0", "--log-driver", "none",
            "--workdir", "/tmp", "--entrypoint", "/usr/local/bin/python",
            self.image_id, "-I", "-B", "-u", "/opt/aiedu/runner.py",
        ]

    def run(self, source: str, stdin: str = "", timeout_seconds: int = 3, *,
            deadline: float | None = None) -> ExecutionResult:
        if not source.strip() or len(source) > MAX_SOURCE or len(stdin) > MAX_STDIN:
            raise ValueError("源码为空或输入超出限制。")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 5:
            raise ValueError("运行时限须为 1–5 秒的整数。")
        if not RUN_SLOTS.acquire(blocking=False):
            raise SandboxUnavailable("沙箱运行名额已满，请稍后重试。")
        try:
            return self._run_container(source, stdin, timeout_seconds, deadline=deadline)
        except ExecutionBudgetExpired:
            return ExecutionResult("budget_exhausted", None, "", "", False, 0)
        finally:
            RUN_SLOTS.release()

    def _run_container(self, source: str, stdin: str, timeout_seconds: int, *,
                       deadline: float | None = None) -> ExecutionResult:
        bound = {} if deadline is None else {"deadline":deadline}
        self._verify_engine(**bound)
        name = f"aiedu05-{uuid4().hex}"
        payload = (json.dumps({"source": source, "stdin": stdin}) + "\n").encode("ascii")
        try:
            result = self._control(*self._create_args(name), **bound)
            if result.returncode:
                raise SandboxUnavailable("无法启动受限容器。请检查镜像与 Docker 配置。")
            duration = timeout_seconds if deadline is None else min(timeout_seconds, deadline-time.monotonic())
            if duration <= 0:
                raise ExecutionBudgetExpired
            interrupted, output = self._attach(name, payload, duration)
            stdout, stderr = (value.decode("utf-8", errors="replace") for value in output)
            if interrupted:
                return ExecutionResult(interrupted, None, stdout, stderr,
                                       interrupted == "output_limit", 1)
            state = self._control("inspect", "--format", "{{json .State}}", name, **bound)
            if state.returncode:
                raise SandboxUnavailable("无法核对容器结果。")
            data = json.loads(state.stdout)
            if data.get("Status") != "exited" or data.get("Error"):
                raise SandboxUnavailable("容器未进入可验证的退出状态。")
            exit_code = data["ExitCode"]
            status = "memory_limit" if data["OOMKilled"] else ("ok" if exit_code == 0 else "runtime_error")
            if status == "runtime_error":
                try:
                    # Parse text only. The pinned container remains the sole executor.
                    ast.parse(source, feature_version=(3, 11))
                except SyntaxError:
                    status = "syntax_error"
                except (ValueError, RecursionError):
                    pass
            return ExecutionResult(status, exit_code, stdout, stderr, False, 1)
        finally:
            # Cleanup is mandatory even after the diagnostic budget has elapsed.
            removed = self._control("rm", "--force", name)
            if removed.returncode and b"No such container" not in removed.stderr:
                raise SandboxUnavailable("容器清理未确认，请检查沙箱运行环境。")

    def _attach(
        self, name: str, payload: bytes, timeout_seconds: float,
    ) -> tuple[Literal["timeout", "output_limit"] | None, tuple[bytes, bytes]]:
        # 输入文件只在宿主用于向 Docker CLI 喂 stdin，不挂载进容器。
        with tempfile.TemporaryFile() as source:
            source.write(payload)
            source.seek(0)
            with subprocess.Popen(
                [*self.command, "start", "--attach", "--interactive", name], stdin=source,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={},
            ) as child:
                try:
                    return self._bounded_output(child, timeout_seconds)
                finally:
                    if child.poll() is None:
                        child.kill()

    @staticmethod
    def _bounded_output(child, timeout_seconds):
        buffers = (bytearray(), bytearray())
        available = MAX_OUTPUT_BYTES
        deadline = time.monotonic() + timeout_seconds
        reason = None
        with selectors.DefaultSelector() as selector:
            selector.register(child.stdout, selectors.EVENT_READ, 0)
            selector.register(child.stderr, selectors.EVENT_READ, 1)
            while selector.get_map() and reason is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    reason = "timeout"
                    break
                for key, _ in selector.select(remaining):
                    block = os.read(key.fd, min(4096, available + 1))
                    if not block:
                        selector.unregister(key.fd)
                        continue
                    buffers[key.data].extend(block[:available])
                    if len(block) > available:
                        reason = "output_limit"
                        break
                    available -= len(block)
            if reason is None:
                try:
                    child.wait(timeout=max(0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    reason = "timeout"
        return reason, tuple(bytes(buffer) for buffer in buffers)
