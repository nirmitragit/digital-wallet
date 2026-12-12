"""Connection pool. Every request takes one connection and runs its transaction on it explicitly."""

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


def make_pool(database_url: str, size: int = 20) -> ConnectionPool:
    # open=False: the FastAPI lifespan (or a test) opens the pool, so importing the app never connects.
    return ConnectionPool(
        conninfo=database_url,
        min_size=1,
        max_size=size,
        open=False,
        kwargs={"row_factory": dict_row},
    )
