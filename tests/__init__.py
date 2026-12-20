"""Test package. Guarantees zero real Keychain access and zero live network
for Claude usage, even in tests that do not mock it explicitly."""
from rungrelay import claude_usage


class _NotFound:
    returncode = 44
    stdout = ""


def _no_keychain(*args, **kwargs):
    return _NotFound()


def _no_network(*args, **kwargs):
    raise OSError("network disabled in tests")


claude_usage.RUNNER = _no_keychain
claude_usage.OPENER = _no_network
