"""隔离 Docker Python 沙箱执行器（受 settings.sandbox_enabled 控制）。"""

from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

_MAX_CODE_CHARS = 16384
_MAX_OUTPUT_CHARS = 4000


@dataclass(frozen=True)
class SandboxResult:
    """沙箱执行结果契约。"""

    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False
    truncated: bool = False


def _clip_output(text: str, limit: int = _MAX_OUTPUT_CHARS) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit] + "\n...[输出已截断]", True


def run_python_sandbox(
    code: str,
    *,
    image: str = "python:3.11-slim",
    timeout_sec: int = 15,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> SandboxResult:
    """在禁用网络、只读根目录、丢弃内核特权的 Docker 容器中执行 Python 代码。"""
    clean_code = code.strip()
    if not clean_code:
        return SandboxResult(exit_code=1, stdout="", stderr="代码不能为空")
    if len(clean_code) > _MAX_CODE_CHARS:
        return SandboxResult(exit_code=1, stdout="", stderr="代码长度超出沙箱限制")

    clamped_timeout = max(1, min(int(timeout_sec), 60))
    safe_image = image.strip() or "python:3.11-slim"

    with tempfile.TemporaryDirectory(prefix="wk_agent_sandbox_") as tmpdir:
        work = Path(tmpdir)
        script_path = work / "main.py"
        script_path.write_text(clean_code, encoding="utf-8")

        cmd = [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "--memory=512m",
            "--cpus=1",
            "--pids-limit=64",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "-v",
            f"{work}:/workspace:ro",
            "-w",
            "/workspace",
            safe_image,
            "python",
            "-I",
            "/workspace/main.py",
        ]
        exec_fn = runner or subprocess.run
        try:
            proc = exec_fn(
                cmd,
                capture_output=True,
                text=True,
                timeout=clamped_timeout,
                check=False,
            )
            stdout, out_trunc = _clip_output(str(proc.stdout or ""))
            stderr, err_trunc = _clip_output(str(proc.stderr or ""))
            return SandboxResult(
                exit_code=int(proc.returncode),
                stdout=stdout,
                stderr=stderr,
                timed_out=False,
                truncated=out_trunc or err_trunc,
            )
        except subprocess.TimeoutExpired as exc:
            stdout, _ = _clip_output(str(exc.stdout or ""))
            return SandboxResult(
                exit_code=124,
                stdout=stdout,
                stderr="沙箱执行超时",
                timed_out=True,
                truncated=False,
            )
        except OSError:
            return SandboxResult(
                exit_code=-1,
                stdout="",
                stderr="沙箱容器运行时不可用",
                timed_out=False,
                truncated=False,
            )
