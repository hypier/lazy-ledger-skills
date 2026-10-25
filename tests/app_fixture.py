"""Synthetic local-app fixture. All output lives in the supplied test directory."""
import sys
from datetime import date
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ledger_core.storage import repository
from ledger_core.services import proposals


def generate(folder):
    path = Path(folder) / "示例账本.json"
    ledger = repository.load(path)
    ledger["accounts"] = [
        {"id":"cash", "name":"日常现金", "type":"cash", "opening_balance":1000, "opening_confirmed":True},
        {"id":"bank", "name":"工资卡", "type":"bank", "opening_balance":5000, "opening_confirmed":True}]
    repository.save(path, ledger)
    today = date.today().isoformat()
    rows = [
        ("income", 12800, "收入", "十月工资", "bank"),
        ("expense", 28, "餐饮", "巷口面馆", "cash"),
        ("expense", 368, "购物", "周末的书店", "bank"),
        ("expense", 36, "交通", "下班回家", "cash"),
        ("expense", 128, "餐饮", "和朋友的晚餐", "bank"),
        ("expense", 18, "餐饮", "一杯咖啡", "cash")]
    operations = [{"action":"add", "after":{"type":kind, "amount":amount, "category":category,
        "merchant":merchant, "account":account, "occurred_at":today}}
        for kind, amount, category, merchant, account in rows]
    proposals.commit(path, proposals.prepare(path, {"reason":"Synthetic application fixture", "operations":operations}))
    return path


if __name__ == "__main__":
    print(generate(sys.argv[1]))
