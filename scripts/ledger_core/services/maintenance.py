"""Retired JSON commands. Block historical adapter imports before any path access."""
from ..storage.documents import _retired

prefer_command = review_resolve_command = review_refresh_command = _retired
advance_settle_command = advance_writeoff_command = _retired
habit_rebuild_command = habit_profile_command = habit_memory_command = _retired
backup_command = init_command = _retired
