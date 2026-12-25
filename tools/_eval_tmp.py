"""Best-effort temporary workspace for offline evaluations.

On some Windows environments a directory created with mode 0o700 (as
`tempfile.mkdtemp`/TemporaryDirectory does) cannot be cleaned up by the current
user.  The evaluation harness therefore creates a normal, uniquely named
directory next to the test script and removes it on a best-effort basis.  The
tests themselves keep using fixed, isolated SQLite files inside it.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import uuid


@contextmanager
def eval_workdir(parent: Path, prefix: str):
    """Yield a fresh directory under *parent*; cleanup never masks test results."""
    path = Path(parent) / f"{prefix}{os.getpid()}-{uuid.uuid4().hex[:8]}"
    path.mkdir(parents=True, exist_ok=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)
