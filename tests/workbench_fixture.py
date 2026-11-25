"""Create an isolated ledger and frozen report for the workbench browser tests."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ledger_core.services import proposals, reports
from ledger_core.storage import repository


def generate(folder):
    folder = Path(folder)
    ledger_path = folder / "fixture.json"
    repository.save(ledger_path, repository.load(ledger_path))
    account = {
        "id": "acc_fixture_cash",
        "name": "测试储蓄卡",
        "type": "bank",
        "currency": "CNY",
        "opening_balance": 2000,
        "opening_confirmed": True,
    }
    operations = [{"action": "add", "collection": "accounts", "after": account}]
    operations.extend(
        {"action": "add", "collection": "accounts", "after": {
            "id": account_id, "name": name, "type": kind, "currency": "CNY",
            "opening_balance": opening, "opening_confirmed": True,
        }}
        for account_id, name, kind, opening in (
            ("acc_icbc_work", "测试工作账户", "bank", 500),
            ("acc_family_baobao", "测试家庭账户", "other", 900),
            ("acc_fixture_credit", "测试信用卡", "credit", -20.01),
        )
    )
    for number in range(1, 61):
        provider = "wechat" if number <= 55 else "alipay"
        row = {
            "id": f"tx_fixture_{number:02}",
            "occurred_at": f"2026-10-{(number + 1) // 2:02}T12:{34 if number % 2 else 35}:56+08:00",
            "type": "expense",
            "merchant": f"午餐商户 {number:02}",
            "category": "餐饮",
            "amount": 12.35,
            "method": provider,
            "account_id": account["id"],
            "source": "statement",
            "sources": [{"provider": provider, "transaction_id": f"{provider}-fixture-{number:02}", "row": number}],
        }
        if number == 1:
            row["note"] = "<strong>合成备注</strong>"
        operations.append({"action": "add", "after": row})
    operations.extend([
        {
            "action": "add",
            "after": {
                "id": "tx_fixture_november",
                "occurred_at": "2026-11-04T15:59:20+08:00",
                "type": "expense",
                "amount": 22.45,
                "category": "交通",
                "merchant": "十一月交通",
                "account_id": account["id"],
            },
        },
        *[
            {
                "action": "add",
                "after": {
                    "id": f"tx_fixture_report_{kind}",
                    "occurred_at": f"2026-11-{day}T14:00:00+08:00",
                    "type": kind,
                    "amount": amount,
                    "category": category,
                    "merchant": merchant,
                    "account_id": account_id,
                    **({"to_account_id": "acc_cash"} if kind == "transfer" else {}),
                },
            }
            for kind, day, amount, category, merchant, account_id in (
                ("income", "04", 100, "工资收入", "十一月收入", account["id"]),
                ("expense", "05", 12.55, "餐饮", "十一月餐饮", "acc_cash"),
                ("refund", "05", 5, "交通", "十一月退款", account["id"]),
                ("transfer", "05", 40, "账户调拨", "十一月调拨", account["id"]),
            )
        ],
        {
            "action": "add",
            "collection": "budgets",
            "after": {"id": "budget_fixture_food", "month": "2026-10", "category": "餐饮", "amount": 1000},
        },
        {
            "action": "add",
            "collection": "imports",
            "after": {
                "id": "wechat_import_fixture",
                "provider": "wechat",
                "count": 55,
                "coverage": {"start": "2026-10-01", "end": "2026-10-28"},
            },
        },
        {
            "action": "add",
            "collection": "imports",
            "after": {
                "id": "balance_fixture",
                "observed_on": "2026-11-04",
                "provider": "user-confirmed-balance-observation",
                "observations": [{
                    "account_id": account["id"],
                    "reported_balance": "87.65",
                    "scope": "测试银行确认余额",
                    "scope_confirmed": True,
                    "book_minus_reported": "1248.90",
                    "reconciliation": {"state": "unresolved"},
                }, {
                    "account_id": "acc_fixture_credit",
                    "reported_balance": "-20.01",
                    "scope": "测试信用卡确认余额",
                    "scope_confirmed": True,
                    "book_balance": "-18.01",
                    "book_minus_reported": "2.00",
                }],
            },
        },
    ])
    proposal = proposals.prepare(ledger_path, {"reason": "Synthetic workbench fixture", "operations": operations})
    proposals.commit(ledger_path, proposal)
    report = reports.build(ledger_path, start="2026-10-01", end="2026-10-31")
    (folder / "frozen.html").write_text(reports.render(report, "openui"), encoding="utf-8")


if __name__ == "__main__":
    generate(sys.argv[1])
