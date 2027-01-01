# Middleware/utilities/memory_lock_utils.py
"""Coordinate process-local locks for discussion memory files."""

import threading
from weakref import WeakValueDictionary


def get_memory_lock(discussion_id: str, api_key_hash: str | None, live: WeakValueDictionary,
                    cache: dict, limit: int) -> threading.Lock:
    """Find a memory lock while the caller holds the registry guard.

    Args:
        discussion_id (str): Discussion owning the files.
        api_key_hash (str | None): Optional per-user storage namespace.
        live (WeakValueDictionary): Locks still referenced by callers or the cache.
        cache (dict): Bounded strong references for reuse.
        limit (int): Maximum number of cached locks.

    Returns:
        threading.Lock: Unacquired by this caller. Keep a reference through release.
    """
    key = (api_key_hash, discussion_id) if api_key_hash else discussion_id
    lock = live.get(key)
    if lock is not None:
        return lock

    # A caller may still be about to acquire an evicted lock.
    lock = threading.Lock()
    live[key] = lock
    if len(cache) >= limit:
        for name, candidate in cache.items():
            if not candidate.locked():
                del cache[name]
                break
    if len(cache) < limit:
        cache[key] = lock
    return lock
