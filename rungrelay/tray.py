"""`rungrelay tray`: the macOS menu bar companion.

Isolated from the cross-platform core: it hosts the same local console API in
this process (127.0.0.1) and launches a tiny AppKit status-item program that is
compiled from ``tray.swift`` with the system ``swiftc`` into the user cache
directory on first use. Nothing here is imported unless ``tray`` is invoked.
"""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading

SOURCE = Path(__file__).with_name("tray.swift")
SETUP = "xcode-select --install   # provides swiftc; then: rungrelay tray"


def unsupported_message():
    if sys.platform != "darwin":
        return ("The RungRelay menu bar companion runs on macOS only. "
                "Use `rungrelay ui` on this system.\n"
                "On a Mac: pipx install git+https://github.com/teonlee/RungRelay.git && rungrelay tray")
    if not shutil.which("swiftc"):
        return ("The menu bar companion needs the Swift compiler (Xcode Command Line Tools).\n"
                "One-line setup: " + SETUP)
    return None


def cache_dir():
    return Path(os.getenv("XDG_CACHE_HOME") or Path.home() / "Library" / "Caches") / "rungrelay"


def build(verbose=True):
    """Compile tray.swift once per source version. Returns the binary path."""
    source = SOURCE.read_bytes()
    digest = hashlib.sha256(source).hexdigest()[:12]
    binary = cache_dir() / f"rungrelay-tray-{digest}"
    if binary.exists():
        return binary
    binary.parent.mkdir(parents=True, exist_ok=True)
    if verbose:
        print("Compiling the menu bar companion (first run only)...", file=sys.stderr)
    tmp = binary.with_suffix(".tmp")
    proc = subprocess.run(["swiftc", "-O", "-swift-version", "5", str(SOURCE), "-o", str(tmp)],
                          capture_output=True, text=True, timeout=600)
    if proc.returncode:
        tmp.unlink(missing_ok=True)
        raise OSError("swiftc failed:\n" + proc.stderr[-2000:])
    os.replace(tmp, binary)
    return binary


def run_tray(config_path, demo=False, port=8787, check=False):
    message = unsupported_message()
    if message:
        print(message, file=sys.stderr)
        return 1
    try:
        binary = build()
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"Could not build the menu bar companion: {exc}\nSetup: {SETUP}", file=sys.stderr)
        return 1
    if check:
        print(binary)
        return 0
    from .console import make_server
    server, token = make_server(config_path, demo, port)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = dict(os.environ, RUNGRELAY_URL=url, RUNGRELAY_TOKEN=token)
    print(f"RungRelay menu bar companion{' (demo)' if demo else ''} running. "
          f"Console: {url}  - Ctrl-C to quit", file=sys.stderr)
    child = subprocess.Popen([str(binary)], env=env)
    signal.signal(signal.SIGTERM, lambda *a: (_ for _ in ()).throw(KeyboardInterrupt))
    try:
        child.wait()
    except KeyboardInterrupt:
        child.terminate()
        child.wait(timeout=5)
    finally:
        server.shutdown()
        server.server_close()
    return 0


def main(argv=None):
    from .store import default_config_path
    p = argparse.ArgumentParser(prog="python -m rungrelay.tray")
    p.add_argument("--config", type=Path, default=default_config_path())
    p.add_argument("--demo", action="store_true")
    p.add_argument("--port", type=int, default=8787)
    p.add_argument("--check", action="store_true", help="compile only and print the binary path")
    a = p.parse_args(argv)
    return run_tray(a.config.expanduser(), a.demo, a.port, a.check)


if __name__ == "__main__":
    sys.exit(main())
