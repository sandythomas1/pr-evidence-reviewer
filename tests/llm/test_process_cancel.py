"""Cancelling the task that awaits a provider process kills the process and what it started (T2).

This is the path a cancelled review job takes: the job's `CancelledError` lands in the runner's
`await`, which kills the whole tree (taskkill /T on Windows, killpg on POSIX). Runs on both; the
POSIX branch is proven in CI.
"""

import asyncio
import sys
from pathlib import Path

import pytest

from pr_evidence_reviewer.llm.process import AsyncProcessRunner

pytestmark = pytest.mark.anyio

HEARTBEAT = """
import sys, time
while True:
    with open(sys.argv[1], "a") as log:
        log.write("x")
    time.sleep(0.05)
"""
CHILD = f"""
import subprocess, sys, time
subprocess.Popen(
    [sys.executable, "-I", "-c", {HEARTBEAT!r}, sys.argv[2]],
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
exec({HEARTBEAT!r})
"""


async def wait_until_beating(log: Path) -> None:
    async with asyncio.timeout(15):
        while not (log.exists() and log.stat().st_size > 0):
            await asyncio.sleep(0.05)


async def assert_stopped(log: Path) -> None:
    size = log.stat().st_size
    await asyncio.sleep(1)
    assert log.stat().st_size == size


async def test_cancelling_the_awaiting_task_kills_the_child_and_grandchild(tmp_path: Path) -> None:
    child_log, grandchild_log = tmp_path / "child.log", tmp_path / "grandchild.log"
    run = asyncio.create_task(
        AsyncProcessRunner().run(
            [sys.executable, "-I", "-c", CHILD, str(child_log), str(grandchild_log)],
            stdin=b"",
            cwd=tmp_path,
            timeout=60,
            max_output_bytes=1000,
        )
    )
    await wait_until_beating(child_log)
    await wait_until_beating(grandchild_log)

    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run

    await assert_stopped(child_log)
    await assert_stopped(grandchild_log)
