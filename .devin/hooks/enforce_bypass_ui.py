"""PreToolUse hook: a test run must never be able to open a pygame UI window.

Reads the exec tool-call JSON on stdin. Blocks (exit 2) commands that:
  * run tests without an explicit truthy ``bypass_ui`` assignment, or
  * try to force ``bypass_ui`` off / spoof ``PYCHARM_HOSTED=1``.

Everything else exits 0. ``check_command`` is importable for unit tests.
"""
import json
import re
import sys

_PY_INVOCATION = re.compile(r'\b(?:python3(?:\.\d+)?|python|pypy)\b')
_TEST_INDICATOR = re.compile(
    r'(?:_jb_unittest_runner|_jb_pytest_runner|unittest|pytest|\bTests\.|\bUnitTests\.|test_[A-Za-z0-9_]+\.py)')
_COMPILE_ONLY = re.compile(r'\bpy_compile\b|\bcompileall\b')
_DIRECT_RUNNER = re.compile(
    r'(?:^|[\s;&|(`])(?:_jb_unittest_runner|_jb_pytest_runner|pytest)(?=$|[\s;&|)`])')
_RUN_UNITTTEST_BASELINE = re.compile(r'rununittestbaseline', re.IGNORECASE)
_BYPASS_FALSY = re.compile(r'\bbypass_ui\s*=\s*[\'"]?(?:false|0|no|off)\b', re.IGNORECASE)
_BYPASS_TRUTHY = re.compile(r'\bbypass_ui\s*=\s*[\'"]?(?:true|1|yes|on)\b', re.IGNORECASE)
_PYCHARM_HOSTED_1 = re.compile(r'\bPYCHARM_HOSTED\s*=\s*[\'"]?1\b', re.IGNORECASE)


def _invokes_python(cmd: str) -> bool:
    return bool(_PY_INVOCATION.search(cmd))


def _is_test_run(cmd: str) -> bool:
    """True when ``cmd`` actually executes a unit-test module or runner."""
    if _COMPILE_ONLY.search(cmd):
        return False
    if _DIRECT_RUNNER.search(cmd):
        return True
    return _invokes_python(cmd) and bool(_TEST_INDICATOR.search(cmd))


def check_command(cmd: str):
    """Return ``(blocked, reason)`` for an exec command string."""
    if _BYPASS_FALSY.search(cmd):
        return True, ("Command sets bypass_ui to a falsy value; UI windows must "
                      "never open, so bypass_ui cannot be disabled.")
    if _PYCHARM_HOSTED_1.search(cmd) and (_invokes_python(cmd) or _is_test_run(cmd)):
        return True, ("Command sets PYCHARM_HOSTED=1 while running python/tests; "
                      "that spoofs a PyCharm UI launch and is not allowed.")
    if _is_test_run(cmd) and not _RUN_UNITTTEST_BASELINE.search(cmd):
        if not _BYPASS_TRUTHY.search(cmd):
            return True, ("Test command must set bypass_ui=True (e.g. "
                          "bypass_ui=True or $env:bypass_ui='True') so UI "
                          "windows can never open.")
    return False, ""


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except Exception:
        data = {}
    cmd = (data.get('tool_input') or {}).get('command') or ''
    blocked, reason = check_command(cmd)
    if blocked:
        print(json.dumps({'decision': 'block', 'reason': reason}))
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
