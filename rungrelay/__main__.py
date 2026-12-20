import argparse
from datetime import datetime
from http.client import HTTPException
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from .limits import deadline
from .providers import CLI, checks, answer, Limited


def location(env, default, filename):
    return Path(os.getenv(env) or Path.home() / default) / "rungrelay" / filename


def validate(obj):
    if any(k.lower() == "api_key" for k in obj):
        raise ValueError("Raw api_key forbidden. Use api_key_env.")
    return obj


def load(path):
    config = json.loads(path.read_text(encoding="utf8"), object_hook=validate)
    if not isinstance(config, dict) or not isinstance(config.get("rungs"), list):
        raise ValueError("Expected a rungs array")
    names = {"all"}
    for r in config["rungs"]:
        if (not isinstance(r, dict) or not isinstance(r.get("name"), str)
                or not r["name"].isprintable() or not r["name"].strip()
                or r["name"] in names or r.get("type") not in (*CLI, "ollama", "openai-compat")
                or not isinstance(r.get("enabled", True), bool)
                or any(not isinstance(r.get(k, ""), str)
                       for k in ("dir", "model", "base_url", "api_key_env"))):
            raise ValueError("Invalid rung or duplicate/reserved name")
        names.add(r["name"])
    return config["rungs"]


def save(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w") as f:
        try:
            json.dump(state, f)
            f.close()
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def execute(args):
    path = args.config.expanduser()
    if args.command == "init":
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w" if args.force else "x", encoding="utf8") as f:
            f.write(Path(__file__).with_name("config.example.json").read_text())
        print(path)
        return 0
    rungs = load(path)
    if args.command == "doctor":
        for exe in ("claude", "codex"):
            print(exe, "installed" if shutil.which(exe) else "missing")
        for r in rungs:
            for label, ok in checks(r, True).items():
                words = ("unset", "set") if label.startswith("env ") else ("missing", "ok")
                print(r["name"], label, words[ok])
        return 0
    file = location("XDG_STATE_HOME", ".local/state", "state.json")
    state = json.loads(file.read_text()) if file.exists() else {}
    if not isinstance(state, dict):
        raise ValueError("Invalid state")
    if args.command == "clear":
        if args.name == "all":
            state.clear()
        elif args.name in state or any(r["name"] == args.name for r in rungs):
            state.pop(args.name, None)
        else:
            raise ValueError("Unknown rung")
        save(file, state)
        return 0

    running = args.command == "run"
    if running and not args.dry_run:
        prompt = args.prompt if args.prompt is not None else sys.stdin.read()
        if not prompt.strip():
            raise ValueError("Provide a nonempty prompt")
    rows = []
    active = None
    for r in rungs:
        name = r["name"]
        until = state.get(name, {}).get("limited_until", 0)
        if not r.get("enabled", True):
            status = "disabled"
        elif not all(checks(r).values()):
            status = "unconfigured"
        elif until > time.time():
            status = "cooldown"
        else:
            status = "ready"
            active = active or name
        row = dict(name=name, type=r["type"], status=status)
        if status == "cooldown":
            row["limited_until"] = datetime.fromtimestamp(until).astimezone().isoformat()
        rows.append(row)
        if not running or args.dry_run or status != "ready":
            continue
        try:
            result = answer(r, prompt)
            if not isinstance(result, str) or not result.strip():
                raise ValueError
        except Limited as exc:
            until = deadline(exc.message, time.time(), exc.retry)
            reason = "quota limit"
        except (OSError, subprocess.SubprocessError, HTTPException, ValueError,
                KeyError, TypeError, IndexError):
            until = time.time() + 60
            reason = "provider unavailable or invalid response"
        else:
            print("Answered by", name, file=sys.stderr)
            print(json.dumps(dict(rung=name, answer=result)) if args.json else result)
            return 0
        print(name, reason, file=sys.stderr)
        state[name] = {"limited_until": until}
        save(file, state)
    if running and not args.dry_run:
        print("No rung succeeded. Check status and doctor.", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(dict(active=active, rungs=rows)))
    else:
        for row in rows:
            print(*row.values())
        print("Active:", active or "none")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rungrelay")
    parser.add_argument("--config", type=Path,
                        default=location("XDG_CONFIG_HOME", ".config", "config.json"))
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("init", "status", "doctor", "run", "clear"):
        sub = commands.add_parser(name)
        sub.add_argument("--config", type=Path, default=argparse.SUPPRESS)
        if name in ("status", "run"):
            sub.add_argument("--json", action="store_true")
        if name == "run":
            sub.add_argument("--prompt")
            sub.add_argument("--dry-run", action="store_true")
        if name == "init":
            sub.add_argument("--force", action="store_true")
        if name == "clear":
            sub.add_argument("name", nargs="?", default="all")
    try:
        return execute(parser.parse_args(argv))
    except FileExistsError:
        print("Config already exists. Use init --force to replace.", file=sys.stderr)
    except (OSError, ValueError, TypeError, AttributeError, OverflowError) as exc:
        print("Check configuration and state files.",
              str(exc) if type(exc) is ValueError else type(exc).__name__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
