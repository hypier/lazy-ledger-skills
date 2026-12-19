PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
PRAGMA synchronous=FULL;
BEGIN IMMEDIATE;

CREATE TABLE accounts(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, type TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('household','work')),
  owner_id TEXT, recon_group TEXT,
  opening_cents INTEGER NOT NULL DEFAULT 0,
  opening_confirmed INTEGER NOT NULL DEFAULT 0 CHECK(opening_confirmed IN (0,1)),
  archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1))
) STRICT;

CREATE TABLE transactions(
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK(kind IN ('income','expense','refund','transfer')),
  cents INTEGER NOT NULL CHECK(cents>0),
  account_id TEXT REFERENCES accounts(id),
  to_account_id TEXT REFERENCES accounts(id),
  day TEXT NOT NULL CHECK(length(day)=10 AND day>='0001-01-01' AND date(day,'+0 days') IS day),
  at_us INTEGER, precision INTEGER NOT NULL CHECK(precision BETWEEN -2 AND 6),
  date_only INTEGER GENERATED ALWAYS AS (precision=-2) VIRTUAL,
  day_order INTEGER CHECK(day_order>0),
  source TEXT NOT NULL, channel TEXT, work_source TEXT,
  merchant TEXT, category TEXT, note TEXT,
  original_id TEXT REFERENCES transactions(id) ON DELETE RESTRICT,
  excluded_from_totals INTEGER NOT NULL CHECK(excluded_from_totals IN (0,1)),
  CHECK((precision=-2)=(at_us IS NULL)),
  CHECK(at_us IS NULL OR at_us % CASE precision
    WHEN -1 THEN 60000000 WHEN 0 THEN 1000000 WHEN 1 THEN 100000
    WHEN 2 THEN 10000 WHEN 3 THEN 1000 WHEN 4 THEN 100 WHEN 5 THEN 10 ELSE 1 END=0),
  CHECK((kind='transfer' AND account_id IS NOT NULL AND to_account_id IS NOT NULL
         AND account_id<>to_account_id AND excluded_from_totals=1)
     OR (kind<>'transfer' AND to_account_id IS NULL)),
  CHECK(original_id IS NULL OR original_id<>id)
) STRICT;
CREATE INDEX tx_day ON transactions(day,kind);
CREATE INDEX tx_original ON transactions(original_id) WHERE original_id IS NOT NULL;
CREATE INDEX tx_match ON transactions(kind,cents,day,at_us);
CREATE INDEX tx_from ON transactions(account_id,day);
CREATE INDEX tx_to ON transactions(to_account_id,day) WHERE to_account_id IS NOT NULL;

CREATE TABLE allocations(
  tx_id TEXT NOT NULL REFERENCES transactions(id) ON DELETE RESTRICT,
  part TEXT NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN
    ('income','earned','deduct','expense','refund','custody','pay','return','pay_refund','neutral')),
  cents INTEGER NOT NULL CHECK(cents>0), member_id TEXT,
  parent_tx TEXT, parent_part TEXT,
  recognized_on TEXT CHECK(recognized_on IS NULL OR
    (kind='expense' AND recognized_on>='0001-01-01' AND date(recognized_on,'+0 days') IS recognized_on)),
  PRIMARY KEY(tx_id,part),
  FOREIGN KEY(parent_tx,parent_part) REFERENCES allocations(tx_id,part) ON DELETE RESTRICT,
  CHECK(kind NOT IN ('pay','return','pay_refund') OR parent_tx IS NOT NULL),
  CHECK(parent_tx IS NULL OR kind IN ('pay','return','pay_refund','refund','earned')),
  CHECK((parent_tx IS NULL)=(parent_part IS NULL)),
  CHECK(parent_tx IS NULL OR parent_tx<>tx_id),
  CHECK(kind NOT IN ('custody','pay','return','pay_refund','neutral') OR member_id IS NULL)
) STRICT;
CREATE UNIQUE INDEX allocation_link ON allocations(parent_tx,parent_part,tx_id)
  WHERE parent_tx IS NOT NULL;

CREATE TABLE operations(
  revision INTEGER PRIMARY KEY CHECK(revision>0),
  op_id TEXT NOT NULL UNIQUE, request_hash TEXT NOT NULL,
  action TEXT NOT NULL, committed_us INTEGER NOT NULL,
  undo_of TEXT UNIQUE REFERENCES operations(op_id),
  changes TEXT NOT NULL CHECK(json_valid(changes) AND json_type(changes)='array'),
  receipt TEXT NOT NULL CHECK(json_valid(receipt) AND json_type(receipt)='object'),
  CHECK(undo_of IS NULL OR undo_of<>op_id),
  CHECK((action='undo')=(undo_of IS NOT NULL))
) STRICT;

CREATE INDEX delete_ops ON operations(revision) WHERE action='delete';

CREATE TABLE meta(
  singleton INTEGER PRIMARY KEY CHECK(singleton=1),
  book_id TEXT NOT NULL, schema_version INTEGER NOT NULL,
  currency TEXT NOT NULL, tz TEXT NOT NULL,
  default_account_id TEXT REFERENCES accounts(id) ON DELETE RESTRICT,
  settings TEXT NOT NULL CHECK(json_valid(settings) AND json_type(settings)='object')
) STRICT;
CREATE TABLE source_refs(
  namespace TEXT NOT NULL CHECK(length(trim(namespace))>0),
  ref TEXT NOT NULL CHECK(length(trim(ref))>0 AND trim(ref)=ref),
  tx_id TEXT NOT NULL REFERENCES transactions(id) ON DELETE RESTRICT,
  PRIMARY KEY(namespace,ref)
) STRICT;
CREATE INDEX refs_by_tx ON source_refs(tx_id);
CREATE TABLE budgets(
  month TEXT NOT NULL DEFAULT '', category TEXT NOT NULL DEFAULT '',
  cents INTEGER NOT NULL CHECK(cents>0), PRIMARY KEY(month,category),
  CHECK(month='' OR (length(month)=7 AND date(month||'-01') IS (month||'-01')))
) STRICT;
CREATE TABLE merchant_rules(
  match_key TEXT PRIMARY KEY, merchant TEXT, category TEXT,
  aliases TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(aliases) AND json_type(aliases)='array'),
  account_id TEXT REFERENCES accounts(id) ON DELETE RESTRICT,
  fixed_cents INTEGER CHECK(fixed_cents>0), method TEXT,
  kind TEXT CHECK(kind IN ('income','expense','refund')),
  enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
  expires_on TEXT CHECK(expires_on IS NULL OR
    (length(CAST(expires_on AS BLOB))=10 AND expires_on>='0001-01-01'
     AND date(expires_on,'+0 days') IS expires_on))
) STRICT;
CREATE TABLE balance_observations(
  scope_key TEXT NOT NULL CHECK(json_valid(scope_key) AND json_type(scope_key)='array'),
  observed_on TEXT NOT NULL CHECK(length(observed_on)=10 AND
    observed_on>='0001-01-01' AND date(observed_on,'+0 days') IS observed_on),
  revision INTEGER NOT NULL REFERENCES operations(revision) DEFERRABLE INITIALLY DEFERRED,
  seq INTEGER NOT NULL DEFAULT 0 CHECK(seq>=0),
  cents INTEGER NOT NULL,
  PRIMARY KEY(scope_key,observed_on,revision,seq)
) STRICT;
COMMIT;
