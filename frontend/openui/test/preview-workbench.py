"""Run the packaged /app with a fresh synthetic household. No arguments, no existing book."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]


def isolate(folder, book):
    os.environ.clear()
    os.environ.update(
        HOME=str(folder), TMPDIR=str(folder), XDG_CONFIG_HOME=str(folder / "config"),
        XDG_CACHE_HOME=str(folder / "cache"), PATH=os.pathsep.join((str(Path(sys.executable).parent), os.defpath)),
        LANG="en_US.UTF-8", TZ="Asia/Shanghai", LAZY_LEDGER_HOME=str(folder), LAZY_LEDGER_FILE=str(book),
        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="file",
        PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1", DO_NOT_TRACK="1", OPENUI_TELEMETRY_DISABLED="1",
    )
    os.chdir(folder)
    tempfile.tempdir = str(folder)
    sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]

    def local_only(event, args):
        if event in {"socket.connect", "socket.getaddrinfo"}:
            raise PermissionError("Preview does not initiate network connections")
        if event == "socket.bind" and args[1][0] != "127.0.0.1":
            raise PermissionError("Preview is IPv4 loopback only")

    sys.addaudithook(local_only)


def seed(book):
    from ledger_core.services import business, proposals
    from workbench_fixture import generate

    generate(book.parent)
    operations = []
    categories = [
        ("外食", "小馆午餐"), ("物业", "公寓物业"), ("服饰", "换季衣物"), ("交通", "城际列车"),
        ("娱乐", "周末电影"), ("教育", "书店"), ("医疗", "社区门诊"), ("软件服务", "云端空间"),
    ]

    def add(date, category, merchant, amount, kind="expense", **fields):
        operations.append({"action": "add", "after": {
            "occurred_at": date, "type": kind, "account_id": "acc_fixture_cash",
            "category": category, "merchant": merchant, "amount": amount, **fields,
        }})

    for month, amounts in [
        ("2026-11", [145, 690, 72, 156, 79, 42, 65, 436, 275, 337, 64, 115, 286, 120, 153, 167, 58, 174, 266]),
        ("2026-12", [208, 81, 392, 320, 48, 174, 67, 62, 184, 1210, 549, 119, 268, 121, 73, 31, 262, 178, 305]),
    ]:
        for day, amount in enumerate(amounts, 1):
            category, merchant = categories[(day - 1) % len(categories)]
            add(f"{month}-{day:02}", category, merchant, amount + 0.25)
        add(month + "-01", "工资收入", "合成工资", 12500, "income")
    add("2025-12-02", "交通", "上年交通", 300)
    add("2026-12-03", "买菜", "市集", 85.60)
    add("2026-12-07", "账户调拨", "现金取款", 200, "transfer", to_account_id="acc_cash")
    add("2026-12-16", "服饰", "退货", 82.40, "refund")
    add("2026-12-18", "微信转账支出（待分类）", "待核商户", 46.80)
    proposals.commit(book, proposals.prepare(book, {"reason": "Synthetic preview", "operations": operations}))

    def write(action, params):
        view = business.execute(book, "workbench", {})
        business.execute(book, action, {**params, "expected_revision": view["revision"], "context_token": view["write_token"]})

    for i, (category, amount) in enumerate([(None, 8200), ("餐饮", 900), ("外食", 730), ("交通", 650)]):
        write("set_budget", {
            "month": "2026-12", "amount": amount, "operation_id": f"preview-budget-{i}",
            **({"category": category} if category else {}),
        })
    write("save_bill", {"month": "2026-12", "title": "合成家庭月报",
                                        "body": "本月样本含购物退款、内部转账和待核对流水。", "operation_id": "preview-bill"})


def main():
    if len(sys.argv) != 1:
        raise SystemExit("This preview only creates a new temporary book")
    with tempfile.TemporaryDirectory(prefix="lazy-ledger-v5-", dir="/tmp") as directory:
        folder = Path(directory).resolve()
        book = folder / "fixture.json"
        isolate(folder, book)
        from ledger_core.adapters.runtime_cli import context
        from ledger_server import run_server

        subprocess.run([sys.executable, "-sB", str(ROOT / "scripts/ledger_tool.py"), "init",
                        "--ledger", str(book), "--git-mode", "off"], check=True, stdout=subprocess.DEVNULL)

        def verify():
            state = context(book, "record")
            profile = folder / "fixture-runtime" / "user-profile.md"
            if (book.resolve(strict=True) != book or profile.resolve(strict=True) != profile or
                    state["profile_path"] != str(profile) or state["git"]["mode"] != "off"):
                raise SystemExit("Cannot verify preview isolation")
            return state

        verify()
        seed(book)
        state = verify()
        print(json.dumps({"pid": os.getpid(), "profile": state["profile_path"], "git": state["git"]["mode"],
                          "transactions": state["coverage"]["transactions"], "revision": state["revision"]}), flush=True)
        run_server(book, host="127.0.0.1", port=0)


if __name__ == "__main__":
    main()
