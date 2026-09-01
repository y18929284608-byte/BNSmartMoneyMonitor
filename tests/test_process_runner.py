import asyncio
import sys

import pytest

from smart_signal.process_runner import ProcessTimeoutError, run_process


def test_run_process_returns_exit_code() -> None:
    exit_code = asyncio.run(
        run_process([sys.executable, "-c", "raise SystemExit(7)"], timeout_s=2)
    )

    assert exit_code == 7


def test_run_process_terminates_after_timeout() -> None:
    code = (
        "import signal, sys, time; "
        "signal.signal(signal.SIGTERM, lambda *_: sys.exit(23)); "
        "time.sleep(10)"
    )

    with pytest.raises(ProcessTimeoutError) as exc_info:
        asyncio.run(
            run_process(
                [sys.executable, "-c", code],
                timeout_s=0.25,
                terminate_grace_s=1,
            )
        )

    assert exc_info.value.returncode == 23
