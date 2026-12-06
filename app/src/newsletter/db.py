from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

_pools: dict[str, ConnectionPool] = {}
_lock = threading.Lock()


def init_pool(name: str, dsn: str, *, min_size: int = 1, max_size: int = 8) -> None:
    """Open a named pool. The app uses 'app'; the agent uses 'agent'."""
    with _lock:
        if name in _pools:
            return
        pool = ConnectionPool(
            dsn,
            min_size=min_size,
            max_size=max_size,
            kwargs={"row_factory": dict_row},
            open=False,
        )
        pool.open()
        pool.wait(timeout=30)
        _pools[name] = pool


def close_pools() -> None:
    with _lock:
        for pool in _pools.values():
            pool.close()
        _pools.clear()


@contextmanager
def connection(name: str = "app") -> Iterator[Connection]:
    if name not in _pools:
        raise RuntimeError(f"Database pool '{name}' is not initialised")
    with _pools[name].connection() as conn:
        yield conn
