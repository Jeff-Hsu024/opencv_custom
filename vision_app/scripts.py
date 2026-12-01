"""Content-addressed script assets and the bounded subprocess script runner.

A script is an external Python program bound into a workflow definition by
SHA-256 (see specs/agent-vision-script-step/SPEC.md). Scripts live in the
store under ``scripts/<sha256>.py`` and are immutable: changing a script
means putting a new one and rebuilding the workflow plan; recorded session
evidence is never touched.

Execution protocol: the runner spawns ``sys.executable <script>`` with a JSON
context object on stdin (device, store_dir, pre_frame_id, step_id, run_id,
artifacts_dir, deadline). The script must print exactly one JSON object as
its final stdout line: ``{"status": "completed"|"needs_agent"|"failed",
"detail": {...}}``. Anything else (non-zero exit, timeout, malformed output)
is reported as a failed result; the caller maps statuses to runtime faults.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from vision_app.store import _atomic_write_bytes
from vision_app.workflow import digest

MAX_SCRIPT_BYTES = 262144
_SHA = re.compile(r"[a-f0-9]{64}")
STATUSES = ("completed", "needs_agent", "failed")
TAIL_CHARS = 2000


class ScriptError(ValueError):
    """Invalid script asset or store operation."""


def _require(test, message):
    if not test:
        raise ScriptError(message)


def script_dir(store_dir) -> Path:
    return Path(store_dir) / "scripts"


def script_path(store_dir, sha256) -> Path:
    _require(isinstance(sha256, str) and _SHA.fullmatch(sha256), "Invalid script digest")
    return script_dir(store_dir) / (sha256 + ".py")


def put_script(store, data: bytes) -> dict:
    """Validate and store script source bytes; returns its content address."""
    _require(isinstance(data, (bytes, bytearray)) and 0 < len(data) <= MAX_SCRIPT_BYTES,
             "Script must be 1..262144 bytes")
    data = bytes(data)
    try:
        # utf-8-sig: Windows-authored scripts often carry a BOM, which the
        # Python tokenizer itself accepts; the digest still covers raw bytes.
        source = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ScriptError("Script must be UTF-8 text")
    try:
        compile(source, "<vision-script>", "exec")
    except SyntaxError as exc:
        raise ScriptError(f"Script has a syntax error: {exc}")
    sha = digest(data)
    path = script_path(store.store_dir, sha)
    if path.exists():
        _require(path.read_bytes() == data, "Script store entry hash mismatch")
    else:
        _atomic_write_bytes(path, data)
    return {"sha256": sha, "bytes": len(data), "path": str(path)}


def load_script(store_dir, sha256) -> Path:
    """Resolve a stored script and verify its bytes still match the digest."""
    path = script_path(store_dir, sha256)
    _require(path.is_file() and not path.is_symlink(), "Script not found in store")
    _require(digest(path.read_bytes()) == sha256, "Script store entry hash mismatch")
    return path


def _tail(text: str) -> str:
    return text[-TAIL_CHARS:] if len(text) > TAIL_CHARS else text


class SubprocessScriptRunner:
    """Run a stored script as a bounded subprocess; never raises for script
    failures — the returned dict always carries a terminal status."""

    def __call__(self, store_dir, sha256, context: dict, timeout_seconds: float) -> dict:
        started = time.time()
        try:
            path = load_script(store_dir, sha256)
        except ScriptError as exc:
            return {"status": "failed", "detail": {"code": "SCRIPT_NOT_FOUND", "message": str(exc)},
                    "exit_code": None, "duration_ms": 0, "stdout_tail": "", "stderr_tail": ""}
        env = dict(os.environ)
        env["VISION_STORE_DIR"] = str(store_dir)
        try:
            proc = subprocess.run([sys.executable, str(path)],
                                  input=json.dumps(context).encode("utf-8"),
                                  capture_output=True, timeout=timeout_seconds, env=env)
        except subprocess.TimeoutExpired as exc:
            return {"status": "failed",
                    "detail": {"code": "SCRIPT_TIMEOUT",
                               "message": f"Script exceeded {timeout_seconds} seconds"},
                    "exit_code": None, "duration_ms": int((time.time() - started) * 1000),
                    "stdout_tail": _tail((exc.stdout or b"").decode("utf-8", "replace")),
                    "stderr_tail": _tail((exc.stderr or b"").decode("utf-8", "replace"))}
        stdout = proc.stdout.decode("utf-8", "replace")
        stderr = proc.stderr.decode("utf-8", "replace")
        result = {"exit_code": proc.returncode,
                  "duration_ms": int((time.time() - started) * 1000),
                  "stdout_tail": _tail(stdout), "stderr_tail": _tail(stderr)}
        if proc.returncode != 0:
            return {**result, "status": "failed",
                    "detail": {"code": "SCRIPT_EXIT_NONZERO",
                               "message": f"Script exited with code {proc.returncode}"}}
        lines = [line for line in stdout.splitlines() if line.strip()]
        try:
            payload = json.loads(lines[-1]) if lines else None
        except json.JSONDecodeError:
            payload = None
        if not isinstance(payload, dict) or payload.get("status") not in STATUSES:
            return {**result, "status": "failed",
                    "detail": {"code": "SCRIPT_PROTOCOL",
                               "message": "Script must print a final JSON line with a valid status"}}
        detail = payload.get("detail")
        return {**result, "status": payload["status"],
                "detail": detail if isinstance(detail, dict) else {}}


def script_tool_definitions():
    return [{"name": "vision_script_put",
             "description": "Store a Python script asset by content hash for use in workflow script steps.",
             "inputSchema": {"type": "object",
                             "properties": {"source": {"type": "string"}},
                             "required": ["source"], "additionalProperties": False}}]
