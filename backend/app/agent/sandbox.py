"""Isolated Docker Python sandbox for safe code & CSV/Excel data analysis."""

from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SandboxResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False


def run_python_sandbox(
    code: str,
    *,
    data_files: dict[str, bytes] | None = None,
    image: str = "python:3.11-slim",
    timeout_sec: int = 15,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> SandboxResult:
    """Execute Python code in a network-disabled, resource-capped Docker container."""
    if not code.strip():
        return SandboxResult(exit_code=1, stdout="", stderr="empty code")

    with tempfile.TemporaryDirectory(prefix="wk_sandbox_") as tmpdir:
        work = Path(tmpdir)
        script_path = work / "main.py"
        script_path.write_text(code, encoding="utf-8")

        for rel_name, payload in (data_files or {}).items():
            safe_name = Path(rel_name).name
            if not safe_name or safe_name in {".", "..", "main.py"}:
                continue
            (work / safe_name).write_bytes(payload)

        cmd = [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "--memory=512m",
            "--cpus=1",
            "--pids-limit=64",
            "--read-only",
            "-v",
            f"{work}:/workspace:ro",
            "-w",
            "/workspace",
            image,
            "python",
            "/workspace/main.py",
        ]
        exec_fn = runner or subprocess.run
        try:
            proc = exec_fn(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
            return SandboxResult(
                exit_code=proc.returncode,
                stdout=proc.stdout,
                stderr=proc.stderr,
                timed_out=False,
            )
        except subprocess.TimeoutExpired as exc:
            return SandboxResult(
                exit_code=124,
                stdout=str(exc.stdout or ""),
                stderr="sandbox execution timed out",
                timed_out=True,
            )
