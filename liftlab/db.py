from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from liftlab.config import DATABASE_URL

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"


def connect() -> psycopg.Connection:
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


def init_db() -> None:
    with connect() as conn:
        conn.execute(SCHEMA_PATH.read_text())
