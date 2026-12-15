"""jitjat-core v8.4 — Single-file SQLite WAL memory engine & MCP server."""
from .calendar_anchor import anchor_exact_calendar, parse_session_date
from .embedder import LocalEmbedder
from .engine import JITJATEngine
from .pldsb_engine import select_budgeted_context

__version__ = "8.4.0"
__all__ = [
    "JITJATEngine",
    "LocalEmbedder",
    "anchor_exact_calendar",
    "parse_session_date",
    "select_budgeted_context",
    "__version__",
]
