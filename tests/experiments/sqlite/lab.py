"""Run with python3 -I -B tests/experiments/sqlite/lab.py {test,bench}."""
import io
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from contextlib import ExitStack, closing, contextmanager, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parents[2] / "scripts"
sys.path[:0] = [str(HERE), str(SCRIPTS)]
sys.dont_write_bytecode = True

import ledger_tool
from ledger_core.domain import model, validation
from ledger_core.services import analysis, history, profile, runtime
from ledger_core.storage import change_history, repository
from ledger_core.storage.documents import ledger_lock
import store

VARIANTS = ("json", "split", "scan", "index", "stats")
MONTH = "2026-10"
NOW = "2026-12-19T08:00:00+08:00"
ITEMS = [
    dict(type="expense", amount="19.995", account="acc_cash", category="餐饮", merchant="实验午餐"),
    dict(type="income", amount="7123.21", account="acc_bank", category="收入"),
    dict(type="transfer", amount="501.23", account="acc_bank", to_account="acc_credit", note="信用卡还款"),
    dict(type="refund", amount="5.41", account="acc_cash", category="餐饮"),
    dict(type="expense", amount="77.02", account="acc_wechat", category="交通", advance="open"),
    dict(type="expense", amount="86.23", account="acc_credit", category="购物", excluded_from_totals=True),
    dict(type="expense", amount="0.01", account="acc_alipay", category="餐饮"),
]
for i, item in enumerate(ITEMS):
    item["occurred_at"] = f"2026-10-31T18:0{i}:00+08:00"

READS = {
    "list": ["list", "--month", MONTH, "--account", "acc_bank", "--limit", "50", "--json"],
    "summary": ["summary", "--month", MONTH, "--category", "餐饮", "--compare", "--json"],
    "checkup": ["checkup", "--month", MONTH, "--details"],
    "month": ["month-check", "--month", MONTH, "--details"],
}
TASKS = {"single": "record", "seven": "record", "list": "analyze",
         "summary": "analyze", "checkup": "audit", "month": "analyze"}


def environment(root):
    return dict(PATH=os.pathsep.join([str(Path(sys.executable).parent), "/usr/bin", "/bin"]),
                HOME=str(root / "home"), XDG_CONFIG_HOME=str(root / "home"), TMPDIR=str(root / "tmp"),
                LAZY_LEDGER_HOME=str(root), LAZY_LEDGER_FILE=str(root / "seed/ledger.json"),
                LAZY_PYTHON=sys.executable, PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
                TZ="Asia/Shanghai", LC_ALL="en_US.UTF-8", GIT_CONFIG_GLOBAL=os.devnull,
                GIT_CEILING_DIRECTORIES=str(root), GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="",
                GIT_TERMINAL_PROMPT="0", GIT_AUTHOR_DATE=NOW, GIT_COMMITTER_DATE=NOW)


@contextmanager
def sandbox():
    with tempfile.TemporaryDirectory(dir=HERE, prefix=".lab-") as tmp:
        root = Path(tmp)
        (root / "home").mkdir()
        (root / "tmp").mkdir()
        (root / "seed").mkdir()
        with patch.dict(os.environ, environment(root), clear=True):
            tempfile.tempdir = str(root / "tmp")
            time.tzset()
            try:
                bind_file(root / "seed/ledger.json")
                resolved = subprocess.check_output([str(SCRIPTS / "ledger"), "which"], text=True)
                if f"ledger:     {os.environ['LAZY_LEDGER_FILE']}\n" not in resolved:
                    raise RuntimeError("Wrong ledger location")
                yield root
            finally:
                tempfile.tempdir = None


def bind_file(path):
    root = Path(os.environ["LAZY_LEDGER_HOME"]).resolve()
    if (root.parent != HERE or not root.name.startswith(".lab-") or path.resolve() != path
            or not path.is_relative_to(root) or not profile.runtime_dir(path).resolve().is_relative_to(root)
            or not profile.profile_path(path).resolve().is_relative_to(root)
            or not history.location(path).resolve().is_relative_to(root)):
        raise ValueError("Experiment paths must be inside the temporary directory")
    if history.settings(path)["mode"] not in {"local", "off"}:
        raise ValueError("Remote mode is disabled")
    os.environ["LAZY_LEDGER_FILE"] = str(path)


@contextmanager
def fixed_inputs(seed):
    # Compare entire receipts and audit rows, including generated IDs and timestamps.
    rnd = random.Random(seed)
    with ExitStack() as stack:
        stack.enter_context(patch.object(uuid, "uuid4", lambda: uuid.UUID(int=rnd.getrandbits(128), version=4)))
        original = model.now_iso
        for name, module in list(sys.modules.items()):
            if name.startswith("ledger_core.") and getattr(module, "now_iso", None) is original:
                stack.enter_context(patch.object(module, "now_iso", lambda: NOW))
        yield


