"""Async subprocess execution with bounded, cancellation-safe cleanup."""

from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import Mapping, Sequence


DEFAULT_TERMINATE_GRACE_S = 5.0


class ProcessTimeoutError(TimeoutError):
    """Raised after a subprocess exceeds its timeout and has been reaped."""

    def __init__(
        self,
        argv: Sequence[str | os.PathLike[str]],
        timeout_s: float,
        returncode: int,
    ) -> None:
        self.argv = tuple(os.fspath(arg) for arg in argv)
        self.timeout_s = timeout_s
        self.returncode = returncode
        super().__init__(f"process exceeded {timeout_s:.3g}s timeout: {self.argv!r}")


async def run_process(
    argv: Sequence[str | os.PathLike[str]],
    timeout_s: float,
    *,
    cwd: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    terminate_grace_s: float = DEFAULT_TERMINATE_GRACE_S,
) -> int:
    """Run ``argv`` without a shell and return its exit code.

    A timed-out or cancelled process is terminated and reaped before this
    function raises. If it does not exit during the grace period, it is killed.
    """
    if not argv:
        raise ValueError("argv must not be empty")
    if timeout_s <= 0:
        raise ValueError("timeout_s must be greater than zero")
    if terminate_grace_s < 0:
        raise ValueError("terminate_grace_s must not be negative")

    normalized_argv = tuple(os.fspath(arg) for arg in argv)
    process = await asyncio.create_subprocess_exec(
        *normalized_argv,
        cwd=os.fspath(cwd) if cwd is not None else None,
        env=dict(env) if env is not None else None,
        start_new_session=True,
    )

    try:
        return await asyncio.wait_for(process.wait(), timeout=timeout_s)
    except asyncio.TimeoutError as exc:
        await _cleanup_process(process, terminate_grace_s)
        assert process.returncode is not None
        raise ProcessTimeoutError(argv, timeout_s, process.returncode) from exc
    except asyncio.CancelledError:
        await _cleanup_after_cancellation(process, terminate_grace_s)
        raise


async def _cleanup_process(
    process: asyncio.subprocess.Process,
    terminate_grace_s: float,
) -> None:
    if process.returncode is not None:
        return

    _signal_process_group(process, signal.SIGTERM)
    try:
        await asyncio.wait_for(process.wait(), timeout=terminate_grace_s)
    except asyncio.TimeoutError:
        if process.returncode is None:
            _signal_process_group(process, signal.SIGKILL)
        await process.wait()


def _signal_process_group(process: asyncio.subprocess.Process, signal_number: int) -> None:
    try:
        os.killpg(process.pid, signal_number)
    except ProcessLookupError:
        return


async def _cleanup_after_cancellation(
    process: asyncio.subprocess.Process,
    terminate_grace_s: float,
) -> None:
    cleanup_task = asyncio.create_task(_cleanup_process(process, terminate_grace_s))
    try:
        await asyncio.shield(cleanup_task)
    except asyncio.CancelledError:
        await cleanup_task
