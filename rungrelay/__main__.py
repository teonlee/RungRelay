import argparse
from datetime import datetime
import json
from pathlib import Path
import shutil
import sys
import time

from . import __version__
from .providers import checks, answer
from .relay import attempt, plan
from .store import (MODES, Events, calls_since, default_config_path, load, load_config, load_state,
                    location, save, save_config, state_path, validate)  # noqa: F401 (v0.1 API)
from . import accounts, claude_usage


def execute(args):
    path = args.config.expanduser()
    if args.command == "init":
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w" if args.force else "x", encoding="utf8") as f:
            f.write(Path(__file__).with_name("config.example.json").read_text())
        print(path)
        return 0
    if args.command == "ui":
        from .console import serve
        return serve(path, demo=args.demo, port=args.port, open_browser=not args.no_open)
    if args.command == "tray":
        from .tray import run_tray
        return run_tray(path, demo=args.demo, port=args.port, check=args.check)
    config = load_config(path)
    rungs = config["rungs"]
    if args.command == "mode":
        if args.mode:
            config["mode"] = args.mode
            save_config(path, config)
            Events().add("mode", "Routing mode set to " + args.mode)
        print(config.get("mode", "priority"))
        return 0
    if args.command == "doctor":
        for exe in ("claude", "codex"):
            print(exe, "installed" if shutil.which(exe) else "missing")
        for r in rungs:
            for label, ok in checks(r, True).items():
                words = ("unset", "set") if label.startswith("env ") else ("missing", "ok")
                print(r["name"], label, words[ok])
        return 0
    file = state_path()
    state = load_state(file)
    if args.command == "clear":
        if args.name == "all":
            state.clear()
        elif args.name in state or any(r["name"] == args.name for r in rungs):
            state.get(args.name, {}).pop("limited_until", None)
            if not state.get(args.name):
                state.pop(args.name, None)
        else:
            raise ValueError("Unknown rung")
        save(file, state)
        return 0

    mode = getattr(args, "mode", None) or config.get("mode", "priority")
    now = time.time()
    live, ttl = claude_usage.settings(config)
    notes = {}

    def usage_fn(r):
        if r["type"] == "claude-cli" and r.get("enabled", True):
            result = accounts.live_usage(r, now, live, ttl)
            if result:
                notes[r["name"]] = result
                return result["usage"]
            return None
        return accounts.usage(r, now) if r.get("enabled", True) else None

    rows, route = plan(rungs, state, mode, now, checks, usage_fn)
    active = route[0]["name"] if route else None
    running = args.command == "run"
    if running and not args.dry_run:
        prompt = args.prompt if args.prompt is not None else sys.stdin.read()
        if not prompt.strip():
            raise ValueError("Provide a nonempty prompt")
        events = Events()
        ranks = {r["name"]: i + 1 for i, r in enumerate(rungs)}

        def failed(r, reason, until):
            print(r["name"], reason, file=sys.stderr)
            save(file, state)
            events.add("limit" if reason == "quota limit" else "error",
                       f"#{ranks[r['name']]} {r['name']}: {reason}")

        rung, result = attempt(route, state, prompt, answer, failed)
        if rung is None:
            print("No rung succeeded. Check status and doctor.", file=sys.stderr)
            return 1
        save(file, state)
        events.observe_active(rung["name"], ranks, log=mode == "priority")
        print("Answered by", rung["name"], file=sys.stderr)
        print(json.dumps(dict(rung=rung["name"], answer=result)) if args.json else result)
        return 0
    out = []
    for row in rows:
        item = dict(name=row["rung"]["name"], type=row["rung"]["type"], status=row["status"])
        if row["status"] == "cooldown":
            item["limited_until"] = iso(row["limited_until"])
        windows = {}
        for label in ("5h", "7d"):
            w = (row["usage"] or {}).get(label)
            if isinstance(w, dict) and isinstance(w.get("used"), (int, float)):
                windows[label] = dict(remaining=round(max(0.0, 100.0 - w["used"]), 1),
                                      used=round(w["used"], 1), resets_at=iso(w.get("resets_at")))
        info = notes.get(row["rung"]["name"])
        item["usage"] = windows or None
        item["usage_source"] = ("anthropic" if row["rung"]["type"] == "claude-cli"
                                else "codex session log") if windows else None
        if info and info["note"]:
            item["usage_note"] = info["note"]
        if info and info["retry_at"]:
            item["usage_retry_at"] = iso(info["retry_at"])
        item["calls_5h"] = calls_since(state.get(row["rung"]["name"], {}), now - 5 * 3600)
        out.append(item)
    if args.json:
        print(json.dumps(dict(active=active, mode=mode, rungs=out)))
    else:
        for item in out:
            line = [item["name"], item["type"], item["status"]]
            if item.get("limited_until"):
                line.append("until " + item["limited_until"])
            for label, w in (item["usage"] or {}).items():
                line.append(f"{label} {w['remaining']:g}% left"
                            + (f" (resets {w['resets_at']})" if w["resets_at"] else ""))
            if not item["usage"] and item["type"] in ("claude-cli", "codex-cli"):
                line.append(f"usage unavailable, {item['calls_5h']} local calls in 5h")
            if item.get("usage_note"):
                line.append("- " + item["usage_note"])
            print(*line)
        print("Active:", active or "none", f"({mode})")
    return 0


def iso(ts):
    if not isinstance(ts, (int, float)) or not ts:
        return None
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rungrelay")
    parser.add_argument("--version", action="version", version="rungrelay " + __version__)
    parser.add_argument("--config", type=Path, default=default_config_path())
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("init", "status", "doctor", "run", "clear", "mode", "ui", "tray"):
        sub = commands.add_parser(name)
        sub.add_argument("--config", type=Path, default=argparse.SUPPRESS)
        if name in ("status", "run"):
            sub.add_argument("--json", action="store_true")
            sub.add_argument("--mode", choices=MODES, help="override the config mode once")
        if name == "run":
            sub.add_argument("--prompt")
            sub.add_argument("--dry-run", action="store_true")
        if name == "init":
            sub.add_argument("--force", action="store_true")
        if name == "clear":
            sub.add_argument("name", nargs="?", default="all")
        if name == "mode":
            sub.add_argument("mode", nargs="?", choices=MODES)
        if name in ("ui", "tray"):
            sub.add_argument("--demo", action="store_true",
                             help="built-in fake rungs; never touches real config or CLIs")
            sub.add_argument("--port", type=int, default=8787)
        if name == "ui":
            sub.add_argument("--no-open", action="store_true")
        if name == "tray":
            sub.add_argument("--check", action="store_true",
                             help="compile the macOS companion and exit")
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
