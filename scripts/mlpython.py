"""Run the calling script under a python3 that has the embedding stack.

WHY (2026-12-17, Baguette 1045013; same class as j:3086): codex persona seats put /opt/homebrew/bin first on PATH,
so `python3 vectorize.py` ran Homebrew python3, which has no sentence_transformers. Vectors silently stopped
refreshing in those seats. /usr/bin/python3 on the same host has it. Every caller (boot skill, hooks, seats) runs
plain `python3`, so the fix lives in the tool, not in each caller's PATH.

ensure() checks with importlib.util.find_spec (no heavy import). When the module is missing it re-execs the same
argv under the first candidate that has it: $KNOWLEDGE_PYTHON, then /usr/bin/python3, then /usr/local/bin/python3.
A guard env var stops a loop. No candidate -> return and let the script report the missing module as before.
"""

import importlib.util
import os
import subprocess
import sys

GUARD = 'KNOWLEDGE_MLPYTHON_REEXEC'
CANDIDATES = ('/usr/bin/python3', '/usr/local/bin/python3')


def _has(python: str, module: str) -> bool:
    try:
        r = subprocess.run([python, '-c', f'import importlib.util,sys; sys.exit(importlib.util.find_spec({module!r}) is None)'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def candidates() -> list:
    env = os.environ.get('KNOWLEDGE_PYTHON')
    out = [env] if env else []
    out += [c for c in CANDIDATES if c not in out]
    me = os.path.realpath(sys.executable)
    return [c for c in out if os.access(c, os.X_OK) and os.path.realpath(c) != me]


def ensure(module: str = 'sentence_transformers') -> None:
    if importlib.util.find_spec(module) is not None or os.environ.get(GUARD):
        return
    for python in candidates():
        if _has(python, module):
            print(f'[mlpython] {sys.executable} has no {module}; re-running under {python}', file=sys.stderr)
            os.environ[GUARD] = '1'
            sys.stdout.flush(); sys.stderr.flush()
            os.execv(python, [python, os.path.abspath(sys.argv[0])] + sys.argv[1:])
