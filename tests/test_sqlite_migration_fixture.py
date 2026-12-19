"""Generate only fictional records. No file is opened except an explicit new output."""
from hashlib import sha256
import json
from pathlib import Path

W = "acc_icbc_work"
FILE = "a" * 64
PROFILE = dict(version=1, defaults={"account_id": "H"}, merchant_aliases={"A-kiosk": "kiosk"},
               merchant_categories={"kiosk": "snack"}, communication={}, goals=[],
               habits=[dict(phrase="tap", account_id="H", amount="3.17", amount_locked=True,
                            enabled=True, expires_on="2033-02-10"),
                       dict(phrase="old", amount="2.01", amount_locked=False)])
RUNTIME = dict(version=1, schema_version=2, semantics_version=2, profile_version=1,
               extensions=[], custom_fields={})


def tx(key, kind, amount, day, account="H", **kwargs):
    return dict(id=key, type=kind, amount=amount, occurred_at="2032-" + day, account_id=account,
                source="manual", **kwargs)


def settlement(key, amount, part="C"):
    return dict(incoming_id=key, split_id=part, amount=amount)


def observation(amount, hour):
    return dict(provider="user-confirmed-balance-observation", observed_on="2032-11-30",
                recorded_at=f"2032-12-02T{hour}:01:02+08:00", observations=[
                    dict(account_id="H", scope_confirmed=True, scope="combined", reported_balance=amount,
                         cash_scope="account", confirmed_cash_balance="121.00")])


