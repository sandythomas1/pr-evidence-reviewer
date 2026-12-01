"""Drives the real key store for web/e2e/key-store.spec.ts, always in a data dir the spec made.

Usage: `uv run python web/e2e/fixtures/key_store_demo.py <step> <data_dir> [port]` from the repo root.

- `serve <data_dir> <port>`: the real `prev serve` (CLI, logging, lifespan) with `Settings` pointed at
  `<data_dir>`. There's no `--data-dir` flag, and the demo must never touch the real data dir.
- `perms <data_dir>`: the key file's permissions. POSIX: the file and folder modes. Windows: the SDDL
  with your SID shown as `<you>`, whether the DACL is protected, and how many ACEs it has. Always the
  `read_owner_only` verdict ("owner-only" or the refusal reason).
- `widen <data_dir>`: lets others read the key file: `chmod 0644`, or an icacls grant to Everyone.
- `redaction <data_dir>`: loads the store as startup does in a fresh process with the runner's logging,
  logs each stored key once, and reports whether the log held one.

Facts go to stdout as one JSON object. Paths are shown as `<data dir>/ai_keys.json`, never the real one,
and no key is ever printed.
"""

import io
import json
import logging
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

from pr_evidence_reviewer import cli
from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.fs.owner_only import UnsafeFileError, read_owner_only
from pr_evidence_reviewer.keys.store import KEY_FILE_NAME, MAX_FILE_BYTES, KeyProvider, KeyStore
from pr_evidence_reviewer.observability.logging import configure_logging

SHOWN_PATH = f"<data dir>/{KEY_FILE_NAME}"
EVERYONE_READ = "*S-1-1-0:(R)"

log = logging.getLogger("prev.demo")


def _key_file(data_dir: Path) -> Path:
    return data_dir / KEY_FILE_NAME


def serve(data_dir: Path, port: str) -> int:
    # The cache folder goes under the demo folder too, so nothing reaches the real per-user folders.
    settings = Settings(data_dir=data_dir, cache_dir=data_dir / "cache")
    return cli.main(["serve", "--port", port], base_settings=settings)


def _verdict(path: Path) -> str:
    try:
        data = read_owner_only(path, MAX_FILE_BYTES)
    except UnsafeFileError as error:
        return error.reason
    return "missing" if data is None else "owner-only"


def _windows_facts(path: Path) -> dict[str, Any]:
    from pr_evidence_reviewer.fs import windows_acl

    sid = windows_acl.current_user_sid()
    sddl = windows_acl.sddl_of(path).replace(sid, "<you>")
    dacl = sddl.partition("D:")[2]
    return {
        "sddl": sddl,
        "protected": dacl.startswith("P"),
        "ace_count": dacl.count("("),
    }


def _posix_facts(path: Path) -> dict[str, Any]:
    return {
        "file_mode": f"{stat.S_IMODE(path.lstat().st_mode):04o}",
        "dir_mode": f"{stat.S_IMODE(path.parent.lstat().st_mode):04o}",
    }


def perms(data_dir: Path) -> dict[str, Any]:
    path = _key_file(data_dir)
    facts = _windows_facts(path) if sys.platform == "win32" else _posix_facts(path)
    return {"file": SHOWN_PATH, **facts, "read_owner_only": _verdict(path)}


def widen(data_dir: Path) -> dict[str, Any]:
    path = _key_file(data_dir)
    if sys.platform == "win32":
        icacls = shutil.which("icacls")
        if icacls is None:
            raise SystemExit("icacls isn't on PATH")
        subprocess.run(  # noqa: S603 - fixed executable, an argument list, never a shell
            [icacls, str(path), "/grant", EVERYONE_READ],
            check=True,
            capture_output=True,
        )
        how = f"icacls {SHOWN_PATH} /grant {EVERYONE_READ}"
    else:
        os.chmod(path, 0o644)
        how = f"chmod 644 {SHOWN_PATH}"
    return {"widened": how}


def redaction(data_dir: Path) -> dict[str, Any]:
    buffer = io.StringIO()
    configure_logging(stream=buffer)
    KeyStore(data_dir).load()  # as the lifespan does: registers every key with the redactor
    # A second store that registers nothing, so only load() can have registered the keys logged below.
    reader = KeyStore(data_dir, register=lambda _key: None)
    keys = {p: k.get_secret_value() for p in KeyProvider if (k := reader.get(p)) is not None}
    for provider, key in keys.items():
        log.warning("Calling %s with key %s", provider.value, key)
    logged = buffer.getvalue()
    sys.stderr.write(logged)
    return {
        "keys_logged": len(keys),
        "lines": [json.loads(line)["message"] for line in logged.splitlines() if line],
        "stderr_held_a_key": any(key in logged for key in keys.values()),
    }


STEPS = {"perms": perms, "widen": widen, "redaction": redaction}

if __name__ == "__main__":
    step, folder = sys.argv[1], Path(sys.argv[2])
    if step == "serve":
        sys.exit(serve(folder, sys.argv[3]))
    sys.stdout.write(json.dumps(STEPS[step](folder)) + "\n")
