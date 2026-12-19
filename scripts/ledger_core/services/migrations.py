"""Declarative, version-bound migrations for optional transaction metadata only."""
import copy
import json
import math
from ..domain.metrics import summarize, account_balances
from ..domain.validation import validate
from ..storage.documents import _retired
from . import runtime


prepare = apply = migrate_core = _retired


def _convert(value, kind):
    if kind == 'string':
        return value if isinstance(value,str) else json.dumps(value,ensure_ascii=False,separators=(',',':'),allow_nan=False)
    if kind == 'number':
        if type(value) is bool: raise ValueError('Boolean is not a numeric metadata value')
        number=float(value)
        if not math.isfinite(number): raise ValueError('Metadata number must be finite')
        return number
    if kind == 'boolean':
        if type(value) is bool: return value
        if value in ('true','false'): return value == 'true'
        raise ValueError('Only true/false strings can convert to boolean')
    if kind == 'object' and isinstance(value,dict) or kind == 'array' and isinstance(value,list): return value
    raise ValueError('Unsupported metadata conversion')


def candidate(ledger, request):
    result=copy.deepcopy(ledger)
    operations=request.get('operations')
    if not isinstance(operations,list) or not operations: raise ValueError('Migration needs operations')
    touched=set()
    for operation in operations:
        name=operation.get('field','')
        if name in touched or name not in result.runtime['custom_fields']:
            raise ValueError('Migration needs a registered, unique source field')
        touched.add(name)
        spec=result.runtime['custom_fields'][name]
        target=operation.get('rename',name)
        kind=operation.get('type',spec['type'])
        if not isinstance(target,str) or not target.startswith('x_') or target != name and target in result.runtime['custom_fields']:
            raise ValueError('Metadata rename would overwrite a field or core semantics')
        for row in result['transactions']:
            if name in row:
                if target != name and target in row: raise ValueError('Target field already exists on a transaction')
                row[target]=_convert(row.pop(name),kind)
        del result.runtime['custom_fields'][name]
        result.runtime['custom_fields'][target]={**spec,'type':kind}
    runtime.validate(result.runtime,result['schema_version']); validate(result)
    result.runtime['metadata_revision']=result.runtime.get('metadata_revision',0)+1
    return result


def financial_snapshot(ledger):
    from ..domain.metrics import budget_progress, category_parent_map
    from ..domain.semantics import remaining_amount
    from ..domain.money import money_sum
    from calendar import monthrange
    months = sorted({r['occurred_at'][:7] for r in ledger['transactions']})
    periods = {}
    for month in months:
        year, number = map(int, month.split('-'))
        period = {'month': month, 'start': month+'-01', 'end': f'{month}-{monthrange(year,number)[1]:02d}', 'label': month}
        rows = [r for r in ledger['transactions'] if r['occurred_at'][:7] == month]
        periods[month] = {'totals':summarize(rows,period=period,category_parents=category_parent_map(ledger))['totals'], 'budgets':budget_progress(ledger,rows,period)}
    return {'count':len(ledger['transactions']), 'totals':summarize(ledger['transactions'])['totals'],
            'accounts':account_balances(ledger), 'periods':periods,
            'outstanding':money_sum(remaining_amount(row) for row in ledger['transactions'] if row.get('advance') == 'open'),
            'source_identities':{row['id']:{key:row[key] for key in ('sources','wechat_transaction_id','bank_statement_ref','credit_statement_ref') if key in row} for row in ledger['transactions']}}
