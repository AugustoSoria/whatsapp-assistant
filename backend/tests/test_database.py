import pytest

from app.db.session import SCHEMA_VERSION, Database


def test_old_database_stops_the_start_with_a_clear_message(tmp_path):
    url = f"sqlite:///{(tmp_path / 'old.db').as_posix()}"
    old = Database(url)
    with old.engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE conversations (id INTEGER PRIMARY KEY)")
        connection.exec_driver_sql("PRAGMA user_version = 1")
    old.engine.dispose()

    database = Database(url)
    with pytest.raises(RuntimeError, match="delete backend/data/app.db"):
        database.create_tables()
    database.engine.dispose()


def test_new_and_current_databases_start(tmp_path):
    url = f"sqlite:///{(tmp_path / 'app.db').as_posix()}"
    for _ in range(2):  # created, then opened again
        database = Database(url)
        database.create_tables()
        with database.engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA user_version").scalar() == SCHEMA_VERSION
        database.engine.dispose()
