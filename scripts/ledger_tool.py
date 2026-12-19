#!/usr/bin/env python3
"""Argument parsing only; business services live in ledger_core."""
import argparse
import json
import sys
from ledger_core.adapters import commands
from ledger_core.domain import vocabulary


def add_common_tx_flags(parser, *, require_type=False, source_default=None, include_text=False):
    parser.add_argument("--amount", default=None)
    if include_text:
        parser.add_argument("--text", default=None, help="Parse casual text, possibly multiple items")
    parser.add_argument("--type", default=None, choices=sorted(vocabulary.VALID_TYPES), required=require_type)
    parser.add_argument("--currency", default=None)
    parser.add_argument("--category", default=None)
    parser.add_argument("--merchant", default=None)
    parser.add_argument("--note", default=None)
    parser.add_argument("--date", default=None)
    parser.add_argument("--occurred-at", default=None)
    parser.add_argument("--source", default=source_default, choices=sorted(vocabulary.VALID_SOURCES))
    parser.add_argument("--confidence", type=float, default=None)
    parser.add_argument("--tags", default=None)
    parser.add_argument("--attachment", default=None)
    parser.add_argument("--method", default=None, choices=sorted(vocabulary.VALID_METHODS))
    parser.add_argument("--account", default=None)
    parser.add_argument("--to-account", dest="to_account", default=None)
    parser.add_argument("--related-id", dest="related_transaction_id", default=None)
    parser.add_argument("--relation", choices=["refund", "reimbursement", "repayment", "split"], default=None)
    parser.add_argument("--remember", action="store_true", help="Save an explicit merchant preference")
    parser.add_argument("--exclude-from-totals", action="store_true", help="Keep the row but exclude it from financial totals")
    parser.add_argument("--include-in-totals", action="store_true", help="Override a learned exclusion and count the row in totals")
    # Plain-language aliases, so the agent does not have to speak in storage terms.
    parser.add_argument("--not-mine", action="store_true", help="Not my spending: keep the row but leave it out of totals")
    parser.add_argument("--advance", nargs="?", const="open", choices=list(vocabulary.VALID_ADVANCE_STATES), default=None,
                        help="Money expected back (垫付/借出). Defaults to open")

def add_filter_flags(parser, *, limit=None, json_flag=False, compare=False):
    parser.add_argument("--ledger", required=True)
    parser.add_argument("--month", default=None, help="YYYY-MM")
    parser.add_argument("--range", default=None, choices=list(vocabulary.RANGE_PRESETS))
    parser.add_argument("--start", default=None, help="YYYY-MM-DD")
    parser.add_argument("--end", default=None, help="YYYY-MM-DD")
    parser.add_argument("--query", default=None)
    parser.add_argument("--type", default=None, choices=sorted(vocabulary.VALID_TYPES))
    parser.add_argument("--category", default=None)
    parser.add_argument("--method", default=None, choices=sorted(vocabulary.VALID_METHODS))
    parser.add_argument("--account", default=None, help="Filter by account id or name")
    parser.add_argument("--member", default=None, help="Filter by explicitly recorded x_member; does not infer account ownership")
    if json_flag:
        parser.add_argument("--json", action="store_true")
    if compare:
        parser.add_argument("--compare", action="store_true", help="Compare with the previous equal period")
    if limit is not None:
        parser.add_argument("--limit", type=int, default=limit)

def allocation_list(value):
    rows = json.loads(value)
    if not isinstance(rows, list):
        raise argparse.ArgumentTypeError("Expected a JSON list")
    return rows


def request_command(args):
    from ledger_core.services.business import execute, RequestError
    try:
        body = json.loads(args.input if args.input is not None else sys.stdin.read())
        if not isinstance(body, dict):
            raise RequestError("invalid_json")
        result = execute(args.ledger, body.pop("action", None), body)
    except (json.JSONDecodeError, RequestError) as exc:
        print(json.dumps(getattr(exc, "payload", {"error": "invalid_json"}), ensure_ascii=False), file=sys.stderr)
        raise SystemExit(2) from exc
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))


