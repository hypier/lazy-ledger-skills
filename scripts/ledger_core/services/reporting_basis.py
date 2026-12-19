"""Income evidence from explicit splits, profile rules and ordinary receipts."""
from collections import defaultdict
from copy import deepcopy
from ..domain.money import decimal_amount, money_sum
from ..domain.metrics import income_splits, remaining_payment, summarize, pct_change
from ..domain.semantics import counts_as

FIELDS = {'type', 'category', 'account_id', 'to_account_id', 'excluded_from_totals'}
WORK_ADJUSTMENT_CATEGORIES = {"工作资金调拨", "工作资金代管", "工作走账", "工作走账退款"}

def validate(config):
    if not isinstance(config, dict) or config.get('version') != 1:
        raise ValueError('Unsupported reporting basis version')
    if not isinstance(config.get('income_label'), str) or not config['income_label'].strip():
        raise ValueError('Reporting basis requires an income label')
    rules = config.get('income_adjustments')
    if not isinstance(rules, list):
        raise ValueError('Income adjustments must be a list')
    ids = set()
    for rule in rules:
        if not isinstance(rule, dict) or not isinstance(rule.get('id'), str) or not rule['id'] or rule['id'] in ids:
            raise ValueError('Income adjustment IDs must be unique')
        ids.add(rule['id'])
        if type(rule.get('sign')) is not int or rule['sign'] not in {-1, 1}:
            raise ValueError('Income adjustment sign must be +1 or -1')
        for field in ('label', 'member'):
            if not isinstance(rule.get(field), str) or not rule[field].strip():
                raise ValueError('Income adjustment requires label and member')
        match = rule.get('match')
        if not isinstance(match, dict) or match.get('type') not in {'transfer', 'income', 'expense', 'refund'} or not match.get('category'):
            raise ValueError('Income adjustments require an explicit type and category')
        for key in ('match', 'not_match'):
            values = rule.get(key, {})
            if not isinstance(values, dict) or set(values) - FIELDS:
                raise ValueError('Unsupported income adjustment condition')
            for field, value in values.items():
                if (field == 'excluded_from_totals' and type(value) is not bool) or (field != 'excluded_from_totals' and not isinstance(value, str)):
                    raise ValueError('Invalid income adjustment condition value')
        if match['type'] != 'transfer' and match.get('excluded_from_totals') is not True:
            raise ValueError('Non-transfer adjustments must be explicitly excluded from ordinary totals')
        if rule['sign'] != (-1 if match['type'] == 'expense' else 1):
            raise ValueError('Income adjustment sign disagrees with cash direction')
    return config


def matching_rule(row, config):
    if not config or row.get('splits'):
        return None
    if row.get('custody_settlements') and (row.get('type') == 'transfer' or not remaining_payment(row)):
        return None
    matches = [r for r in config['income_adjustments']
               if all(row.get(k) == v for k, v in r['match'].items())
               and not any(row.get(k) == v for k, v in r.get('not_match', {}).items())]
    if len(matches) > 1:
        raise ValueError('Overlapping income adjustments for ' + str(row.get('id')))
    if matches and any(counts_as(row, kind) for kind in ('income', 'expense', 'refund')):
        raise ValueError('Income adjustment would double count an ordinary event')
    if matches and row.get('x_member') and row['x_member'] != matches[0]['member']:
        raise ValueError('Income adjustment member conflicts with transaction')
    return matches[0] if matches else None


def attributed_rows(rows, profile):
    """Member attribution for report adjustments is explicit in profile rules."""
    config = profile.get('reporting')
    if not config:
        return rows
    validate(config)
    result = []
    for row in rows:
        rule = matching_rule(row, config)
        if rule:
            row = {**row, 'x_member': rule['member']}
        result.append(row)
    return result


def matches_member(row, member, missing=None):
    if row.get('splits'):
        return any(income_splits(row, member))
    return (row.get('x_member') or missing) == member


def work_rule_ids(profile):
    return {rule['id'] for rule in profile.get('reporting', {}).get('income_adjustments', [])
            if rule['match']['category'] in WORK_ADJUSTMENT_CATEGORIES}


def is_work_income(row, item, rules):
    if row.get('splits'):
        return True
    rule = item.get('rule_id')
    return rule in rules if rule else row.get('category') == '工作收入'


def income_entries(rows, profile, member=None):
    """Yield one contribution per income part, retaining the original row ID."""
    config = profile.get('reporting')
    if config:
        validate(config)
    for row in rows:
        if row.get('splits'):
            for part in income_splits(row, member):
                yield row, {'transaction_id': row['id'], 'split_id': part['id'],
                            'contribution': decimal_amount(part['amount']), 'rule_id': None,
                            'label': '工作所得', 'member': part.get('member_id') or '未分配',
                            'member_id': part.get('member_id')}
            continue
        rule = matching_rule(row, config)
        if not rule and not counts_as(row, 'income'):
            continue
        amount = remaining_payment(row) * (rule['sign'] if rule else 1)
        yield row, {'transaction_id': row['id'], 'contribution': amount,
                    'rule_id': rule['id'] if rule else None, 'label': rule['label'] if rule else '原流水收入',
                    'member': rule['member'] if rule else row.get('x_member') or '未标注'}


def apply(data, rows, profile, previous_rows=None, *, member=None):
    config = profile.get('reporting')
    has_splits = any(row.get('splits') for row in rows)
    if not config and not has_splits and not any(row.get('splits') for row in previous_rows or ()):
        return data
    if 'raw_totals' in data:
        raise ValueError('Reporting basis already applied')
    raw = data['raw_totals'] = deepcopy(data['totals'])
    if has_splits:
        raw['income'] = money_sum(r['amount'] for r in rows if counts_as(r, 'income'))
        raw['net'] = money_sum([raw['income'], raw['refund'], -decimal_amount(raw['expense'])])
    evidence = []
    groups = {key: defaultdict(list) for key in ('member', 'merchant', 'day', 'category')}
    for row, item in income_entries(rows, profile, member):
        evidence.append(item)
        adjusted = item['rule_id'] or 'split_id' in item
        for key, value in [('member', item['member']), ('merchant', row.get('merchant') or '未填来源'),
                           ('day', row.get('occurred_at', '')[:10] or '未知'),
                           ('category', item['label'] if adjusted else row.get('category') or '其他收入')]:
            groups[key][value].append(item['contribution'])
    data['income_basis'] = {'version': 1, 'label': config['income_label'] if config else '家庭收入',
                            'coverage': 'recorded events only'}
    data['income_evidence'] = [{**e, 'contribution': float(e['contribution'])} for e in evidence]
    data['totals']['income'] = money_sum(e['contribution'] for e in evidence)
    data['totals']['net'] = money_sum([data['totals']['income'], data['totals']['refund'], -decimal_amount(data['totals']['expense'])])
    for key, grouped in groups.items():
        data['by_income_' + key] = {name: money_sum(values) for name, values in sorted(grouped.items())}
    data['income_evidence_count'] = len(evidence)
    if previous_rows is not None and data.get('comparison'):
        previous = apply(summarize(previous_rows), previous_rows, profile, member=member)
        c = data['comparison']
        c['previous_raw_totals'] = previous.get('raw_totals', previous['totals'])
        c['previous_totals'] = previous['totals']
        for key in ('income', 'net'):
            c[key + '_change_pct'] = pct_change(data['totals'][key], previous['totals'][key])
    return data