def package():
    from copy import deepcopy
    profile = deepcopy(PROFILE)
    profile["reporting"] = dict(version=1, income_label="basis", income_adjustments=[
        dict(id="gain", member="one", sign=1, label="gain",
             match=dict(type="transfer", category="settlement", account_id=W)),
        dict(id="deduct", member="two", sign=-1, label="deduct",
             match=dict(type="expense", category="adjust", excluded_from_totals=True),
             not_match=dict(account_id=W, to_account_id="K")),
        dict(id="recover", member="two", sign=1, label="recover",
             match=dict(type="refund", category="undo", excluded_from_totals=True))])
    rows = [
        tx("move", "transfer", 1, "11-02", to_account_id="K"),
        tx("sale", "expense", "3.17", "11-03T09:21:05.125+08:00", payment_channel="wechat",
           category="snack", method="card", wechat_transaction_id="0001", wechat_merchant_order_id="0001",
           derived_ref="weak", merchant="kiosk", x_member="one",
           sources=[dict(provider="wechat", transaction_id="0001", file_hash=FILE, row=2)]),
        tx("bank", "expense", "3.17", "11-04", credit_statement_ref="0001"),
        tx("credit", "refund", "0.50", "11-07", x_member="one", relation="refund",
           related_transaction_id="bank", alipay_transaction_id="0002"),
        tx("unknown", "expense", "0.02", "11-09", None),
        tx("shift", "income", "2.00", "10-31T16:01:03Z", "K"),
        tx("work", "transfer", "9.00", "11-10", W, to_account_id="H", category="settlement",
           x_member="one", splits=[dict(id="a", kind="income", amount="3", member_id="two"),
                                  dict(id="b", kind="income", amount="1", member_id="未分配"),
                                  dict(id="C", kind="custody", amount="5")]),
        tx("pay", "expense", "3.20", "11-11", custody_settlements=[settlement("older", "2")],
           category="snack", x_member="two"),
        tx("return", "transfer", "3.00", "12-07", to_account_id=W,
           custody_settlements=[settlement("work", "3")]),
        tx("gain", "transfer", "1.20", "12-11", W, to_account_id="H", category="settlement"),
        tx("cut", "expense", "0.20", "12-14", excluded_from_totals=True, category="adjust"),
        tx("recover", "refund", "0.10", "12-16", excluded_from_totals=True, category="undo",
           relation="refund", related_transaction_id="cut"),
        tx("advance", "expense", "7.50", "11-21", advance="written_off",
           advance_settlements=[dict(transaction_id="repaid", amount=6)],
           writeoff_transaction_id="loss", written_off_amount="1.50"),
        tx("repaid", "income", "6.00", "11-22", related_transaction_id="advance", relation="reimbursement"),
        tx("loss", "expense", "1.50", "12-09", None, balance_effect=False,
           relation="writeoff", related_transaction_id="advance", category="loss"),
        tx("late", "income", "0.01", "12-23T12:00:00+08:00", "K")]
    shard = json.dumps(dict(id="old", revision=1, changes=[])) + "\n"
    digest = sha256(shard.encode()).hexdigest()
    imports = [observation("125.00", "11"), observation("123.00", "09"),
               dict(provider="wechat", file_hash=FILE, count=2, source_total="4.17",
                    coverage=dict(min="2032-11-03", max="2032-11-05"), reconciliation=[
                        dict(line=2, state="new", source_id="0001", day="2032-11-03", amount="3.17",
                             type="expense", account_id="H", source_type="expense"),
                        dict(line=3, state="excluded", day="2032-11-05", amount="1.00",
                             type="income", source_type="income")])]
    ledger = dict(store="lazy-ledger-docs", store_version=1, ledger_id="v2-demo", schema_version=2,
                  revision=1, currency="CNY", accounts=[
                      dict(id="H", name="home", type="bank", opening_balance="100", opening_confirmed=True),
                      dict(id="K", name="cash", type="cash"), dict(id=W, name="business", type="bank"),
                      dict(id="retired", name="prior", type="credit", archived=True, opening_balance="-2.00")],
                  transactions=rows, categories=[dict(name="snack", parent="food")],
                  budgets=[dict(amount="35"), dict(category="food", amount="5"),
                           dict(month="2032-11", category="food", amount="7.25")],
                  habits=[dict(source="observed", phrase="ignored")], bills=[], review_queue=[],
                  changes=dict(storage="sha256-json-v1", files=[digest]), imports=imports,
                  identity_aliases={"older": "old", "old": "work"},
                  operations={"old": dict(request_hash="d" * 64, result={})})
    facts = dict(members={"M1": "one", "M2": "two"}, member_ids={"one": "M1", "two": "M2"},
                 accounts={"H": dict(role="household", owner_id="M1", recon_group="pair"),
                           "K": dict(role="household", owner_id=None, recon_group="pair"),
                           "retired": dict(role="household", owner_id=None),
                           W: dict(role="work", owner_id=None)},
                 work_sources={W: W, "external": None}, scopes={"combined": ["K", "H"]},
                 rows={k: dict(work_source=W) for k in ("work", "gain", "pay", "return", "cut", "recover")},
                 merge={"bank": "sale"}, issuer_domains={"bank": {"credit": "issuer1"}},
                 changes=["merge:bank", "day:shift", "archive:retired", "role:" + W])
    facts["rows"]["late"] = dict(time="2032-12-23")
    facts["rows"]["recover"]["refund"] = [dict(part="main", amount="0.10", member_id="M2")]
    return dict(format="lazy-ledger-v2-synthetic-1", ledger=ledger, book_id="demo", tz="Asia/Shanghai",
                runtime=deepcopy(RUNTIME), profile=profile, history={digest: shard}, confirmed=facts)


def external():
    pkg = package()
    book, facts = pkg["ledger"], pkg["confirmed"]
    book.update(identity_aliases={}, imports=[], transactions=[
        tx("incoming", "income", 500, "11-05", excluded_from_totals=True,
           splits=[dict(id="C", kind="custody", amount=500)]),
        tx("pay", "expense", 200, "11-08", custody_settlements=[settlement("incoming", 200)]),
        tx("refund", "refund", 100, "12-01", relation="refund", related_transaction_id="pay"),
        tx("return", "expense", 400, "12-02", excluded_from_totals=True,
           custody_settlements=[settlement("incoming", 400)])])
    facts.update(merge={}, rows={r["id"]: dict(work_source="external") for r in book["transactions"]},
                 changes=["archive:retired", "role:" + W, "external:incoming", "refund:refund"])
    facts["rows"]["return"]["return"] = True
    facts["rows"]["refund"]["refund"] = [dict(part="pay/0", amount=100)]
    return pkg


def seal(path, pkg):
    raw = json.dumps(pkg, ensure_ascii=False, sort_keys=True).encode()
    with path.open("xb") as handle:
        handle.write(raw)
    return sha256(raw).hexdigest()


if __name__ == "__main__":
    import sys
    print(seal(Path(sys.argv[1]), package()))
