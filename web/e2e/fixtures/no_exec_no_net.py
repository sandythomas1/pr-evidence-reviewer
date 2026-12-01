"""Pytest plugin for the injection-suite demo (#24 AC3): no process may start, no host may be reached.

Loaded with `-p no_exec_no_net` (with this folder on PYTHONPATH). It replaces every way the code
under test could start a program (`subprocess.Popen`, `asyncio.create_subprocess_exec/shell`,
`os.system`) or reach another machine (a non-loopback `socket.connect`, a DNS lookup of anything but
localhost) with a function that counts the attempt and raises. The asyncio event loop's own loopback
socket pair still works. At the end it prints one line with both counts, so a run that passes with
`0 process starts, 0 outbound connections` shows the suite needs neither a real CLI nor the network.
"""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
from typing import Any

import pytest

_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", ""})
_attempts = {"process": 0, "network": 0}


class GuardError(RuntimeError):
    """Raised when the code under test tries to start a process or reach the network."""


def _refuse(kind: str) -> Any:
    def refuse(*_args: object, **_kwargs: object) -> Any:
        _attempts[kind] += 1
        raise GuardError(f"blocked by the injection-suite guard: {kind}")

    return refuse


_real_connect = socket.socket.connect
_real_getaddrinfo = socket.getaddrinfo


def _host(address: object) -> str:
    return str(address[0]) if isinstance(address, tuple) and address else ""


def _guarded_connect(self: socket.socket, address: Any) -> Any:
    if self.family in (socket.AF_INET, socket.AF_INET6) and _host(address) not in _LOCAL_HOSTS:
        _attempts["network"] += 1
        raise GuardError("blocked by the injection-suite guard: network")
    return _real_connect(self, address)


def _guarded_getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
    if host is not None and str(host) not in _LOCAL_HOSTS:
        _attempts["network"] += 1
        raise GuardError("blocked by the injection-suite guard: network")
    return _real_getaddrinfo(host, *args, **kwargs)


def pytest_configure(config: pytest.Config) -> None:
    subprocess.Popen = _refuse("process")  # type: ignore[misc,assignment]
    asyncio.create_subprocess_exec = _refuse("process")
    asyncio.create_subprocess_shell = _refuse("process")
    os.system = _refuse("process")
    socket.socket.connect = _guarded_connect  # type: ignore[method-assign]
    socket.getaddrinfo = _guarded_getaddrinfo


def pytest_terminal_summary(terminalreporter: Any) -> None:
    terminalreporter.write_line(
        f"guard: {_attempts['process']} process starts, "
        f"{_attempts['network']} outbound connections attempted"
    )
