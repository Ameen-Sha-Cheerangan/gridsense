"""Connection pool created once in the lifespan handler. Repositories receive a connection via Depends(get_conn)."""
from collections.abc import Iterator

from fastapi import HTTPException, Request
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout


def open_pool(dsn: str) -> ConnectionPool:
    # open=False plus a non-blocking open: the service starts even if the DB is late, /ready reports it.
    # check: a connection that died with the database (a restart) is replaced before it is handed out.
    pool = ConnectionPool(dsn, min_size=1, max_size=5, open=False, kwargs={"row_factory": dict_row},
                          check=ConnectionPool.check_connection)
    pool.open(wait=False)
    return pool


def get_conn(request: Request) -> Iterator:
    pool: ConnectionPool = request.app.state.pool
    try:
        with pool.connection(timeout=5) as conn:
            yield conn
    except PoolTimeout:
        raise HTTPException(503, "database unavailable")
