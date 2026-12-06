"""Compatibility import for the SQLite adapter.

The implementation lives in :mod:`app.adapters.sqlite_store`; keeping this module
means existing callers and tests can continue to use ``app.store.Store`` while
the use-case layer depends on the protocol in ``app.ports``.
"""
from .adapters.sqlite_store import FlowConflictError, Store

__all__ = ["FlowConflictError", "Store"]