def build_parser():
    parser = argparse.ArgumentParser(description="Lazy Ledger JSON bookkeeping tool")
    sub = parser.add_subparsers(dest="command", required=True)
    from ledger_core.adapters.runtime_cli import add_commands
    add_commands(sub)
    from ledger_core.adapters.workflow_cli import add_commands as add_workflows
    add_workflows(sub)
    from ledger_core.adapters.extensions_cli import add_commands as add_extensions
    add_extensions(sub)

    request = sub.add_parser("request", help="Execute a structured local business request")
    request.add_argument("--ledger", required=True)
    request.add_argument("--input", help="JSON object (default: read from stdin)")
    request.set_defaults(func=request_command)

    p_init = sub.add_parser("init", help="Create an empty ledger")
    p_init.add_argument("--ledger", required=True)
    p_init.add_argument("--currency", default="CNY")
    p_init.add_argument("--force", action="store_true")
    p_init.add_argument("--git-mode", choices=["undecided", "off", "local"], default="undecided")
    p_init.set_defaults(func=commands.init_command)

    p_add = sub.add_parser("add", help="Add one or more transactions")
    p_add.add_argument("--ledger", required=True)
    add_common_tx_flags(p_add, include_text=True)
    p_add.add_argument("--id", default=None)
    p_add.add_argument("--operation-id", default=None)
    p_add.add_argument("--expected-revision", type=int, default=None)
    p_add.add_argument("--allow-duplicate", action="store_true")
    p_add.set_defaults(func=commands.add_transaction)

    p_record = sub.add_parser("record", help="Record a transaction and explain what it means")
    p_record.add_argument("--ledger", required=True)
    add_common_tx_flags(p_record, include_text=True)
    p_record.add_argument("--id", default=None)
    p_record.add_argument("--operation-id", default=None)
    p_record.add_argument("--expected-revision", type=int, default=None)
    p_record.add_argument("--context-token", help="write_token from context --task record")
    p_record.add_argument("--items", type=json.loads, default=argparse.SUPPRESS,
                          help="Resolved JSON array of independent transactions, without reparsing text")
    p_record.add_argument("--original", default=argparse.SUPPRESS, help="Original evidence for --items")
    p_record.add_argument("--save-clear", action="store_true", default=argparse.SUPPRESS,
                          help="Save independent complete rows and retain the missing amounts in this receipt")
    p_record.add_argument("--resume-operation", default=argparse.SUPPRESS,
                          help="Target an earlier record receipt by operation ID")
    p_record.add_argument("--answers", type=json.loads, default=argparse.SUPPRESS,
                          help="JSON array of missing amounts by original 1-based line")
    p_record.add_argument("--corrections", type=json.loads, default=argparse.SUPPRESS,
                          help="JSON array of amount or category corrections by original 1-based line")
    p_record.add_argument("--background-history", action="store_true",
                          help="Durably queue a local snapshot and return before Git finishes")
    p_record.add_argument("--allow-duplicate", action="store_true")
    p_record.add_argument("--json", action="store_true", help="Print the full payload instead of the reply")
    p_record.set_defaults(func=commands.record_command)

    p_parse = sub.add_parser("parse", help="Preview casual text without writing")
    p_parse.add_argument("--text", required=True)
    p_parse.add_argument("--ledger", default=None)
    p_parse.add_argument("--currency", default="CNY")
    p_parse.add_argument("--source", default="text", choices=sorted(vocabulary.VALID_SOURCES))
    p_parse.set_defaults(func=commands.parse_command)

    p_update = sub.add_parser("update", help="Update one transaction by id")
    p_update.add_argument("--ledger", required=True)
    p_update.add_argument("--id", required=True)
    add_common_tx_flags(p_update)
    p_update.add_argument("--operation-id")
    p_update.add_argument("--expected-revision", type=int)
    p_update.add_argument("--context-token")
    p_update.add_argument("--splits", type=allocation_list, help="Replace the work transfer allocation list")
    p_update.add_argument("--custody-settlements", type=allocation_list, help="Append new custody links only")
    p_update.set_defaults(func=commands.update_command)

    p_delete = sub.add_parser("delete", help="Delete one transaction by id")
    p_delete.add_argument("--ledger", required=True)
    p_delete.add_argument("--id", required=True)
    p_delete.add_argument("--yes", action="store_true")
    p_delete.set_defaults(func=commands.delete_command)

    p_summary = sub.add_parser("summary", help="Summarize spending with category, merchant, and comparison")
    add_filter_flags(p_summary, json_flag=True, compare=True)
    p_summary.set_defaults(func=commands.summary_command)

    p_show = sub.add_parser("show", help="Human-readable markdown summary for chat")
    add_filter_flags(p_show, json_flag=True, compare=True)
    p_show.set_defaults(func=commands.show_command)

    p_bill = sub.add_parser("bill", help="Monthly statement: facts plus an AI-written letter")
    bill_sub = p_bill.add_subparsers(dest="bill_command", required=True)
    p_bill_show = bill_sub.add_parser("show", help="Facts and saved letter for one month")
    p_bill_show.add_argument("--ledger", required=True)
    p_bill_show.add_argument("--month", default=None, help="YYYY-MM")
    p_bill_show.add_argument("--json", action="store_true")
    p_bill_show.set_defaults(func=commands.bill_show_command)
    p_bill_list = bill_sub.add_parser("list", help="List saved monthly bills")
    p_bill_list.add_argument("--ledger", required=True)
    p_bill_list.add_argument("--json", action="store_true")
    p_bill_list.set_defaults(func=commands.bill_list_command)
    p_bill_save = bill_sub.add_parser("save", help="Save the AI-written monthly letter")
    p_bill_save.add_argument("--ledger", required=True)
    p_bill_save.add_argument("--month", default=None, help="YYYY-MM")
    p_bill_save.add_argument("--title", default=None)
    p_bill_save.add_argument("--body", required=True)
    p_bill_save.set_defaults(func=commands.bill_save_command)
    p_bill_render = bill_sub.add_parser("render", help="Write a standalone Canvas HTML bill")
    p_bill_render.add_argument("--ledger", required=True)
    p_bill_render.add_argument("--month", default=None, help="YYYY-MM")
    p_bill_render.add_argument("--output", default=None, help="Defaults to {ledger-stem}-bill-YYYY-MM.html")
    p_bill_render.add_argument("--template", default=None)
    p_bill_render.set_defaults(func=commands.bill_render_command)

    p_list = sub.add_parser("list", help="List transactions")
    add_filter_flags(p_list, limit=20, json_flag=True)
    p_list.set_defaults(func=commands.list_command)

    p_recent = sub.add_parser("recent", help="List recent transactions")
    add_filter_flags(p_recent, limit=5, json_flag=True)
    p_recent.set_defaults(func=commands.recent_command)

    p_find = sub.add_parser("find", help="Find a transaction from casual text or query")
    add_filter_flags(p_find, limit=10, json_flag=True)
    p_find.add_argument("--text", default=None)
    p_find.add_argument("--currency", default=None)
    p_find.set_defaults(func=commands.find_command)

    p_prefer = sub.add_parser("prefer", help="Remember merchant category or alias")
    p_prefer.add_argument("--ledger", required=True)
    p_prefer.add_argument("--merchant", default=None)
    p_prefer.add_argument("--category", default=None)
    p_prefer.add_argument("--alias", default=None)
    p_prefer.set_defaults(func=commands.prefer_command)

    p_category = sub.add_parser("category", help="List or define categories")
    cat = p_category.add_subparsers(dest="category_command", required=True)
    p_cat_list = cat.add_parser("list", help="List custom categories")
    p_cat_list.add_argument("--ledger", required=True)
    p_cat_list.add_argument("--json", action="store_true")
    p_cat_list.set_defaults(func=commands.category_list_command)
    p_cat_set = cat.add_parser("set", help="Create, rename, or reparent a category")
    p_cat_set.add_argument("--ledger", required=True)
    p_cat_set.add_argument("--name", required=True)
    p_cat_set.add_argument("--old-name", dest="old_name", default=None)
    p_cat_set.add_argument("--icon", default=None)
    p_cat_set.add_argument("--parent", default=None)
    p_cat_set.set_defaults(func=commands.category_set_command)

    p_review = sub.add_parser("review", help="Persisted review queue for data-quality findings")
    rev = p_review.add_subparsers(dest="review_command", required=True)
    p_rev_refresh = rev.add_parser("refresh", help="Scan the ledger and add new findings to the queue")
    p_rev_refresh.add_argument("--ledger", required=True)
    p_rev_refresh.add_argument("--json", action="store_true")
    p_rev_refresh.set_defaults(func=commands.review_refresh_command)
    p_rev_next = rev.add_parser("next", help="Show the highest-priority open finding")
    p_rev_next.add_argument("--ledger", required=True)
    p_rev_next.add_argument("--json", action="store_true")
    p_rev_next.set_defaults(func=commands.review_next_command)
    p_rev_notify = rev.add_parser("notifications", help="Read unacknowledged findings; acknowledge only after delivery")
    p_rev_notify.add_argument("--ledger", required=True)
    p_rev_notify.add_argument("--ack", help="Previously delivered JSON receipt")
    p_rev_notify.set_defaults(func=commands.review_notifications_command)
    p_rev_resolve = rev.add_parser("resolve", help="Mark a finding as handled")
    p_rev_resolve.add_argument("--ledger", required=True)
    p_rev_resolve.add_argument("--id", required=True)
    p_rev_resolve.add_argument("--code", default=None, help="Finding code when --id is a transaction; omit when --id is the full finding key")
    p_rev_resolve.add_argument("--note", default=None)
    p_rev_resolve.add_argument("--status", choices=["open", "waiting", "resolved", "dismissed", "snoozed"], default="resolved")
    p_rev_resolve.add_argument("--until", help="Snooze through YYYY-MM-DD")
    p_rev_resolve.set_defaults(func=commands.review_resolve_command)

    p_adv = sub.add_parser("advance", help="List, settle, or write off money owed back")
    adv = p_adv.add_subparsers(dest="advance_command", required=True)
    p_adv_list = adv.add_parser("list", help="Show advances still owed")
    p_adv_list.add_argument("--ledger", required=True)
    p_adv_list.add_argument("--all", action="store_true", help="Include settled and written-off advances")
    p_adv_list.add_argument("--json", action="store_true")
    p_adv_list.set_defaults(func=commands.advance_list_command)
    p_adv_settle = adv.add_parser("settle", help="Mark an advance as paid back")
    p_adv_settle.add_argument("--ledger", required=True)
    p_adv_settle.add_argument("--id", required=True)
    p_adv_settle.add_argument("--by", default=None, help="Transaction id of the repayment income row")
    p_adv_settle.set_defaults(func=commands.advance_settle_command)
    p_adv_writeoff = adv.add_parser("writeoff", help="Give up on an advance that will not be repaid")
    p_adv_writeoff.add_argument("--ledger", required=True)
    p_adv_writeoff.add_argument("--id", required=True)
    p_adv_writeoff.add_argument("--date", default=None)
    p_adv_writeoff.set_defaults(func=commands.advance_writeoff_command)

    p_habit = sub.add_parser("habit", help="Summarize usage habits from the ledger")
    hab = p_habit.add_subparsers(dest="habit_command", required=True)
    p_hab_list = hab.add_parser("list", help="Show the usage portrait used when recording")
    p_hab_list.add_argument("--ledger", required=True)
    p_hab_list.add_argument("--json", action="store_true")
    p_hab_list.set_defaults(func=commands.habit_list_command)
    p_hab_profile = hab.add_parser("profile", help="Refresh or write the usage portrait")
    p_hab_profile.add_argument("--ledger", required=True)
    p_hab_profile.add_argument("--json", action="store_true")
    p_hab_profile.add_argument("--summary", default=None, help="Optional 2-4 sentence portrait written by the agent")
    p_hab_profile.set_defaults(func=commands.habit_profile_command)
    p_hab_memory = hab.add_parser("memory", help="Write the periodic habit memory markdown next to the ledger")
    p_hab_memory.add_argument("--ledger", required=True)
    p_hab_memory.add_argument("--summary", default=None, help="Optional 2-4 sentence portrait written by the agent")
    p_hab_memory.set_defaults(func=commands.habit_memory_command)
    p_hab_set = hab.add_parser("set", help="Remember an explicit user rule")
    p_hab_set.add_argument("--ledger", required=True)
    p_hab_set.add_argument("--phrase", default=None)
    p_hab_set.add_argument("--id", default=None)
    p_hab_set.add_argument("--amount", type=float, default=None)
    p_hab_set.add_argument("--clear-amount", action="store_true")
    p_hab_set.add_argument("--category", default=None)
    p_hab_set.add_argument("--merchant", default=None)
    p_hab_set.add_argument("--account", default=None)
    p_hab_set.add_argument("--type", default=None, choices=sorted(vocabulary.VALID_TYPES))
    p_hab_set.add_argument("--method", default=None, choices=sorted(vocabulary.VALID_METHODS))
    p_hab_set.add_argument("--pin", action="store_true")
    p_hab_set.add_argument("--unpin", action="store_true")
    p_hab_set.set_defaults(func=commands.habit_set_command)
    p_hab_del = hab.add_parser("delete", help="Delete a habit by id or phrase")
    p_hab_del.add_argument("--ledger", required=True)
    p_hab_del.add_argument("--id", default=None)
    p_hab_del.add_argument("--phrase", default=None)
    p_hab_del.set_defaults(func=commands.habit_delete_command)
    p_hab_rebuild = hab.add_parser("rebuild", help="Rebuild learned habits from existing transactions")
    p_hab_rebuild.add_argument("--ledger", required=True)
    p_hab_rebuild.set_defaults(func=commands.habit_rebuild_command)

    p_account = sub.add_parser("account", help="List, add, or update accounts")
    acc = p_account.add_subparsers(dest="account_command", required=True)
    p_acc_list = acc.add_parser("list", help="List accounts and computed balances")
    p_acc_list.add_argument("--ledger", required=True)
    p_acc_list.add_argument("--json", action="store_true")
    p_acc_list.set_defaults(func=commands.account_list_command)
    p_acc_add = acc.add_parser("add", help="Add an account")
    p_acc_add.add_argument("--ledger", required=True)
    p_acc_add.add_argument("--name", required=True)
    p_acc_add.add_argument("--type", required=True, choices=sorted(vocabulary.VALID_ACCOUNT_TYPES))
    p_acc_add.add_argument("--role", choices=("household", "work"))
    p_acc_add.add_argument("--opening", default=None)
    p_acc_add.add_argument("--id", default=None)
    p_acc_add.add_argument("--default", action="store_true")
    p_acc_add.set_defaults(func=commands.account_add_command)
    p_acc_update = acc.add_parser("update", help="Update an account")
    p_acc_update.add_argument("--ledger", required=True)
    p_acc_update.add_argument("--id", required=True)
    p_acc_update.add_argument("--name", default=None)
    p_acc_update.add_argument("--type", default=None, choices=sorted(vocabulary.VALID_ACCOUNT_TYPES))
    p_acc_update.add_argument("--role", choices=("household", "work"))
    p_acc_update.add_argument("--opening", default=None)
    p_acc_update.add_argument("--archive", action="store_true")
    p_acc_update.add_argument("--unarchive", action="store_true")
    p_acc_update.add_argument("--default", action="store_true")
    p_acc_update.set_defaults(func=commands.account_update_command)

    p_budget = sub.add_parser("budget", help="Set or inspect monthly budgets")
    bud = p_budget.add_subparsers(dest="budget_command", required=True)
    p_bud_list = bud.add_parser("list", help="Show budget progress")
    p_bud_list.add_argument("--ledger", required=True)
    p_bud_list.add_argument("--month", default=None, help="YYYY-MM")
    p_bud_list.add_argument("--json", action="store_true")
    p_bud_list.set_defaults(func=commands.budget_list_command)
    p_bud_set = bud.add_parser("set", help="Create or replace a budget")
    p_bud_set.add_argument("--ledger", required=True)
    p_bud_set.add_argument("--amount", required=True)
    p_bud_set.add_argument("--month", default=None, help="YYYY-MM; omit for every month")
    p_bud_set.add_argument("--category", default=None, help="Omit for overall monthly spend")
    p_bud_set.set_defaults(func=commands.budget_set_command)
    p_bud_del = bud.add_parser("delete", help="Delete a budget by id")
    p_bud_del.add_argument("--ledger", required=True)
    p_bud_del.add_argument("--id", required=True)
    p_bud_del.set_defaults(func=commands.budget_delete_command)

    p_brief = sub.add_parser("brief", help="How things stand, and what needs doing")
    p_brief.add_argument("--ledger", required=True)
    for flag, kwargs in (
        ("--range", {"choices": vocabulary.RANGE_PRESETS}),
        ("--month", {}),
        ("--start", {}),
        ("--end", {}),
    ):
        p_brief.add_argument(flag, **kwargs)
    p_brief.add_argument("--compare", action="store_true", default=True)
    p_brief.add_argument("--no-compare", dest="compare", action="store_false")
    p_brief.add_argument("--json", action="store_true")
    p_brief.set_defaults(func=commands.brief_command)

    p_digest = sub.add_parser("digest", help="A report ready to forward, for scheduled runs")
    p_digest.add_argument("--ledger", required=True)
    for flag, kwargs in (
        ("--range", {"choices": vocabulary.RANGE_PRESETS}),
        ("--month", {}),
        ("--start", {}),
        ("--end", {}),
    ):
        p_digest.add_argument(flag, **kwargs)
    p_digest.add_argument("--json", action="store_true")
    p_digest.set_defaults(func=commands.digest_command)

    p_insight = sub.add_parser("insight", help="What a careful person would notice about this ledger")
    p_insight.add_argument("--ledger", required=True)
    p_insight.add_argument("--limit", type=int, default=None)
    p_insight.add_argument("--json", action="store_true")
    p_insight.set_defaults(func=commands.insight_command)

    p_doctor = sub.add_parser("doctor", help="Compatibility output for checkup --deep")
    p_doctor.add_argument("--ledger", required=True)
    p_doctor.add_argument("--json", action="store_true")
    p_doctor.set_defaults(func=commands.doctor_command)

    p_import_tsv = sub.add_parser("import-tsv", help="Import multiple transactions from a TSV file")
    p_import_tsv.add_argument("--ledger", required=True)
    p_import_tsv.add_argument("--input", required=True)
    p_import_tsv.add_argument("--currency", default=None)
    p_import_tsv.add_argument("--allow-duplicate", action="store_true")
    p_import_tsv.add_argument("--confirmed-image", action="store_true")
    p_import_tsv.set_defaults(func=commands.import_tsv_command)

    p_export = sub.add_parser("export", help="Export filtered transactions as CSV or JSON")
    add_filter_flags(p_export)
    p_export.add_argument("--format", default="csv", choices=["csv", "json"])
    p_export.add_argument("--output", default=None)
    p_export.set_defaults(func=commands.export_command)

    p_backup = sub.add_parser("backup", help="Copy the ledger JSON to a timestamped backup")
    p_backup.add_argument("--ledger", required=True)
    p_backup.add_argument("--output", default=None)
    p_backup.add_argument("--force", action="store_true", help="Overwrite an explicit --output file")
    p_backup.set_defaults(func=commands.backup_command)

    p_render = sub.add_parser("render", help="Generate an optional read-only HTML report")
    p_render.add_argument("--ledger", required=True)
    p_render.add_argument("--output", required=True)
    p_render.add_argument("--template", default=None)
    p_render.set_defaults(func=commands.render_command)

    p_serve = sub.add_parser("serve", help="Serve the local ledger, reports and HTTP API")
    p_serve.add_argument("--ledger", required=True)
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.add_argument("--open", action="store_true")
    p_serve.set_defaults(func=commands.serve_command)
    return parser

def main(argv=None):
    from ledger_core.services.mutations import DuplicateTransaction
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.func(args)
    except DuplicateTransaction as exc:
        print(json.dumps({"error": "likely_duplicate", "candidates": exc.candidates,
                          "message": "Likely duplicate transaction. Pass --allow-duplicate to add anyway."},
                         ensure_ascii=False, indent=2), file=sys.stderr)
        raise
    # Business writes flush after committing. A read must never drain old work.
    subcommand = getattr(args, args.command + "_command", getattr(args, "action", None))
    maintenance_write = (args.command, subcommand) in {
        ("profile", "apply"), ("schema", "register"), ("advance", "settle"), ("advance", "writeoff"),
        ("review", "refresh"), ("review", "resolve"), ("habit", "rebuild"),
        ("proposal", "commit"), ("import", "commit"),
    } or args.command in {"prefer", "import-tsv"} or (
        args.command in {"proposal", "metadata-migrate", "migrate"} and getattr(args, "apply", False))
    if maintenance_write:
        from ledger_core.services.history import flush_auto_sync
        result = flush_auto_sync(args.ledger)
        if result:
            print("Git sync: " + result.get("state", "pending"), file=sys.stderr)

if __name__ == "__main__":
    main()
