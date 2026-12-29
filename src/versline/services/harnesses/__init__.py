"""Run each agent in a fresh, disposable workspace. Never fall back to a different backend."""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
from functools import lru_cache
from pathlib import Path
from typing import Callable

from versline.config import settings
from .adapters import ADAPTERS, Job


class HarnessError(RuntimeError):
    """An actionable CLI or output failure, safe to display without dumping the prompt."""


def active(kind="text") -> bool:
    return settings.llm.route(kind) != "api"


def _environment():
    # Preserve CLI login via HOME/keychain, never forward Versline or ambient provider keys.
    allowed = {"PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "TMPDIR", "TEMP", "TMP",
               "SYSTEMROOT", "COMSPEC", "WINDIR", "PATHEXT", "USERPROFILE", "LOCALAPPDATA", "APPDATA",
               "PROGRAMFILES", "PROGRAMFILES(X86)", "HOMEDRIVE", "HOMEPATH", "XDG_CONFIG_HOME",
               "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR", "CODEX_HOME",
               "CLAUDE_CONFIG_DIR", "DBUS_SESSION_BUS_ADDRESS", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
               "ALL_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    if settings.llm.proxy:
        env.update(HTTPS_PROXY=settings.llm.proxy, HTTP_PROXY=settings.llm.proxy)
    return dict(env, NO_COLOR="1")


def _run(argv, root, timeout):
    try:
        process = subprocess.Popen(argv, cwd=root, env=_environment(), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=os.name != "nt")
    except OSError as exc:
        raise HarnessError(f"Cannot start {Path(argv[0]).name}: {exc.strerror}") from exc
    try:
        out, err = process.communicate(timeout=timeout)
    except BaseException as exc:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.kill()
        process.wait()
        if isinstance(exc, subprocess.TimeoutExpired):
            raise HarnessError(f"{Path(argv[0]).name} timed out after {timeout}s") from exc
        raise
    return process.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


@lru_cache(maxsize=32)
def _probe(name, exe, mtime):
    adapter = ADAPTERS[name]
    with tempfile.TemporaryDirectory(prefix="versline-check-") as root:
        code, version, err = _run([exe, "--version"], root, 10)
        if code or not (version or err).strip():
            raise HarnessError(f"Cannot check {name} version.")
        version = (version or err).strip().splitlines()[0][:100]
        sub = {"codex": ["exec"], "opencode": ["run"]}.get(name, [])
        code, out, err = _run([exe, *sub, "--help"], root, 10)
        if code or any(flag not in out + err for flag in adapter.required):
            raise HarnessError(f"Update {name}: required non-interactive or isolation flags unavailable.")
        if name == "opencode" and not re.search(r"\bv?2\.", version):
            raise HarnessError("OpenCode V2 is required for workspace permissions.")
        return version


def check(name: str, kind: str = "text"):
    if name not in ADAPTERS:
        raise HarnessError(f"Expected a CLI harness, got {name!r}")
    adapter = ADAPTERS[name]
    if kind not in adapter.kinds:
        raise HarnessError(f"{name} does not support {kind}. Set --{kind}-harness explicitly.")
    path = shutil.which(adapter.binary)
    if not path:
        raise HarnessError(f"Install {adapter.binary} on PATH and sign in. See versline harness doctor.")
    if os.name == "nt" and Path(path).suffix.lower() in (".cmd", ".bat"):
        raise HarnessError(f"Install the native {adapter.binary} executable instead of a shell wrapper.")
    exe = os.path.abspath(path)
    return exe, _probe(name, exe, os.stat(exe).st_mtime_ns)


def login_status(name: str, exe: str) -> tuple[str, bool]:
    """Return a public status and whether a required login is known to be missing."""
    commands = {
        "codex": ["login", "status"],
        "claude": ["--restricted", "--strict-mcp-config", "auth", "status", "--json"],
        "opencode": ["auth", "list", "--format", "json"],
    }
    if name not in commands:
        return "login not checked", False
    with tempfile.TemporaryDirectory(prefix="versline-status-") as root:
        code, out, err = _run([exe, *commands[name]], root, 10)
    if name == "codex":
        if not code:
            mode = "ChatGPT" if "chatgpt" in (out + err).lower() else "check billing in CLI"
            return f"signed in ({mode})", False
        return "check codex login", True
    try:
        status = json.loads(out)
    except ValueError:
        return "login not checked", False
    if name == "claude" and isinstance(status, dict):
        if status.get("loggedIn"):
            return "signed in (restricted mode)", False
        return "no login in restricted mode, check claude --restricted auth status", True
    if name == "opencode" and isinstance(status, list):
        return ("saved connections found" if status else "no saved connections, check provider/model"), False
    return "login not checked", False


_limits = {}
_lock = threading.Lock()


def _limit(name):
    n = settings.llm.harness_concurrency
    with _lock:
        return _limits.setdefault((name, n), threading.BoundedSemaphore(n))


def _events(stdout, tracker):
    failed = False
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        failed |= bool(event.get("is_error") or event.get("error") or kind in ("turn.failed", "error")
                       or event.get("status") == "ERROR")
        part = event.get("part")
        usage = event.get("usage") or (part.get("tokens") if isinstance(part, dict) else None)
        if not isinstance(usage, dict):
            continue
        if usage and hasattr(tracker, "add_usage"):
            try:
                inputs = int(usage.get("input_tokens") or usage.get("input") or 0)
                outputs = int(usage.get("output_tokens") or usage.get("output") or 0)
            except (ValueError, TypeError, OverflowError):
                continue
            tracker.add_usage(inputs, outputs)
    return failed


def _failure(name, details, code):
    for pattern, reason in [
        ("not currently available in your location|not available in your region", "service unavailable in this region"),
        ("media_unsupported|unsupported media", "model cannot read this media"),
        (r"quota|rate.limit|usage.limit|credits|\b429\b", "quota or rate limit reached"),
        (r"login|log in|sign in|unauthorized|authentication|\b401\b", "sign in using the CLI first"),
        ("sandbox|permission denied|operation not permitted", "workspace permissions unavailable"),
        ("invalid model|unknown model|model not found", "model unavailable"),
    ]:
        if re.search(pattern, details, re.I):
            return HarnessError(f"{name}: {reason}.")
    return HarnessError(f"{name}: execution failed or no result file (exit {code}). Check CLI login, model and permissions.")


def generate(prompt: str, tracker=None, *, kind="text", attachment=None, model=None,
             validate: Callable | None = None) -> str:
    llm = settings.llm
    name = llm.route(kind)
    if kind not in ("text", "image", "audio") or (kind != "text") != bool(attachment):
        raise HarnessError("Use one attachment for image/audio, and none for text.")
    exe, _ = check(name, kind)
    selected = model or llm.cli_model(kind)
    if selected and (not isinstance(selected, str) or selected.startswith("-") or any(c in selected for c in "\r\n\0")):
        raise HarnessError("Invalid CLI model name")
    with _limit(name):
        for attempt in range(2 if validate else 1):
            with tempfile.TemporaryDirectory(prefix="versline-job-") as directory:
                root = Path(directory).resolve()
                media = None
                if attachment:
                    source = Path(attachment)
                    suffix = source.suffix.lower()
                    if not re.fullmatch(r"\.[a-z0-9]{1,10}", suffix):
                        raise HarnessError("Unsupported attachment extension")
                    media = "source" + suffix
                    shutil.copyfile(source, root / media)
                job = Job(exe, root, selected, media, validate is not None)
                task = prompt if not attempt else prompt + "\nReturn valid JSON matching the requested structure."
                # Keep LF even when the prompt includes CRLF from a Windows document.
                (root / "task.md").write_bytes(task.replace("\r\n", "\n").encode("utf-8"))
                argv = [exe, *ADAPTERS[name].command(job)]
                code, out, err = _run(argv, root, llm.harness_timeout)
                if hasattr(tracker, "harnesses"):
                    tracker.harnesses.add(llm.label(kind, selected))
                failed = _events(out, tracker)
                output = root / job.output
                if code or failed or not output.exists():
                    raise _failure(name, err + out, code)
                info = output.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 64 * 1024 * 1024:
                    raise HarnessError(f"{name}: unsafe or oversized result file")
                try:
                    text = output.read_text(encoding="utf-8-sig").strip()
                except UnicodeDecodeError as exc:
                    raise HarnessError(f"{name}: output must be UTF-8") from exc
                if not text or text == "MEDIA_UNSUPPORTED" or "\x00" in text:
                    raise _failure(name, text, code)
                if validate is None:
                    return text
                try:
                    if validate(json.loads(text)):
                        return text
                except ValueError:
                    pass
        raise HarnessError(f"{name}: invalid structured response after two attempts.")


def document_parts(text: str) -> list[str]:
    """Prefer a single full document, then split near section or paragraph boundaries."""
    limit = settings.llm.harness_max_chars
    parts = []
    start = 0
    while len(text) - start > limit:
        end = start + limit
        for separator in ("\n#", "\n\n", "\n", " "):
            cut = text.rfind(separator, start + limit // 2, end)
            if cut >= 0:
                end = cut + 1
                break
        parts.append(text[start:end])
        start = end
    parts.append(text[start:])
    return parts