def fixture(root, count):
    """One synthetic import operation, not 5,000 individual snapshots."""
    path = root / "seed/ledger.json"
    bind_file(path)
    with redirect_stdout(io.StringIO()):
        ledger_tool.main(["init", "--ledger", str(path), "--git-mode", "local"])
    ctx = cli(path, ["context", "--task", "record"])
    if ctx["revision"] != 1 or ctx["schema_version"] != 2 or not ctx["profile_present"]:
        raise ValueError("Expected clean version 2 seed")
    ledger = repository.load(path)
    ledger.profile_override = dict(ctx["profile"], defaults={"account_id": "acc_bank"})
    ledger.profile_text += "仅合成测试。\n"
    ledger.runtime["custom_fields"]["x_member"] = dict(type="string", description="合成成员", affects_totals=False)
    ledger["budgets"] = [dict(id="b", month=MONTH, category="餐饮", amount=1800)]
    ledger["imports"] = [dict(id="seed", provider="synthetic", count=count)]
    ledger["accounts"][3].update(opening_balance=2000.01, opening_confirmed=True)
    end = datetime.fromisoformat("2026-10-30T23:00:00+08:00")
    for i in range(count):
        # Spread one year over a fixed number of rows, plus linked edge cases.
        day = (end - timedelta(minutes=i * 105)).isoformat()
        kind = ("expense", "expense", "expense", "income", "transfer")[i % 5]
        category = {"income": "收入", "transfer": "转账"}.get(kind, ("交通", "外食", "买菜")[i % 3])
        row = dict(id=f"seed{i}", occurred_at=day, type=kind, category=category, currency="CNY",
                   account_id=("acc_bank", "acc_cash", "acc_credit")[i % 3], amount=(i * 13 + 3) / 100,
                   merchant=f"合成商店{i % 43}", source="manual", x_member="乙" if i % 2 else "甲",
                   tags=["日用"], sources=[{"provider": "synthetic", "transaction_id": f"src{i}"}])
        if kind == "transfer":
            row.update(to_account_id="acc_wechat")
        if i == 0:
            row.update(type="refund", relation="refund", related_transaction_id="seed1", amount=0.01)
        if i == 2:
            row.update(advance="open")
        if i == 5:
            row.update(confidence=0.42)
        if i == 6:
            row.update(excluded_from_totals=True)
        if i == 7:
            row.update(type="expense", amount=4.51, relation="writeoff", related_transaction_id="seed10",
                       category="坏账损失", balance_effect=False)
        if i == 8:
            row.update(type="income", amount=1.01, relation="repayment", related_transaction_id="seed10")
        if i == 10:
            row.update(advance="written_off", amount=5.52, writeoff_transaction_id="seed7",
                       written_off_amount=4.51, advance_settlements=[{"transaction_id": "seed8", "amount": 1.01}])
        ledger["transactions"].append(row)
    ledger.operation = {"id": "seed_import", "reason": "Synthetic fixture"}
    validation.validate(ledger)
    repository.save(path, ledger)
    if ledger.history_status["state"] != "recorded" or history.git(path, "remote").stdout:
        raise RuntimeError("Expected isolated local history")
    return path


def make_copy(source, folder, variant):
    if variant not in VARIANTS:
        raise ValueError("Unsupported lab variant")
    sql = variant in ("scan", "index", "stats")
    dest = folder / ("ledger.db" if sql else "ledger.json")
    bind_file(dest)
    if sql:
        store.import_json(source, dest, variant)
        shutil.copytree(history.location(source), history.location(dest))
        shutil.copy2(profile.runtime_dir(source) / "git-local.json", profile.runtime_dir(dest))
    else:
        shutil.copytree(source.parent, folder)
        if variant == "split":
            with ledger_lock(dest):
                change_history.split(dest)
    return dest


def raw(path):
    if path.suffix == ".db":
        with closing(store.connect(path)) as db:
            return store.read_book(db)
    return change_history.read(path)


def command(case, ctx):
    if case in READS:
        return READS[case]
    items = ITEMS[:1] if case == "single" else ITEMS
    return ["record", "--items", json.dumps(items, ensure_ascii=False), "--original", "合成记账样本",
            "--operation-id", case, "--expected-revision", str(ctx["revision"]),
            "--context-token", ctx["write_token"], "--json"]


def cli(path, args, variant="json"):
    bind_file(path)
    out = io.StringIO()
    with ExitStack() as stack:
        if path.suffix == ".db":
            period = None
            if args[0] == "list" and "--month" in args:
                bounds = analysis.resolve_period(month=args[args.index("--month") + 1])
                period = bounds["start"], bounds["end"]
            stack.enter_context(store.Adapter(path, variant, args[0], period).bind())
        with redirect_stdout(out):
            ledger_tool.main([*args, "--ledger", str(path)])
    result = json.loads(out.getvalue())
    if args[0] == "context":
        if (result["profile_path"] != str(profile.profile_path(path)) or result["git"]["mode"] != "local"
                or result["git"].get("sync") != "manual" or not result["runtime_token"]
                or result["capabilities"]["semantics_version"] != 2):
            raise ValueError("Unexpected context")
        text = profile.profile_path(path).read_text()
        if profile.digest(text) != result["profile_token"]:
            raise ValueError("Profile does not match context")
    return result


def main():
    if sys.argv[1:] == ["_child"]:
        from measure import child
        child()
        return
    if sys.argv[1:] not in (["test"], ["bench"]):
        raise SystemExit("Choose test or bench")
    with sandbox() as root:
        with fixed_inputs("setup"):
            source = fixture(root, 5000 if sys.argv[1:] == ["bench"] else 40)
        if sys.argv[1:] == ["test"]:
            from regression import Suite
            Suite.source = source
            result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Suite))
            if not result.wasSuccessful():
                raise SystemExit(1)
        else:
            from measure import run
            run(source)


if __name__ == "__main__":
    sys.modules["lab"] = sys.modules[__name__]
    main()
