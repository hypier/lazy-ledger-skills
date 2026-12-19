"""Read only the pinned Python sources, even after the JSON runtime is retired."""
import io
import os
from contextlib import contextmanager
from pathlib import Path
import subprocess
import sys
import tempfile
from zipfile import ZipFile

BASE = "24e434b23d48e7820399e3696805aece0744e465"
ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def frozen_scripts(scratch):
    env = dict(PATH=os.environ["PATH"], GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_NO_REPLACE_OBJECTS="1", GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0")
    data = subprocess.check_output(
        ["git", "--no-lazy-fetch", "archive", "--format=zip", BASE, "scripts/ledger_core"],
        cwd=ROOT, env=env, stderr=subprocess.PIPE)
    with tempfile.TemporaryDirectory(dir=scratch) as tmp, ZipFile(io.BytesIO(data)) as archive:
        for name in archive.namelist():
            if name.endswith(".py") and name.startswith("scripts/ledger_core/"):
                archive.extract(name, tmp)
        yield Path(tmp) / "scripts"


@contextmanager
def baseline(scratch):
    # Single-process offline tools only. Do not leak old classes into A or C.
    def core_modules():
        return {k: v for k, v in sys.modules.items()
                if k == "ledger_core" or k.startswith("ledger_core.")}

    with frozen_scripts(scratch) as scripts:
        saved = core_modules()
        for name in saved:
            del sys.modules[name]
        sys.path.insert(0, str(scripts))
        try:
            from ledger_core.domain import metrics
            from ledger_core.services import reporting_basis, work_funds, profile, runtime
            yield metrics, reporting_basis, work_funds, profile, runtime
        finally:
            sys.path.remove(str(scripts))
            for name in core_modules():
                del sys.modules[name]
            sys.modules.update(saved)
