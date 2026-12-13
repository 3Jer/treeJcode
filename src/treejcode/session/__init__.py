"""Block-based conversation state."""

from treejcode.session.persistence import ActiveSession, SessionManager, SessionSummary
from treejcode.session.recovery import (
    RecoveredSession,
    RepairStats,
    load_and_recover_session,
    repair_message_chain,
)
from treejcode.session.store import (
    CompactionRecord,
    InvalidSessionIdError,
    MessageRecord,
    RollbackRecord,
    SessionLogWriter,
    SessionMetaRecord,
    SessionRecord,
)

__all__ = [
    "ActiveSession",
    "SessionManager",
    "SessionSummary",
    "RecoveredSession",
    "RepairStats",
    "load_and_recover_session",
    "repair_message_chain",
    "InvalidSessionIdError",
    "SessionLogWriter",
    "SessionRecord",
    "SessionMetaRecord",
    "MessageRecord",
    "CompactionRecord",
    "RollbackRecord",
]
