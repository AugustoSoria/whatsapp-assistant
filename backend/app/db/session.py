from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import Base

# Raise it whenever a table changes.
SCHEMA_VERSION = 2


class Database:
    def __init__(self, url: str) -> None:
        self.engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 15})
        event.listen(self.engine, "connect", self._on_connect)
        event.listen(self.engine, "begin", self._on_begin)
        self._write_engine = self.engine.execution_options(write=True)

    @staticmethod
    def _on_connect(connection, _record) -> None:
        # The sqlite3 driver opens transactions on its own terms; we open them in _on_begin instead.
        connection.isolation_level = None
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")

    @staticmethod
    def _on_begin(connection) -> None:
        # Writers take the lock up front, so "read, decide, write" cannot be interleaved by another writer.
        write = connection.get_execution_options().get("write")
        connection.exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")

    def create_tables(self) -> None:
        """
        Creates what is missing. It cannot change existing tables, so a schema change on a database with
        data stops the start instead of failing later. Stage 4 replaces this with migrations (Alembic).
        """
        with self.engine.begin() as connection:
            version = connection.exec_driver_sql("PRAGMA user_version").scalar()
            has_tables = connection.exec_driver_sql("SELECT count(*) FROM sqlite_master WHERE type='table'").scalar()
            if has_tables and version != SCHEMA_VERSION:
                raise RuntimeError(
                    f"The database has schema version {version} and this code needs {SCHEMA_VERSION}. "
                    "It only holds local test data: delete backend/data/app.db and start again."
                )
            Base.metadata.create_all(connection)
            connection.exec_driver_sql(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @contextmanager
    def read(self) -> Iterator[Session]:
        with Session(self.engine, expire_on_commit=False) as session:
            yield session

    @contextmanager
    def write(self) -> Iterator[Session]:
        """Commits on success, rolls back on any exception."""
        with Session(self._write_engine, expire_on_commit=False) as session, session.begin():
            yield session


def open_database() -> Database:
    settings = get_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    database = Database(settings.database_url)
    database.create_tables()
    return database
