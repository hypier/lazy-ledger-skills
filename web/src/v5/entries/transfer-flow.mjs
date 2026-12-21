// Viewpoint for transfer in/out: one filtered account, the personal set, or none.
export function transferViewpoint(filters = {}, personalIds = []) {
  const selected = filters.account || filters.account_scope;
  if (selected) return [selected];
  if (filters.all_accounts) return [];
  return personalIds;
}

export function transferFlow(row, viewpoint = []) {
  if ((row.kind || row.type) !== 'transfer' || !row.to_account_id) return null;
  if (!viewpoint.length) return { side: null, sign: '', label: '' };
  const fromIn = viewpoint.includes(row.account_id);
  const toIn = viewpoint.includes(row.to_account_id);
  if (fromIn && toIn) return { side: 'internal', sign: '', label: '内部划转' };
  if (toIn) return { side: 'in', sign: '+', label: '转入' };
  if (fromIn) return { side: 'out', sign: '−', label: '转出' };
  return { side: null, sign: '', label: '' };
}

export function transferPath(row) {
  if ((row.kind || row.type) !== 'transfer' || !row.to_account) return null;
  return { from: row.account || '—', to: row.to_account };
}
