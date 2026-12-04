"""编排 Python 步骤执行器（P2-2 / P8）。

约定：
- 可用变量：`input`、`steps`、`prev`，通过给 `result` 赋值产出输出。
- 只允许管理员编写的可信代码；子进程隔离用于超时和输出限制，不是安全沙箱。
- 子进程通过 stdin/stdout 传输一个 JSON 请求/响应，避免依赖 fork 状态。
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from typing import Any

DEFAULT_TIMEOUT_S = 30.0
DEFAULT_MAX_OUTPUT_BYTES = 1_000_000


class PythonStepError(RuntimeError):
    """Python 步骤执行失败或超过资源限制。"""


def _execute_in_process(payload: dict[str, Any]) -> dict[str, Any]:
    code = payload["code"]
    context = payload["context"]
    scope: dict[str, Any] = {
        "input": context.get("input") or {},
        "steps": {
            str(key): (value or {}).get("output")
            for key, value in (context.get("steps") or {}).items()
        },
        "prev": context.get("prev_output") or {},
        "result": None,
    }
    import contextlib
    import io

    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        exec(compile(code, "<workflow_python_step>", "exec"), {"__builtins__": __builtins__}, scope)
    raw = scope.get("result")
    result = dict(raw) if isinstance(raw, dict) else {"result": raw}
    if stdout.getvalue():
        result.setdefault("stdout", stdout.getvalue()[-2000:])
    # 必须可 JSON 序列化；不能把连接、模块等不可恢复对象写入步骤记录。
    encoded = json.dumps(result, ensure_ascii=False).encode("utf-8")
    max_bytes = int(payload.get("max_output_bytes") or DEFAULT_MAX_OUTPUT_BYTES)
    if len(encoded) > max_bytes:
        raise PythonStepError(f"Python 步骤输出超过 {max_bytes} 字节限制")
    return result


def _child_main() -> int:
    try:
        payload = json.loads(sys.stdin.read())
        result = _execute_in_process(payload)
        response = {"ok": True, "result": result}
    except BaseException as exc:  # noqa: BLE001 - 异常需传回父进程
        response = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    sys.stdout.write(json.dumps(response, ensure_ascii=False))
    return 0


def _run_subprocess_sync(
    code: str, context: dict[str, Any], timeout_s: float, max_output_bytes: int
) -> dict[str, Any]:
    payload = json.dumps(
        {"code": code, "context": context, "max_output_bytes": max_output_bytes},
        ensure_ascii=False,
    )
    from app.config import BACKEND_ROOT

    env = os.environ.copy()
    # 防止子进程意外启动服务或继承交互终端；不宣称限制了文件/网络访问。
    env["AURAFLOW_PYTHON_STEP_CHILD"] = "1"
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "app.services.python_step", "--child"],
            input=payload,
            capture_output=True,
            text=True,
            timeout=max(timeout_s, 0.01),
            cwd=BACKEND_ROOT,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise PythonStepError(f"Python 步骤执行超过 {timeout_s:g}s，已终止子进程") from exc
    except OSError as exc:
        raise PythonStepError(f"无法启动 Python 步骤子进程: {exc}") from exc

    if len(completed.stdout.encode("utf-8", errors="replace")) > max_output_bytes * 2:
        raise PythonStepError("Python 步骤标准输出超过限制")
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout)[-2000:]
        raise PythonStepError(f"Python 步骤进程异常退出({completed.returncode}): {detail}")
    try:
        response = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise PythonStepError("Python 步骤未返回有效 JSON（可能向 stdout 写入了额外内容）") from exc
    if not response.get("ok"):
        raise PythonStepError(str(response.get("error") or "Python 步骤执行失败"))
    result = response.get("result")
    if not isinstance(result, dict):
        raise PythonStepError("Python 步骤结果必须是对象")
    return result


async def execute_python_step(
    code: str,
    context: dict[str, Any],
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
) -> dict[str, Any]:
    """在独立子进程中执行，超时杀死整个子进程；调用方使用 asyncio 等待。"""
    return await asyncio.to_thread(
        _run_subprocess_sync, code, context, timeout_s, max_output_bytes
    )


if __name__ == "__main__":
    if "--child" in sys.argv:
        raise SystemExit(_child_main())
    raise SystemExit("该模块仅由 AuraFlow Orchestrator 以 --child 方式启动")
