"""Stateless adapters. Never relay provider diagnostics to the terminal."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, HTTPRedirectHandler, build_opener

from .limits import LIMIT

CLI = {"claude-cli": (["claude", "-p"], "CLAUDE_CONFIG_DIR"),
       "codex-cli": (["codex", "exec", "--skip-git-repo-check", "-"], "CODEX_HOME")}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


open_url = build_opener(NoRedirect).open


class Limited(Exception):
    def __init__(self, message, retry=None):
        self.message = message
        self.retry = retry


def checks(r, probe=False):
    kind = r["type"]
    if kind in CLI:
        exe = CLI[kind][0][0]
        return {exe: bool(shutil.which(exe)),
                "directory": bool(r.get("dir") and Path(r["dir"]).expanduser().is_dir())}
    url = urlsplit(r.get("base_url", ""))
    valid = bool(url.hostname and not (url.username or url.password or url.query or url.fragment)
                 and (url.scheme == "https" or (url.scheme == "http" and
                      url.hostname in ("localhost", "127.0.0.1", "::1"))))
    result = {"endpoint": valid, "model": bool(r.get("model"))}
    if kind == "openai-compat":
        key = r.get("api_key_env", "")
        result["env " + key] = bool(re.fullmatch(r"[A-Za-z_]\w*", key) and os.getenv(key))
    elif valid and probe:
        try:
            with open_url(r["base_url"].rstrip("/") + "/api/tags", timeout=3) as res:
                result["reachable"] = isinstance(json.load(res)["models"], list)
        except (OSError, ValueError, KeyError, TypeError):
            result["reachable"] = False
    return result


def answer(r, prompt):
    kind = r["type"]
    if kind in CLI:
        args, variable = CLI[kind]
        env = dict(os.environ, **{variable: str(Path(r["dir"]).expanduser().resolve())})
        for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_AUTH_TOKEN",
                    "CLAUDE_CODE_OAUTH_TOKEN", "CODEX_API_KEY"):
            env.pop(key, None)
        proc = subprocess.run(args, input=prompt, capture_output=True, text=True,
                              env=env, timeout=300)
        stderr = proc.stderr.replace(prompt.strip(), "")
        diagnostic = stderr + "\n" + proc.stdout
        # POSIX truncates a process exit status to eight bits.
        if proc.returncode in (429, 173) or (
                LIMIT.search(diagnostic) and (proc.returncode or
                LIMIT.search(stderr) or re.match(
                    r"(?i)^\s*(?:error|you.ve hit|you have reached|rate.limit|usage.limit|quota|weekly limit|too many requests|429)", proc.stdout))):
            raise Limited(diagnostic)
        if proc.returncode:
            raise OSError
        return proc.stdout.strip()

    api = kind == "openai-compat"
    path = "/chat/completions" if api else "/api/chat"
    payload = {"model": r["model"], "messages": [{"role": "user", "content": prompt}],
               "stream": False}
    req = Request(r["base_url"].rstrip("/") + path, json.dumps(payload).encode(),
                  {"Content-Type": "application/json"})
    if api:
        req.add_unredirected_header("Authorization", "Bearer " + os.environ[r["api_key_env"]])
    try:
        with open_url(req, timeout=120) as response:
            data = json.load(response)
    except HTTPError as exc:
        with exc:
            body = exc.read(65536).decode(errors="replace")
            if exc.code == 429 or LIMIT.search(body):
                raise Limited(body, exc.headers.get("Retry-After")) from None
        raise
    if "error" in data and LIMIT.search(str(data["error"])):
        raise Limited(str(data["error"]))
    return (data["choices"][0] if api else data)["message"]["content"]
