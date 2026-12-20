"""Display-only account metadata for isolated CLI profiles.

Privacy contract: this module never reads, copies or stores tokens or
credentials. (Live Claude usage lives in ``claude_usage``, which reads the
rung's OAuth access token read-only, in memory, and sends it only to
Anthropic's usage endpoint.) Claude's ``.claude.json`` holds profile metadata (tokens live in
the OS keychain or a separate credentials file), so only
``oauthAccount.emailAddress`` is extracted. For Codex, ``auth.json`` *does*
contain tokens, so it is only checked for existence and never opened; the
email shown for a Codex rung comes from the user-editable ``label``.
Real 5h / 7d usage is read from Codex session logs (``rate_limits`` events),
which contain no credentials, and for Claude from Anthropic's usage endpoint.
"""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

from . import claude_usage

_usage_cache = {}


def _dir(r):
    return Path(r["dir"]).expanduser() if r.get("dir") else None


def connected(r):
    """True/False for CLI rungs, None when not applicable."""
    d = _dir(r)
    if r["type"] == "claude-cli":
        return bool(d and _claude_email(d) is not None)
    if r["type"] == "codex-cli":
        return bool(d and (d / "auth.json").is_file())
    return None


def _claude_email(d):
    meta = d / ".claude.json"
    try:
        if meta.stat().st_size > 20_000_000:
            return None
        data = json.loads(meta.read_text(encoding="utf8"))
        account = data.get("oauthAccount") if isinstance(data, dict) else None
        if isinstance(account, dict):
            email = account.get("emailAddress")
            return email if isinstance(email, str) and email.isprintable() else ""
    except (OSError, ValueError):
        pass
    return None


def email(r):
    """Return (email_or_label, source)."""
    if r["type"] == "claude-cli" and _dir(r):
        found = _claude_email(_dir(r))
        if found:
            return found, "detected"
    if r.get("label"):
        return r["label"], "label"
    return "", None


def _latest_rollout(d):
    sessions = d / "sessions"
    if not sessions.is_dir():
        return None
    best, best_m = None, 0
    # sessions/YYYY/MM/DD/rollout-*.jsonl - walk newest dirs first.
    try:
        for year in sorted(sessions.iterdir(), reverse=True)[:2]:
            for month in sorted(year.iterdir(), reverse=True)[:2]:
                for day in sorted(month.iterdir(), reverse=True)[:3]:
                    for f in day.glob("rollout-*.jsonl"):
                        m = f.stat().st_mtime
                        if m > best_m:
                            best, best_m = f, m
                    if best:
                        return best
    except OSError:
        return best
    return best


def _window(item, now):
    if not isinstance(item, dict) or not isinstance(item.get("used_percent"), (int, float)):
        return None
    reset = item.get("resets_at")
    if not isinstance(reset, (int, float)):
        secs = item.get("resets_in_seconds")
        reset = now + secs if isinstance(secs, (int, float)) else None
    if reset and reset < now:
        return {"used": 0.0, "resets_at": None, "stale": True}
    return {"used": float(max(0, min(100, item["used_percent"]))), "resets_at": reset}


def live_usage(r, now=None, live=True, ttl=claude_usage.DEFAULT_TTL, force=False):
    """Full live-usage result for a claude-cli rung (usage, source, note, ...)."""
    if r["type"] != "claude-cli" or not r.get("dir"):
        return None
    return claude_usage.get(r["dir"], now, force=force, enabled=live, ttl=ttl)


def usage(r, now=None, live=True, ttl=claude_usage.DEFAULT_TTL, force=False):
    """Real quota usage (Codex session log or Claude usage endpoint), else None."""
    now = now or time.time()
    d = _dir(r)
    if r["type"] == "claude-cli":
        result = live_usage(r, now, live, ttl, force)
        return result["usage"] if result else None
    if r["type"] != "codex-cli" or not d:
        return None
    f = _latest_rollout(d)
    if not f:
        return None
    try:
        key = (str(f), f.stat().st_mtime)
    except OSError:
        return None
    if key not in _usage_cache:
        limits = None
        try:
            with f.open("rb") as fh:
                fh.seek(0, os.SEEK_END)
                fh.seek(max(0, fh.tell() - 400_000))
                for line in fh.read().decode("utf8", "replace").splitlines():
                    if '"rate_limits"' not in line:
                        continue
                    try:
                        payload = json.loads(line).get("payload") or {}
                    except ValueError:
                        continue
                    if isinstance(payload.get("rate_limits"), dict):
                        limits = payload["rate_limits"]
        except OSError:
            pass
        _usage_cache.clear()
        _usage_cache[key] = limits
    limits = _usage_cache[key]
    if not limits:
        return None
    out = {}
    for item in (limits.get("primary"), limits.get("secondary")):
        if isinstance(item, dict):
            label = "7d" if item.get("window_minutes", 0) >= 1440 else "5h"
            w = _window(item, now)
            if w:
                out[label] = w
    return out or None


def signin_command(r):
    """The official login command for a rung, run with its isolated profile dir."""
    d = _dir(r)
    if r["type"] == "claude-cli" and d:
        return {"CLAUDE_CONFIG_DIR": str(d)}, ["claude", "/login"]
    if r["type"] == "codex-cli" and d:
        return {"CODEX_HOME": str(d)}, ["codex", "login"]
    return None


def signin_line(r):
    cmd = signin_command(r)
    if not cmd:
        return None
    env, argv = cmd
    if sys.platform == "win32":
        k, v = next(iter(env.items()))
        return f'set "{k}={v}" && ' + " ".join(argv)
    return " ".join(f"{k}={shlex.quote(v)}" for k, v in env.items()) + " " + " ".join(argv)


def launch_signin(r):
    """Open the official CLI login for this rung in a new terminal window.

    Returns (launched, command_line). Never touches the default profile:
    the isolated directory is passed via CLAUDE_CONFIG_DIR / CODEX_HOME.
    """
    cmd = signin_command(r)
    if not cmd:
        return False, None
    env, argv = cmd
    line = signin_line(r)
    if not shutil.which(argv[0]):
        return False, line
    Path(next(iter(env.values()))).mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        script_dir = Path(tempfile.mkdtemp(prefix="rungrelay-signin-"))
        script = script_dir / "signin.command"
        exports = "\n".join(f"export {k}={shlex.quote(v)}" for k, v in env.items())
        script.write_text("#!/bin/sh\n" + exports + "\n"
                          "for k in ANTHROPIC_API_KEY OPENAI_API_KEY ANTHROPIC_AUTH_TOKEN "
                          "CLAUDE_CODE_OAUTH_TOKEN CODEX_API_KEY; do unset $k; done\n"
                          "echo 'RungRelay: signing in with an isolated profile'\n"
                          + " ".join(shlex.quote(a) for a in argv) + "\n"
                          f"rm -rf {shlex.quote(str(script_dir))}\n")
        script.chmod(0o700)
        subprocess.Popen(["open", "-a", "Terminal", str(script)])
        return True, line
    if sys.platform == "win32":
        k, v = next(iter(env.items()))
        subprocess.Popen(["cmd", "/c", "start", "cmd", "/k",
                          f'set "{k}={v}" && ' + " ".join(argv)])
        return True, line
    for term in ("x-terminal-emulator", "gnome-terminal", "konsole", "xterm"):
        if shutil.which(term):
            child = dict(os.environ, **env)
            for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_AUTH_TOKEN",
                        "CLAUDE_CODE_OAUTH_TOKEN", "CODEX_API_KEY"):
                child.pop(key, None)
            subprocess.Popen([term, "-e", *argv], env=child)
            return True, line
    return False, line
