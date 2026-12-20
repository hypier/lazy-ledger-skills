"""Public write failures. Never include SQL, paths or source data in diagnostics."""

CODES = frozenset("""
invalid_mode confirmation_required result_hash_required result_mismatch
stale_revision op_id_conflict invalid_time invalid_allocation likely_duplicate
source_conflict deleted_match tx_not_found settlement_exists refund_exists
undo_conflict route_mismatch invalid_order settlement_exceeded pay_not_found
refund_exceeded invalid_request invalid_amount invalid_reference control_mismatch
dependency_exists busy unsafe_path read_only backup_invalid
query_timeout query_row_limit query_byte_limit
""".split())


def require(condition, code="invalid_request", **details):
    if not condition:
        raise ValueError(code, details)


def conflict(exc, **context):
    code = exc.args[0] if exc.args else None
    details = exc.args[1] if len(exc.args) > 1 and isinstance(exc.args[1], dict) else {}
    result = {"code": code if isinstance(code, str) and code in CODES else "invalid_request"}
    for key in ("row", "tx_id", "part", "candidates", "blocking_op_ids"):
        value = details.get(key, context.get(key))
        if key in ("candidates", "blocking_op_ids"):
            if isinstance(value, list) and all(isinstance(v, str) for v in value):
                result[key] = value
        elif isinstance(value, str) or type(value) is int:
            result[key] = value
    return result


def sqlite_failure(error):
    """Python before 3.11 does not expose SQLite's primary result codes."""
    code = getattr(error, "sqlite_errorcode", 0) & 255
    if code in (5, 6) or (not code and str(error).startswith(("database is locked", "database table is locked"))):
        return "busy"
    if code == 8 or (not code and "readonly database" in str(error)):
        return "read_only"
    return "invalid_request"
