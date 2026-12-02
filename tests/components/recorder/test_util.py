"""Test util methods."""

from collections.abc import Callable
from contextlib import AbstractContextManager, closing, nullcontext as does_not_raise
from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
import sqlite3
import stat
import threading
from typing import Any
from unittest.mock import MagicMock, Mock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_test_home_assistant
from pytest_homeassistant.components.recorder.common import (
    async_wait_recording_done,
    corrupt_db_file,
    run_information_with_session,
)
from pytest_homeassistant.typing import (
    RecorderInstanceContextManager,
    RecorderInstanceGenerator,
)
from sqlalchemy import lambda_stmt, make_url, text
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import TextClause
from sqlalchemy.sql.lambdas import StatementLambdaElement

from homeassistant.components import recorder
from homeassistant.components.recorder import Recorder, util
from homeassistant.components.recorder.const import DOMAIN, SupportedDialect
from homeassistant.components.recorder.db_schema import (
    STATES_CONTEXT_ID_BIN_INDEX,
    RecorderRuns,
    States,
    StatesMeta,
)
from homeassistant.components.recorder.history import _get_single_entity_start_time_stmt
from homeassistant.components.recorder.models import (
    UnsupportedDialect,
    process_timestamp,
)
from homeassistant.components.recorder.util import (
    MIN_VERSION_SQLITE,
    RETRYABLE_MYSQL_ERRORS,
    database_job_retry_wrapper,
    dburl_to_path,
    end_incomplete_runs,
    get_engine_db_url,
    is_file_sqlite_url,
    is_second_sunday,
    resolve_period,
    retryable_database_job,
    retryable_database_job_method,
    session_scope,
)
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.recorder import SESSION_INFO_READ_ONLY
from homeassistant.util import dt as dt_util


@pytest.fixture
async def mock_recorder_before_hass(
    async_test_recorder: RecorderInstanceContextManager,
) -> None:
    """Set up recorder."""


@pytest.fixture
def setup_recorder(recorder_mock: Recorder) -> None:
    """Set up recorder."""


async def test_session_scope_not_setup(
    hass: HomeAssistant,
    setup_recorder: None,
) -> None:
    """Try to create a session scope when not setup."""
    with (
        patch.object(util.get_instance(hass), "get_session", return_value=None),
        pytest.raises(RuntimeError),
        util.session_scope(hass=hass),
    ):
        pass


async def test_session_scope_read_only_marker_ends_with_scope(
    hass: HomeAssistant,
    setup_recorder: None,
) -> None:
    """Test a session is only marked read-only within a read-only scope.

    Sessions are reused per thread, so a marker left behind would let a failed
    query roll back a later session holding writes.
    """
    with util.session_scope(hass=hass, read_only=True) as session:
        assert session.info[SESSION_INFO_READ_ONLY] is True
    with util.session_scope(hass=hass) as reused_session:
        assert reused_session is session
        assert SESSION_INFO_READ_ONLY not in reused_session.info


async def test_recorder_bad_execute(hass: HomeAssistant, setup_recorder: None) -> None:
    """Bad execute, retry 3 times."""

    def _all():
        """Raise exception."""
        raise SQLAlchemyError

    mck1 = MagicMock()
    mck1.all = _all

    with (
        pytest.raises(SQLAlchemyError),
        patch("homeassistant.components.recorder.core.time.sleep") as e_mock,
    ):
        util.execute(mck1)

    assert e_mock.call_count == 2


@pytest.mark.parametrize(
    ("db_url", "expected"),
    [
        pytest.param(
            "postgresql://user:pass@host/db",
            "postgresql+psycopg2://user:pass@host/db",
            id="postgresql",
        ),
        pytest.param(
            "postgresql://user:pass@host:5432/db?sslmode=require",
            "postgresql+psycopg2://user:pass@host:5432/db?sslmode=require",
            id="postgresql_port_query",
        ),
    ],
)
def test_get_engine_db_url(db_url: str, expected: str) -> None:
    """Test a PostgreSQL URL without a driver uses psycopg2."""
    assert get_engine_db_url(db_url) == make_url(expected)


@pytest.mark.parametrize(
    "db_url",
    [
        pytest.param("mysql://user:pass@host/db?charset=utf8mb4", id="mysql"),
        pytest.param(
            "mysql+pymysql://user:pass@host:3306/db?charset=utf8mb4",
            id="mysql_pymysql",
        ),
        pytest.param("mariadb://user:pass@[::1]:3306/db", id="mariadb_ipv6"),
        pytest.param(
            "postgresql+psycopg2://us%40er:pa%40ss@host/db", id="postgresql_psycopg2"
        ),
        pytest.param(
            "postgresql+psycopg://user:pa/ss@host:5432/db", id="postgresql_psycopg"
        ),
        pytest.param("sqlite:////config/home-assistant_v2.db?timeout=0.1", id="sqlite"),
        pytest.param(
            "sqlite:////config/ha%20copy/home-assistant_v2.db", id="sqlite_percent"
        ),
        pytest.param("sqlite://", id="sqlite_memory"),
    ],
)
def test_get_engine_db_url_unchanged(db_url: str) -> None:
    """Test the URL is used as SQLAlchemy parses it when there is no driver to pin."""
    assert get_engine_db_url(db_url) == make_url(db_url)


@pytest.mark.parametrize(
    ("db_url", "expected"),
    [
        pytest.param("sqlite:////config/home-assistant_v2.db", True, id="absolute"),
        pytest.param("sqlite:///home-assistant_v2.db", True, id="relative"),
        pytest.param("sqlite+pysqlite:////config/db.db", True, id="pysqlite"),
        pytest.param("sqlite:////config/db.db?timeout=0.1", True, id="query"),
        pytest.param("sqlite://", False, id="memory"),
        pytest.param("sqlite:///:memory:", False, id="memory_database"),
        pytest.param(
            "sqlite:///file::memory:?cache=shared&uri=true", False, id="memory_uri"
        ),
        pytest.param("mysql://user:pass@host/db", False, id="mysql"),
        pytest.param("postgresql://user:pass@host/db", False, id="postgresql"),
    ],
)
def test_is_file_sqlite_url(db_url: str, expected: bool) -> None:
    """Test detecting SQLite databases stored in a file."""
    assert is_file_sqlite_url(make_url(db_url)) is expected


@pytest.mark.parametrize(
    ("db_url", "expected"),
    [
        pytest.param(
            "sqlite:////config/home-assistant_v2.db",
            "/config/home-assistant_v2.db",
            id="absolute",
        ),
        pytest.param(
            "sqlite:///home-assistant_v2.db", "home-assistant_v2.db", id="relative"
        ),
        pytest.param(
            "sqlite:////config/home-assistant_v2.db?timeout=0.1",
            "/config/home-assistant_v2.db",
            id="query",
        ),
        pytest.param(
            "sqlite+pysqlite:////config/home-assistant_v2.db",
            "/config/home-assistant_v2.db",
            id="pysqlite",
        ),
    ],
)
def test_dburl_to_path(db_url: str, expected: str) -> None:
    """Test the path is the file the engine opens."""
    assert dburl_to_path(db_url) == expected


def test_validate_or_move_away_sqlite_database(
    hass: HomeAssistant, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Ensure a malformed sqlite database is moved away."""
    test_dir = tmp_path.joinpath("test_validate_or_move_away_sqlite_database")
    test_dir.mkdir()
    test_db_file = f"{test_dir}/broken.db"
    dburl = f"sqlite:///{test_db_file}"

    assert util.validate_sqlite_database(test_db_file) is False
    assert os.path.exists(test_db_file) is True
    assert util.validate_or_move_away_sqlite_database(dburl) is False

    corrupt_db_file(test_db_file)

    assert util.validate_sqlite_database(dburl) is False

    assert util.validate_or_move_away_sqlite_database(dburl) is False

    assert "corrupt or malformed" in caplog.text

    assert util.validate_sqlite_database(dburl) is False

    assert util.validate_or_move_away_sqlite_database(dburl) is True


@pytest.mark.parametrize("suffix", ["", "/"])
def test_validate_or_move_away_sqlite_database_directory(
    tmp_path: Path, suffix: str
) -> None:
    """Ensure a directory given as the database is not moved away."""
    test_dir = tmp_path.joinpath("config")
    test_dir.mkdir()
    test_dir.joinpath("configuration.yaml").touch()

    assert (
        util.validate_or_move_away_sqlite_database(f"sqlite:///{test_dir}{suffix}")
        is True
    )
    assert list(tmp_path.iterdir()) == [test_dir]
    assert test_dir.joinpath("configuration.yaml").exists()


def _overwrite_root_page(dbfile: str, name: str) -> None:
    """Overwrite the root page of a table or index with garbage."""
    with closing(sqlite3.connect(dbfile)) as conn:
        rootpage = conn.execute(
            "SELECT rootpage FROM sqlite_schema WHERE name = ?", (name,)
        ).fetchone()[0]
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
    assert not os.path.exists(f"{dbfile}-wal")
    with open(dbfile, "r+b") as file:
        file.seek((rootpage - 1) * page_size)
        file.write(b"\xff" * page_size)


def _create_sqlite_database(dbfile: str, corrupt: list[str]) -> bytes:
    """Create a database with tables and indexes, corrupt them, return its bytes."""
    with closing(sqlite3.connect(dbfile, autocommit=True)) as conn:
        conn.execute("BEGIN")
        conn.execute("CREATE TABLE data (id INTEGER PRIMARY KEY, value TEXT)")
        conn.execute("CREATE INDEX ix_value ON data (value)")
        conn.executemany(
            "INSERT INTO data (value) VALUES (?)", [(str(i),) for i in range(5000)]
        )
        # A text primary key has an implicit index, sqlite_autoindex_names_1
        conn.execute("CREATE TABLE names (name TEXT PRIMARY KEY)")
        conn.executemany(
            "INSERT INTO names VALUES (?)", [(str(i),) for i in range(5000)]
        )
        conn.execute("COMMIT")
    for name in corrupt:
        _overwrite_root_page(dbfile, name)
    return Path(dbfile).read_bytes()


@pytest.mark.parametrize(
    "corrupt",
    [
        pytest.param([], id="healthy"),
        pytest.param(["ix_value"], id="corrupt_index"),
        pytest.param(["sqlite_autoindex_names_1"], id="corrupt_implicit_index"),
    ],
)
def test_rebuild_sqlite_database(tmp_path: Path, corrupt: list[str]) -> None:
    """Test the data is rebuilt, keeping the original."""
    dbfile = str(tmp_path / "test.db")
    original = _create_sqlite_database(dbfile, corrupt)

    rebuilt_file = util.rebuild_sqlite_database(dbfile)

    assert Path(dbfile).read_bytes() == original
    assert rebuilt_file is not None
    with closing(sqlite3.connect(rebuilt_file)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert conn.execute(
            "SELECT count(*) FROM data INDEXED BY ix_value WHERE value > ''"
        ).fetchone() == (5000,)
        assert conn.execute(
            "SELECT count(*) FROM names INDEXED BY sqlite_autoindex_names_1"
            " WHERE name > ''"
        ).fetchone() == (5000,)


def test_rebuild_sqlite_database_with_corrupt_table(tmp_path: Path) -> None:
    """Test nothing is rebuilt if a table is corrupt, keeping the original."""
    dbfile = str(tmp_path / "test.db")
    original = _create_sqlite_database(dbfile, ["data"])

    assert util.rebuild_sqlite_database(dbfile) is None
    assert Path(dbfile).read_bytes() == original


@pytest.mark.parametrize("failing", ["tempfile.NamedTemporaryFile", "shutil.copymode"])
def test_rebuild_sqlite_database_with_filesystem_error(
    tmp_path: Path, failing: str
) -> None:
    """Test nothing is rebuilt if the new file can't be created, keeping the original."""
    dbfile = str(tmp_path / "test.db")
    original = _create_sqlite_database(dbfile, [])

    with patch(
        f"homeassistant.components.recorder.util.{failing}", side_effect=OSError
    ):
        assert util.rebuild_sqlite_database(dbfile) is None
    assert Path(dbfile).read_bytes() == original


@pytest.mark.skip_on_db_engine(["mysql", "postgresql"])
@pytest.mark.usefixtures("hass_storage", "skip_by_db_engine")
@pytest.mark.parametrize("persistent_database", [True])
async def test_database_with_corrupt_index_is_repaired(
    async_test_recorder: RecorderInstanceContextManager,
    recorder_db_url: str,
) -> None:
    """Test the states are kept if an index of the database is corrupt."""

    def get_states(hass: HomeAssistant) -> set[str]:
        with session_scope(hass=hass, read_only=True) as session:
            return {
                entity_id
                for (entity_id,) in session.query(StatesMeta.entity_id).join(
                    States, States.metadata_id == StatesMeta.metadata_id
                )
            }

    async with (
        async_test_home_assistant() as hass,
        async_test_recorder(hass) as instance,
    ):
        await hass.async_start()
        hass.states.async_set("test.before", "on")
        await async_wait_recording_done(hass)
        await hass.async_stop()

    dbfile = dburl_to_path(recorder_db_url)
    _overwrite_root_page(dbfile, STATES_CONTEXT_ID_BIN_INDEX)
    os.chmod(dbfile, 0o640)

    async with (
        async_test_home_assistant() as hass,
        async_test_recorder(hass) as instance,
    ):
        await hass.async_start()
        # Writing this state hits the corrupt index, so it is rolled back
        hass.states.async_set("test.lost", "on")
        await async_wait_recording_done(hass)
        hass.states.async_set("test.after", "on")
        await async_wait_recording_done(hass)

        assert await instance.async_add_executor_job(get_states, hass) == {
            "test.before",
            "test.after",
        }
        assert stat.S_IMODE(os.stat(dbfile).st_mode) == 0o640
        await hass.async_stop()


@pytest.mark.skip_on_db_engine(["mysql", "postgresql"])
@pytest.mark.usefixtures("skip_by_db_engine")
@pytest.mark.parametrize("persistent_database", [True])
@pytest.mark.usefixtures("hass_storage")  # Prevent test hass from writing to storage
async def test_last_run_was_recently_clean(
    async_setup_recorder_instance: RecorderInstanceGenerator,
) -> None:
    """Test we can check if the last recorder run was recently clean.

    This is only implemented for SQLite.
    """
    config = {
        recorder.CONF_COMMIT_INTERVAL: 1,
    }
    async with async_test_home_assistant() as hass:
        return_values = []
        real_last_run_was_recently_clean = util.last_run_was_recently_clean

        def _last_run_was_recently_clean(cursor):
            return_values.append(real_last_run_was_recently_clean(cursor))
            return return_values[-1]

        # Test last_run_was_recently_clean is not called on new DB
        with patch(
            "homeassistant.components.recorder.util.last_run_was_recently_clean",
            wraps=_last_run_was_recently_clean,
        ) as last_run_was_recently_clean_mock:
            await async_setup_recorder_instance(hass, config)
            await hass.async_block_till_done()
            last_run_was_recently_clean_mock.assert_not_called()

        # Restart HA, last_run_was_recently_clean should return True
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()
        await hass.async_stop()

    async with async_test_home_assistant() as hass:
        with patch(
            "homeassistant.components.recorder.util.last_run_was_recently_clean",
            wraps=_last_run_was_recently_clean,
        ) as last_run_was_recently_clean_mock:
            await async_setup_recorder_instance(hass, config)
            last_run_was_recently_clean_mock.assert_called_once()
            assert return_values[-1] is True

        # Restart HA with a long downtime,
        # last_run_was_recently_clean should return False
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()
        await hass.async_stop()

    thirty_min_future_time = dt_util.utcnow() + timedelta(minutes=30)

    async with async_test_home_assistant() as hass:
        with (
            patch(
                "homeassistant.components.recorder.util.last_run_was_recently_clean",
                wraps=_last_run_was_recently_clean,
            ) as last_run_was_recently_clean_mock,
            patch(
                "homeassistant.components.recorder.core.dt_util.utcnow",
                return_value=thirty_min_future_time,
            ),
        ):
            await async_setup_recorder_instance(hass, config)
            last_run_was_recently_clean_mock.assert_called_once()
            assert return_values[-1] is False

        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()
        await hass.async_stop()


@pytest.mark.parametrize(
    "mysql_version",
    ["10.3.0-MariaDB", "8.0.0"],
)
def test_setup_connection_for_dialect_mysql(mysql_version) -> None:
    """Test setting up the connection for a mysql dialect."""
    instance_mock = MagicMock()
    execute_args = []
    close_mock = MagicMock()

    def execute_mock(statement):
        nonlocal execute_args
        execute_args.append(statement)

    def fetchall_mock():
        nonlocal execute_args
        if execute_args[-1] == "SELECT VERSION()":
            return [[mysql_version]]
        return None

    def _make_cursor_mock(*_):
        return MagicMock(execute=execute_mock, close=close_mock, fetchall=fetchall_mock)

    dbapi_connection = MagicMock(cursor=_make_cursor_mock)

    util.setup_connection_for_dialect(instance_mock, "mysql", dbapi_connection, True)

    assert len(execute_args) == 3
    assert execute_args[0] == "SET session wait_timeout=28800"
    assert execute_args[1] == "SELECT VERSION()"
    assert execute_args[2] == "SET time_zone = '+00:00'"


@pytest.mark.parametrize(
    "sqlite_version",
    [str(MIN_VERSION_SQLITE)],
)
def test_setup_connection_for_dialect_sqlite(sqlite_version: str) -> None:
    """Test setting up the connection for a sqlite dialect."""
    instance_mock = MagicMock()
    execute_args = []
    close_mock = MagicMock()

    def execute_mock(statement):
        nonlocal execute_args
        execute_args.append(statement)

    def fetchall_mock():
        nonlocal execute_args
        if execute_args[-1] == "SELECT sqlite_version()":
            return [[sqlite_version]]
        return None

    def _make_cursor_mock(*_):
        return MagicMock(execute=execute_mock, close=close_mock, fetchall=fetchall_mock)

    dbapi_connection = MagicMock(cursor=_make_cursor_mock)

    assert (
        util.setup_connection_for_dialect(
            instance_mock, "sqlite", dbapi_connection, True
        )
        is not None
    )

    assert len(execute_args) == 5
    assert execute_args[0] == "PRAGMA journal_mode=WAL"
    assert execute_args[1] == "SELECT sqlite_version()"
    assert execute_args[2] == "PRAGMA cache_size = -16384"
    assert execute_args[3] == "PRAGMA synchronous=NORMAL"
    assert execute_args[4] == "PRAGMA foreign_keys=ON"

    execute_args = []
    assert (
        util.setup_connection_for_dialect(
            instance_mock, "sqlite", dbapi_connection, False
        )
        is None
    )

    assert len(execute_args) == 3
    assert execute_args[0] == "PRAGMA cache_size = -16384"
    assert execute_args[1] == "PRAGMA synchronous=NORMAL"
    assert execute_args[2] == "PRAGMA foreign_keys=ON"


@pytest.mark.parametrize(
    "sqlite_version",
    [str(MIN_VERSION_SQLITE)],
)
def test_setup_connection_for_dialect_sqlite_zero_commit_interval(
    sqlite_version: str,
) -> None:
    """Test connection setup for sqlite with zero commit interval."""
    instance_mock = MagicMock(commit_interval=0)
    execute_args = []
    close_mock = MagicMock()

    def execute_mock(statement):
        nonlocal execute_args
        execute_args.append(statement)

    def fetchall_mock():
        nonlocal execute_args
        if execute_args[-1] == "SELECT sqlite_version()":
            return [[sqlite_version]]
        return None

    def _make_cursor_mock(*_):
        return MagicMock(execute=execute_mock, close=close_mock, fetchall=fetchall_mock)

    dbapi_connection = MagicMock(cursor=_make_cursor_mock)

    assert (
        util.setup_connection_for_dialect(
            instance_mock, "sqlite", dbapi_connection, True
        )
        is not None
    )

    assert len(execute_args) == 5
    assert execute_args[0] == "PRAGMA journal_mode=WAL"
    assert execute_args[1] == "SELECT sqlite_version()"
    assert execute_args[2] == "PRAGMA cache_size = -16384"
    assert execute_args[3] == "PRAGMA synchronous=FULL"
    assert execute_args[4] == "PRAGMA foreign_keys=ON"

    execute_args = []
    assert (
        util.setup_connection_for_dialect(
            instance_mock, "sqlite", dbapi_connection, False
        )
        is None
    )

    assert len(execute_args) == 3
    assert execute_args[0] == "PRAGMA cache_size = -16384"
    assert execute_args[1] == "PRAGMA synchronous=FULL"
    assert execute_args[2] == "PRAGMA foreign_keys=ON"


@pytest.mark.parametrize(
    ("mysql_version", "message"),
    [
        (
            "10.2.0-MariaDB",
            "Version 10.2.0 of MariaDB is not supported;"
            " minimum supported version is 10.3.0.",
        ),
        (
            "5.7.26-0ubuntu0.18.04.1",
            "Version 5.7.26 of MySQL is not supported;"
            " minimum supported version is 8.0.0.",
        ),
        (
            "some_random_response",
            "Version some_random_response of MySQL is not supported;"
            " minimum supported version is 8.0.0.",
        ),
    ],
)
def test_fail_outdated_mysql(
    caplog: pytest.LogCaptureFixture, mysql_version, message
) -> None:
    """Test setting up the connection for an outdated mysql version."""
    instance_mock = MagicMock()
    execute_args = []
    close_mock = MagicMock()

    def execute_mock(statement):
        nonlocal execute_args
        execute_args.append(statement)

    def fetchall_mock():
        nonlocal execute_args
        if execute_args[-1] == "SELECT VERSION()":
            return [[mysql_version]]
        return None

    def _make_cursor_mock(*_):
        return MagicMock(execute=execute_mock, close=close_mock, fetchall=fetchall_mock)

    dbapi_connection = MagicMock(cursor=_make_cursor_mock)

    with pytest.raises(UnsupportedDialect):
        util.setup_connection_for_dialect(
            instance_mock, "mysql", dbapi_connection, True
        )

    assert message in caplog.text


@pytest.mark.parametrize(
    "mysql_version",
    [
        ("10.3.0"),
        ("8.0.0"),
    ],
)
def test_supported_mysql(caplog: pytest.LogCaptureFixture, mysql_version) -> None:
    """Test setting up the connection for a supported mysql version."""
    instance_mock = MagicMock()
    execute_args = []
    close_mock = MagicMock()

    def execute_mock(statement):
        nonlocal execute_args
        execute_args.append(statement)

    def fetchall_mock():
        nonlocal execute_args
        if execute_args[-1] == "SELECT VERSION()":
            return [[mysql_version]]
        return None

    def _make_cursor_mock(*_):
        return MagicMock(execute=execute_mock, close=close_mock, fetchall=fetchall_mock)

    dbapi_connection = MagicMock(cursor=_make_cursor_mock)

    database_engine = util.setup_connection_for_dialect(
        instance_mock, "mysql", dbapi_connection, True
    )
    assert database_engine is not None
    assert database_engine.optimizer.slow_range_in_select is False
    assert database_engine.optimizer.slow_dependent_subquery is True

    assert "minimum supported version" not in caplog.text


@pytest.mark.parametrize(
    ("pgsql_version", "pgsql_version_num", "message"),
    [
        (
            "11.12 (Debian 11.12-1.pgdg100+1)",
            "110012",
            "Version 11.12 of PostgreSQL is not supported;"
            " minimum supported version is 12.0.",
        ),
        (
            "9.2.10",
            "90210",
            "Version 9.2.10 of PostgreSQL is not supported;"
            " minimum supported version is 12.0.",
        ),
        (
            "11beta3",
            "110000",
            "Version 11.0 of PostgreSQL is not supported;"
            " minimum supported version is 12.0.",
        ),
        (
            "unexpected",
            "110012",
            "Version 11.12 of PostgreSQL is not supported;"
            " minimum supported version is 12.0.",
        ),
    ],
)
def test_fail_outdated_pgsql(
    caplog: pytest.LogCaptureFixture,
    pgsql_version: str,
    pgsql_version_num: str,
    message: str,
) -> None:
    """Test setting up the connection for an outdated PostgreSQL version."""
    instance_mock = MagicMock()
    execute_args = []
    close_mock = MagicMock()

    def execute_mock(statement):
        nonlocal execute_args
        execute_args.append(statement)

    def fetchall_mock():
        nonlocal execute_args
        return {
            "SHOW server_version": [[pgsql_version]],
            "SHOW server_version_num": [[pgsql_version_num]],
        }[execute_args[-1]]

    def _make_cursor_mock(*_):
        return MagicMock(execute=execute_mock, close=close_mock, fetchall=fetchall_mock)

    dbapi_connection = MagicMock(cursor=_make_cursor_mock)

    with pytest.raises(UnsupportedDialect):
        util.setup_connection_for_dialect(
            instance_mock, "postgresql", dbapi_connection, True
        )

    assert message in caplog.text


@pytest.mark.parametrize(
    ("pgsql_version", "pgsql_version_num", "expected_version"),
    [
        ("14.0 (Debian 14.0-1.pgdg110+1)", "140000", "14.0"),
        ("19beta3", "190000", "19.0"),
        ("19beta3 (Debian 19~beta3-1.pgdg14+1)", "190000", "19.0"),
        ("19rc1", "190000", "19.0"),
    ],
)
def test_supported_pgsql(
    caplog: pytest.LogCaptureFixture,
    pgsql_version: str,
    pgsql_version_num: str,
    expected_version: str,
) -> None:
    """Test setting up the connection for a supported PostgreSQL version."""
    instance_mock = MagicMock()
    execute_args = []
    close_mock = MagicMock()

    def execute_mock(statement):
        nonlocal execute_args
        execute_args.append(statement)

    def fetchall_mock():
        nonlocal execute_args
        return {
            "SHOW server_version": [[pgsql_version]],
            "SHOW server_version_num": [[pgsql_version_num]],
        }[execute_args[-1]]

    def _make_cursor_mock(*_):
        return MagicMock(execute=execute_mock, close=close_mock, fetchall=fetchall_mock)

    dbapi_connection = MagicMock(cursor=_make_cursor_mock)

    database_engine = util.setup_connection_for_dialect(
        instance_mock, "postgresql", dbapi_connection, True
    )

    assert "minimum supported version" not in caplog.text
    assert database_engine is not None
    assert str(database_engine.version) == expected_version
    assert database_engine.optimizer.slow_range_in_select is True
    assert database_engine.optimizer.slow_dependent_subquery is False


@pytest.mark.parametrize(
    ("sqlite_version", "message"),
    [
        (
            "3.30.0",
            "Version 3.30.0 of SQLite is not supported;"
            " minimum supported version is 3.40.1.",
        ),
        (
            "2.0.0",
            "Version 2.0.0 of SQLite is not supported;"
            " minimum supported version is 3.40.1.",
        ),
    ],
)
def test_fail_outdated_sqlite(
    caplog: pytest.LogCaptureFixture, sqlite_version, message
) -> None:
    """Test setting up the connection for an outdated sqlite version."""
    instance_mock = MagicMock()
    execute_args = []
    close_mock = MagicMock()

    def execute_mock(statement):
        nonlocal execute_args
        execute_args.append(statement)

    def fetchall_mock():
        nonlocal execute_args
        if execute_args[-1] == "SELECT sqlite_version()":
            return [[sqlite_version]]
        return None

    def _make_cursor_mock(*_):
        return MagicMock(execute=execute_mock, close=close_mock, fetchall=fetchall_mock)

    dbapi_connection = MagicMock(cursor=_make_cursor_mock)

    with pytest.raises(UnsupportedDialect):
        util.setup_connection_for_dialect(
            instance_mock, "sqlite", dbapi_connection, True
        )

    assert message in caplog.text


@pytest.mark.parametrize(
    "sqlite_version",
    [
        ("3.40.1"),
        ("3.41.0"),
    ],
)
def test_supported_sqlite(caplog: pytest.LogCaptureFixture, sqlite_version) -> None:
    """Test setting up the connection for a supported sqlite version."""
    instance_mock = MagicMock()
    execute_args = []
    close_mock = MagicMock()

    def execute_mock(statement):
        nonlocal execute_args
        execute_args.append(statement)

    def fetchall_mock():
        nonlocal execute_args
        if execute_args[-1] == "SELECT sqlite_version()":
            return [[sqlite_version]]
        return None

    def _make_cursor_mock(*_):
        return MagicMock(execute=execute_mock, close=close_mock, fetchall=fetchall_mock)

    dbapi_connection = MagicMock(cursor=_make_cursor_mock)

    database_engine = util.setup_connection_for_dialect(
        instance_mock, "sqlite", dbapi_connection, True
    )

    assert "minimum supported version" not in caplog.text
    assert database_engine is not None
    assert database_engine.optimizer.slow_range_in_select is False
    assert database_engine.optimizer.slow_dependent_subquery is False


@pytest.mark.parametrize(
    ("dialect", "message"),
    [
        ("mssql", "Database mssql is not supported"),
        ("oracle", "Database oracle is not supported"),
        ("some_db", "Database some_db is not supported"),
    ],
)
def test_warn_unsupported_dialect(
    caplog: pytest.LogCaptureFixture, dialect, message
) -> None:
    """Test setting up the connection for an outdated sqlite version."""
    instance_mock = MagicMock()
    dbapi_connection = MagicMock()

    with pytest.raises(UnsupportedDialect):
        util.setup_connection_for_dialect(
            instance_mock, dialect, dbapi_connection, True
        )

    assert message in caplog.text


@pytest.mark.parametrize(
    ("mysql_version", "min_version"),
    [
        (
            "10.5.16-MariaDB",
            "10.5.17",
        ),
        (
            "10.6.8-MariaDB",
            "10.6.9",
        ),
        (
            "10.7.1-MariaDB",
            "10.7.5",
        ),
        (
            "10.8.0-MariaDB",
            "10.8.4",
        ),
    ],
)
async def test_issue_for_mariadb_with_MDEV_25020(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mysql_version,
    min_version,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test we create an issue for MariaDB versions affected.

    See https://jira.mariadb.org/browse/MDEV-25020.
    """
    instance_mock = MagicMock()
    instance_mock.hass = hass
    execute_args = []
    close_mock = MagicMock()

    def execute_mock(statement):
        nonlocal execute_args
        execute_args.append(statement)

    def fetchall_mock():
        nonlocal execute_args
        if execute_args[-1] == "SELECT VERSION()":
            return [[mysql_version]]
        return None

    def _make_cursor_mock(*_):
        return MagicMock(execute=execute_mock, close=close_mock, fetchall=fetchall_mock)

    dbapi_connection = MagicMock(cursor=_make_cursor_mock)

    database_engine = await hass.async_add_executor_job(
        util.setup_connection_for_dialect,
        instance_mock,
        "mysql",
        dbapi_connection,
        True,
    )
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, "maria_db_range_index_regression")
    assert issue is not None
    assert issue.translation_placeholders == {"min_version": min_version}

    assert database_engine is not None
    assert database_engine.optimizer.slow_range_in_select is True
    assert database_engine.optimizer.slow_dependent_subquery is False


@pytest.mark.parametrize(
    "mysql_version",
    [
        "10.5.17-MariaDB",
        "10.6.9-MariaDB",
        "10.7.5-MariaDB",
        "10.8.4-MariaDB",
        "10.9.1-MariaDB",
    ],
)
async def test_no_issue_for_mariadb_with_MDEV_25020(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mysql_version,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test we do not create an issue for MariaDB versions not affected.

    See https://jira.mariadb.org/browse/MDEV-25020.
    """
    instance_mock = MagicMock()
    instance_mock.hass = hass
    execute_args = []
    close_mock = MagicMock()

    def execute_mock(statement):
        nonlocal execute_args
        execute_args.append(statement)

    def fetchall_mock():
        nonlocal execute_args
        if execute_args[-1] == "SELECT VERSION()":
            return [[mysql_version]]
        return None

    def _make_cursor_mock(*_):
        return MagicMock(execute=execute_mock, close=close_mock, fetchall=fetchall_mock)

    dbapi_connection = MagicMock(cursor=_make_cursor_mock)

    database_engine = await hass.async_add_executor_job(
        util.setup_connection_for_dialect,
        instance_mock,
        "mysql",
        dbapi_connection,
        True,
    )
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, "maria_db_range_index_regression")
    assert issue is None

    assert database_engine is not None
    assert database_engine.optimizer.slow_range_in_select is False
    assert database_engine.optimizer.slow_dependent_subquery is False


async def test_issue_for_deprecated_pgsql_version(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test we create and delete an issue for a PostgreSQL version below the minimum."""
    instance_mock = MagicMock()
    instance_mock.hass = hass
    execute_args = []
    close_mock = MagicMock()
    reported_version = "13.2"

    def execute_mock(statement):
        nonlocal execute_args
        execute_args.append(statement)

    def fetchall_mock():
        nonlocal execute_args
        if execute_args[-1] == "SHOW server_version":
            return [[reported_version]]
        return None

    def _make_cursor_mock(*_):
        return MagicMock(execute=execute_mock, close=close_mock, fetchall=fetchall_mock)

    dbapi_connection = MagicMock(cursor=_make_cursor_mock)

    database_engine = await hass.async_add_executor_job(
        util.setup_connection_for_dialect,
        instance_mock,
        "postgresql",
        dbapi_connection,
        True,
    )
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, "database_engine_too_old")
    assert issue is not None
    assert issue.breaks_in_ha_version == "2027.3.0"
    assert issue.translation_placeholders == {
        "database_engine": "PostgreSQL",
        "server_version": "13.2",
        "min_version": "15.0",
    }
    assert database_engine is not None

    reported_version = "15.2"
    database_engine = await hass.async_add_executor_job(
        util.setup_connection_for_dialect,
        instance_mock,
        "postgresql",
        dbapi_connection,
        True,
    )
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, "database_engine_too_old") is None
    assert database_engine is not None


@pytest.mark.parametrize(
    (
        "server_version",
        "extracted_version",
        "engine_name",
        "lts_versions",
        "supported_version",
    ),
    [
        (
            "10.6.0-MariaDB",
            "10.6.0",
            "MariaDB",
            "10.11, 11.4, 11.8, 12.3",
            "11.8.1-MariaDB",
        ),
        (
            "11.5.0-MariaDB",
            "11.5.0",
            "MariaDB",
            "10.11, 11.4, 11.8, 12.3",
            "11.8.1-MariaDB",
        ),
        ("8.0.0", "8.0.0", "MySQL", "8.4, 9.7", "8.4.0"),
        ("8.2.0", "8.2.0", "MySQL", "8.4, 9.7", "9.7.0"),
    ],
)
async def test_issue_for_not_supported_lts_version(
    hass: HomeAssistant,
    server_version: str,
    extracted_version: str,
    engine_name: str,
    lts_versions: str,
    supported_version: str,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test we warn about MariaDB/MySQL versions that are not a supported LTS release."""
    instance_mock = MagicMock()
    instance_mock.hass = hass
    execute_args = []
    close_mock = MagicMock()
    reported_version = server_version

    def execute_mock(statement):
        nonlocal execute_args
        execute_args.append(statement)

    def fetchall_mock():
        nonlocal execute_args
        if execute_args[-1] == "SELECT VERSION()":
            return [[reported_version]]
        return None

    def _make_cursor_mock(*_):
        return MagicMock(execute=execute_mock, close=close_mock, fetchall=fetchall_mock)

    dbapi_connection = MagicMock(cursor=_make_cursor_mock)

    database_engine = await hass.async_add_executor_job(
        util.setup_connection_for_dialect,
        instance_mock,
        "mysql",
        dbapi_connection,
        True,
    )
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, "database_engine_not_supported_lts")
    assert issue is not None
    assert issue.breaks_in_ha_version == "2027.3.0"
    assert issue.translation_placeholders == {
        "database_engine": engine_name,
        "server_version": extracted_version,
        "lts_versions": lts_versions,
    }
    assert database_engine is not None

    reported_version = supported_version
    database_engine = await hass.async_add_executor_job(
        util.setup_connection_for_dialect,
        instance_mock,
        "mysql",
        dbapi_connection,
        True,
    )
    await hass.async_block_till_done()

    assert (
        issue_registry.async_get_issue(DOMAIN, "database_engine_not_supported_lts")
        is None
    )
    assert database_engine is not None


@pytest.mark.parametrize(
    "server_version",
    [
        # One major above the newest series in the generated version data, so these
        # stay newer than we know about when endoflife.date reports new releases.
        f"{util.SUPPORTED_MARIA_DB_LTS.latest_non_lts_series[0] + 1}.0.0-MariaDB",
        f"{util.SUPPORTED_MYSQL_LTS.latest_non_lts_series[0] + 1}.0.0",
    ],
)
async def test_no_issue_for_future_database_version(
    hass: HomeAssistant,
    server_version: str,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test we assume versions newer than the latest known non-LTS release are supported."""
    instance_mock = MagicMock()
    instance_mock.hass = hass
    execute_args = []
    close_mock = MagicMock()

    def execute_mock(statement):
        nonlocal execute_args
        execute_args.append(statement)

    def fetchall_mock():
        nonlocal execute_args
        if execute_args[-1] == "SELECT VERSION()":
            return [[server_version]]
        return None

    def _make_cursor_mock(*_):
        return MagicMock(execute=execute_mock, close=close_mock, fetchall=fetchall_mock)

    dbapi_connection = MagicMock(cursor=_make_cursor_mock)

    database_engine = await hass.async_add_executor_job(
        util.setup_connection_for_dialect,
        instance_mock,
        "mysql",
        dbapi_connection,
        True,
    )
    await hass.async_block_till_done()

    assert (
        issue_registry.async_get_issue(DOMAIN, "database_engine_not_supported_lts")
        is None
    )
    assert database_engine is not None


@pytest.mark.skip_on_db_engine(["mysql", "postgresql"])
@pytest.mark.usefixtures("skip_by_db_engine")
async def test_basic_sanity_check(
    hass: HomeAssistant, setup_recorder: None, recorder_db_url: str
) -> None:
    """Test the basic sanity checks with a missing table.

    This test is specific for SQLite.
    """
    cursor = util.get_instance(hass).engine.raw_connection().cursor()

    assert util.basic_sanity_check(cursor) is True

    cursor.execute("DROP TABLE states;")

    with pytest.raises(sqlite3.DatabaseError):
        util.basic_sanity_check(cursor)


@pytest.mark.skip_on_db_engine(["mysql", "postgresql"])
@pytest.mark.usefixtures("skip_by_db_engine")
async def test_combined_checks(
    hass: HomeAssistant,
    setup_recorder: None,
    caplog: pytest.LogCaptureFixture,
    recorder_db_url: str,
) -> None:
    """Run Checks on the open database.

    This test is specific for SQLite.
    """
    instance = util.get_instance(hass)
    instance.db_retry_wait = 0

    cursor = instance.engine.raw_connection().cursor()

    assert util.run_checks_on_open_db("fake_db_path", cursor) is None
    assert "could not validate that the sqlite3 database" in caplog.text

    caplog.clear()

    # We are patching recorder.util here in order
    # to avoid creating the full database on disk
    with patch(
        "homeassistant.components.recorder.util.basic_sanity_check", return_value=False
    ):
        caplog.clear()
        assert util.run_checks_on_open_db("fake_db_path", cursor) is None
        assert "could not validate that the sqlite3 database" in caplog.text

    # We are patching recorder.util here in order
    # to avoid creating the full database on disk
    with patch("homeassistant.components.recorder.util.last_run_was_recently_clean"):
        caplog.clear()
        assert util.run_checks_on_open_db("fake_db_path", cursor) is None
        assert "restarted cleanly and passed the basic sanity check" in caplog.text

    caplog.clear()
    with (
        patch(
            "homeassistant.components.recorder.util.last_run_was_recently_clean",
            side_effect=sqlite3.DatabaseError,
        ),
        pytest.raises(sqlite3.DatabaseError),
    ):
        util.run_checks_on_open_db("fake_db_path", cursor)

    caplog.clear()
    with (
        patch(
            "homeassistant.components.recorder.util.last_run_was_recently_clean",
            side_effect=sqlite3.DatabaseError,
        ),
        pytest.raises(sqlite3.DatabaseError),
    ):
        util.run_checks_on_open_db("fake_db_path", cursor)

    cursor.execute("DROP TABLE events;")

    caplog.clear()
    with pytest.raises(sqlite3.DatabaseError):
        util.run_checks_on_open_db("fake_db_path", cursor)

    caplog.clear()
    with pytest.raises(sqlite3.DatabaseError):
        util.run_checks_on_open_db("fake_db_path", cursor)


async def test_end_incomplete_runs(
    hass: HomeAssistant, setup_recorder: None, caplog: pytest.LogCaptureFixture
) -> None:
    """Ensure we can end incomplete runs."""
    with session_scope(hass=hass) as session:
        run_info = run_information_with_session(session)
        assert isinstance(run_info, RecorderRuns)
        assert run_info.closed_incorrect is False

        now = dt_util.utcnow()
        end_incomplete_runs(session, now)
        run_info = run_information_with_session(session)
        assert run_info.closed_incorrect is True
        assert process_timestamp(run_info.end) == now
        session.flush()

        later = dt_util.utcnow()
        end_incomplete_runs(session, later)
        run_info = run_information_with_session(session)
        assert process_timestamp(run_info.end) == now

    assert "Ended unfinished session" in caplog.text


@pytest.mark.skip_on_db_engine(["mysql", "postgresql"])
@pytest.mark.usefixtures("skip_by_db_engine")
async def test_periodic_db_cleanups(
    hass: HomeAssistant, setup_recorder: None, recorder_db_url: str
) -> None:
    """Test periodic db cleanups.

    This test is specific for SQLite.
    """
    with patch.object(util.get_instance(hass).engine, "connect") as connect_mock:
        util.periodic_db_cleanups(util.get_instance(hass))

    text_obj = connect_mock.return_value.__enter__.return_value.execute.mock_calls[0][
        1
    ][0]
    assert isinstance(text_obj, TextClause)
    assert str(text_obj) == "PRAGMA wal_checkpoint(TRUNCATE);"


@pytest.mark.skip_on_db_engine(["mysql", "postgresql"])
@pytest.mark.usefixtures("skip_by_db_engine")
@pytest.mark.parametrize("persistent_database", [True])
async def test_write_lock_db(
    async_setup_recorder_instance: RecorderInstanceGenerator,
    hass: HomeAssistant,
    recorder_db_url: str,
) -> None:
    """Test database write lock.

    This is only supported for SQLite.

    Use file DB, in memory DB cannot do write locks.
    """

    config = {recorder.CONF_DB_URL: recorder_db_url + "?timeout=0.1"}
    instance = await async_setup_recorder_instance(hass, config)
    await hass.async_block_till_done()

    def _drop_table():
        with instance.engine.connect() as connection:
            connection.execute(text("DROP TABLE events;"))

    instance.recorder_and_worker_thread_ids.add(threading.get_ident())
    with util.write_lock_db_sqlite(instance), pytest.raises(OperationalError):
        # Database should be locked now, try writing SQL command
        # This needs to be called in another thread since
        # the lock method is BEGIN IMMEDIATE and since we have
        # a connection per thread with sqlite now, we cannot do it
        # in the same thread as the one holding the lock since it
        # would be allowed to proceed as the goal is to prevent
        # all the other threads from accessing the database
        await instance.async_add_executor_job(_drop_table)


def test_is_second_sunday() -> None:
    """Test we can find the second sunday of the month."""
    assert is_second_sunday(datetime(2022, 1, 9, 0, 0, 0, tzinfo=dt_util.UTC)) is True
    assert is_second_sunday(datetime(2022, 2, 13, 0, 0, 0, tzinfo=dt_util.UTC)) is True
    assert is_second_sunday(datetime(2022, 3, 13, 0, 0, 0, tzinfo=dt_util.UTC)) is True
    assert is_second_sunday(datetime(2022, 4, 10, 0, 0, 0, tzinfo=dt_util.UTC)) is True
    assert is_second_sunday(datetime(2022, 5, 8, 0, 0, 0, tzinfo=dt_util.UTC)) is True

    assert is_second_sunday(datetime(2022, 1, 10, 0, 0, 0, tzinfo=dt_util.UTC)) is False


def test_build_mysqldb_conv() -> None:
    """Test building the MySQLdb connect conv param."""
    mock_converters = Mock(conversions={"original": "preserved"})
    mock_constants = Mock(FIELD_TYPE=Mock(DATETIME="DATETIME"))
    with patch.dict(
        "sys.modules",
        **{"MySQLdb.constants": mock_constants, "MySQLdb.converters": mock_converters},
    ):
        conv = util.build_mysqldb_conv()

    assert conv["original"] == "preserved"
    assert conv["DATETIME"]("INVALID") is None
    assert conv["DATETIME"]("2022-05-13T22:33:12.741") == datetime(
        2022, 5, 13, 22, 33, 12, 741000, tzinfo=None
    )


@pytest.mark.parametrize("persistent_database", [True])
@patch("homeassistant.components.recorder.util.QUERY_RETRY_WAIT", 0)
async def test_execute_recovers_after_lost_connection(
    hass: HomeAssistant,
    setup_recorder: None,
) -> None:
    """Test execute reconnects and returns rows after the connection is lost.

    The database must survive the lost connection, which an in-memory SQLite
    database does not.
    """
    instance = recorder.get_instance(hass)
    hass.states.async_set("sensor.on", "on")
    await async_wait_recording_done(hass)

    def _query() -> None:
        with session_scope(hass=hass, read_only=True) as session:
            query = session.query(StatesMeta).limit(1)
            # Simulate a lost connection: the session object stays intact and unaware
            session.connection().invalidate()
            assert len(util.execute(query)) == 1

    await instance.async_add_executor_job(_query)


@pytest.mark.parametrize("persistent_database", [True])
@patch("homeassistant.components.recorder.util.QUERY_RETRY_WAIT", 0)
async def test_execute_stmt_lambda_element_recovers_after_lost_connection(
    hass: HomeAssistant,
    setup_recorder: None,
) -> None:
    """Test execute_stmt_lambda_element reconnects after the connection is lost."""
    instance = recorder.get_instance(hass)
    hass.states.async_set("sensor.on", "on")
    new_state = hass.states.get("sensor.on")
    await async_wait_recording_done(hass)

    def _query() -> None:
        with session_scope(hass=hass, read_only=True) as session:
            metadata_id = instance.states_meta_manager.get("sensor.on", session, True)
            start_time_ts = dt_util.utcnow().timestamp()
            stmt = lambda_stmt(
                lambda: _get_single_entity_start_time_stmt(
                    start_time_ts, metadata_id, False, False, False
                )
            )
            session.connection().invalidate()

            rows = util.execute_stmt_lambda_element(session, stmt)
            assert rows[0].state == new_state.state
            assert rows[0].metadata_id == metadata_id

    await instance.async_add_executor_job(_query)


def _execute_failing_once(session: Session) -> Any:
    """Run a query through execute which fails on the first attempt."""
    query = MagicMock(session=session)
    query.all.side_effect = [OperationalError("SELECT", {}, Exception()), ["row"]]
    return util.execute(query)


def _execute_stmt_lambda_element_failing_once(session: Session) -> Any:
    """Run a statement through execute_stmt_lambda_element which fails once."""
    result = MagicMock()
    result.all.return_value = ["row"]
    with patch.object(
        session,
        "execute",
        side_effect=[OperationalError("SELECT", {}, Exception()), result],
    ):
        return util.execute_stmt_lambda_element(session, MagicMock())


def _execute_select_failing_once(session: Session) -> Any:
    """Run a statement through execute_select which fails once."""
    result = MagicMock()
    result.all.return_value = ["row"]
    connection = MagicMock()
    connection.execute.side_effect = [
        OperationalError("SELECT", {}, Exception()),
        result,
    ]
    with patch.object(session, "connection", return_value=connection):
        return util.execute_select(session, MagicMock(), {})


QUERIES_FAILING_ONCE = [
    pytest.param(_execute_failing_once, id="execute"),
    pytest.param(
        _execute_stmt_lambda_element_failing_once, id="execute_stmt_lambda_element"
    ),
    pytest.param(_execute_select_failing_once, id="execute_select"),
]


@pytest.mark.parametrize(
    ("read_only", "pending_write_kept"),
    [
        pytest.param(True, False, id="read_only_session_rolled_back"),
        pytest.param(False, True, id="write_session_not_rolled_back"),
    ],
)
@pytest.mark.parametrize("run_query", QUERIES_FAILING_ONCE)
@patch("homeassistant.components.recorder.util.QUERY_RETRY_WAIT", 0)
async def test_query_retry_only_rolls_back_read_only_session(
    hass: HomeAssistant,
    setup_recorder: None,
    run_query: Callable[[Session], Any],
    read_only: bool,
    pending_write_kept: bool,
) -> None:
    """Test a failed query only rolls back a read-only session before retrying.

    A read-only session is never committed, so rolling it back loses nothing. A
    session holding writes must not be rolled back, as the retry would then succeed
    and the caller would go on to commit what is left of its unit of work.
    """
    with session_scope(hass=hass, read_only=read_only) as session:
        pending_write = RecorderRuns(start=dt_util.utcnow())
        session.add(pending_write)

        run_query(session)

        assert (pending_write in session.new) is pending_write_kept
        # Don't commit the pending write when the scope ends
        session.expunge_all()


@pytest.mark.parametrize("run_query", QUERIES_FAILING_ONCE)
@patch("homeassistant.components.recorder.util.QUERY_RETRY_WAIT", 0)
async def test_query_retry_continues_after_failed_rollback(
    hass: HomeAssistant,
    setup_recorder: None,
    caplog: pytest.LogCaptureFixture,
    run_query: Callable[[Session], Any],
) -> None:
    """Test a rollback which fails neither replaces the query error nor ends the retries."""
    with (
        session_scope(hass=hass, read_only=True) as session,
        patch.object(
            session, "rollback", side_effect=SQLAlchemyError("rollback failed")
        ),
    ):
        # The retry after the failed rollback returns the rows
        assert run_query(session) == ["row"]

    assert "rollback failed" in caplog.text


@patch("homeassistant.components.recorder.util.QUERY_RETRY_WAIT", 0)
async def test_execute_stmt_lambda_element(
    hass: HomeAssistant,
    setup_recorder: None,
) -> None:
    """Test executing with execute_stmt_lambda_element."""
    instance = recorder.get_instance(hass)
    hass.states.async_set("sensor.on", "on")
    new_state = hass.states.get("sensor.on")
    await async_wait_recording_done(hass)
    all_calls = 0

    class MockExecutor:
        def __init__(self, stmt) -> None:
            assert isinstance(stmt, StatementLambdaElement)

        def all(self):
            nonlocal all_calls
            all_calls += 1
            if all_calls == 2:
                return ["mock_row"]
            raise SQLAlchemyError

    with session_scope(hass=hass) as session:
        metadata_id = instance.states_meta_manager.get("sensor.on", session, True)
        start_time_ts = dt_util.utcnow().timestamp()
        stmt = lambda_stmt(
            lambda: _get_single_entity_start_time_stmt(
                start_time_ts, metadata_id, False, False, False
            )
        )
        rows = util.execute_stmt_lambda_element(session, stmt)
        assert isinstance(rows, list)
        assert rows[0].state == new_state.state
        assert rows[0].metadata_id == metadata_id

        rows = util.execute_stmt_lambda_element(session, stmt, orm_rows=False)
        assert isinstance(rows, list)
        assert rows[0].state == new_state.state
        assert rows[0].metadata_id == metadata_id

        with patch.object(session, "execute", MockExecutor):
            rows = util.execute_stmt_lambda_element(session, stmt)
            assert rows == ["mock_row"]


@pytest.mark.parametrize(
    ("start_time", "periods"),
    [
        (
            # Test 00:25 local time, during DST
            datetime(2022, 10, 21, 7, 25, 50, 123, tzinfo=UTC),
            {
                ("hour", 0): ("2022-10-21T07:00:00", "2022-10-21T08:00:00"),
                ("hour", -1): ("2022-10-21T06:00:00", "2022-10-21T07:00:00"),
                ("hour", 1): ("2022-10-21T08:00:00", "2022-10-21T09:00:00"),
                ("day", 0): ("2022-10-21T07:00:00", "2022-10-22T07:00:00"),
                ("day", -1): ("2022-10-20T07:00:00", "2022-10-21T07:00:00"),
                ("day", 1): ("2022-10-22T07:00:00", "2022-10-23T07:00:00"),
                ("week", 0): ("2022-10-17T07:00:00", "2022-10-24T07:00:00"),
                ("week", -1): ("2022-10-10T07:00:00", "2022-10-17T07:00:00"),
                ("week", 1): ("2022-10-24T07:00:00", "2022-10-31T07:00:00"),
                ("month", 0): ("2022-10-01T07:00:00", "2022-11-01T07:00:00"),
                ("month", -1): ("2022-09-01T07:00:00", "2022-10-01T07:00:00"),
                ("month", -12): ("2021-10-01T07:00:00", "2021-11-01T07:00:00"),
                ("month", 1): ("2022-11-01T07:00:00", "2022-12-01T08:00:00"),
                ("month", 2): ("2022-12-01T08:00:00", "2023-01-01T08:00:00"),
                ("month", 3): ("2023-01-01T08:00:00", "2023-02-01T08:00:00"),
                ("month", 12): ("2023-10-01T07:00:00", "2023-11-01T07:00:00"),
                ("month", 13): ("2023-11-01T07:00:00", "2023-12-01T08:00:00"),
                ("month", 14): ("2023-12-01T08:00:00", "2024-01-01T08:00:00"),
                ("year", 0): ("2022-01-01T08:00:00", "2023-01-01T08:00:00"),
                ("year", -1): ("2021-01-01T08:00:00", "2022-01-01T08:00:00"),
                ("year", 1): ("2023-01-01T08:00:00", "2024-01-01T08:00:00"),
            },
        ),
        (
            # Test 00:25 local time, standard time, February 28th a leap year
            datetime(2024, 2, 28, 8, 25, 50, 123, tzinfo=UTC),
            {
                ("hour", 0): ("2024-02-28T08:00:00", "2024-02-28T09:00:00"),
                ("hour", -1): ("2024-02-28T07:00:00", "2024-02-28T08:00:00"),
                ("hour", 1): ("2024-02-28T09:00:00", "2024-02-28T10:00:00"),
                ("day", 0): ("2024-02-28T08:00:00", "2024-02-29T08:00:00"),
                ("day", -1): ("2024-02-27T08:00:00", "2024-02-28T08:00:00"),
                ("day", 1): ("2024-02-29T08:00:00", "2024-03-01T08:00:00"),
                ("week", 0): ("2024-02-26T08:00:00", "2024-03-04T08:00:00"),
                ("week", -1): ("2024-02-19T08:00:00", "2024-02-26T08:00:00"),
                ("week", 1): ("2024-03-04T08:00:00", "2024-03-11T07:00:00"),
                ("month", 0): ("2024-02-01T08:00:00", "2024-03-01T08:00:00"),
                ("month", -1): ("2024-01-01T08:00:00", "2024-02-01T08:00:00"),
                ("month", -2): ("2023-12-01T08:00:00", "2024-01-01T08:00:00"),
                ("month", -3): ("2023-11-01T07:00:00", "2023-12-01T08:00:00"),
                ("month", -12): ("2023-02-01T08:00:00", "2023-03-01T08:00:00"),
                ("month", -13): ("2023-01-01T08:00:00", "2023-02-01T08:00:00"),
                ("month", -14): ("2022-12-01T08:00:00", "2023-01-01T08:00:00"),
                ("month", 1): ("2024-03-01T08:00:00", "2024-04-01T07:00:00"),
                ("year", 0): ("2024-01-01T08:00:00", "2025-01-01T08:00:00"),
                ("year", -1): ("2023-01-01T08:00:00", "2024-01-01T08:00:00"),
                ("year", 1): ("2025-01-01T08:00:00", "2026-01-01T08:00:00"),
            },
        ),
    ],
)
async def test_resolve_period(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    start_time: datetime,
    periods: dict[tuple[str, int], tuple[str, str]],
) -> None:
    """Test resolve_period."""
    assert hass.config.time_zone == "US/Pacific"
    freezer.move_to(start_time)

    now = dt_util.utcnow()

    for period_def, expected_period in periods.items():
        start_t, end_t = resolve_period(
            {"calendar": {"period": period_def[0], "offset": period_def[1]}}
        )
        assert start_t.isoformat() == f"{expected_period[0]}+00:00"
        assert end_t.isoformat() == f"{expected_period[1]}+00:00"

    # Fixed period
    assert resolve_period({}) == (None, None)

    assert resolve_period({"fixed_period": {"end_time": now}}) == (None, now)

    assert resolve_period({"fixed_period": {"start_time": now}}) == (now, None)

    assert resolve_period({"fixed_period": {"end_time": now, "start_time": now}}) == (
        now,
        now,
    )

    # Rolling window
    assert resolve_period(
        {"rolling_window": {"duration": timedelta(hours=1, minutes=25)}}
    ) == (now - timedelta(hours=1, minutes=25), now)

    assert resolve_period(
        {
            "rolling_window": {
                "duration": timedelta(hours=1),
                "offset": timedelta(minutes=-25),
            }
        }
    ) == (now - timedelta(hours=1, minutes=25), now - timedelta(minutes=25))


NonRetryable = OperationalError(None, None, BaseException())
Retryable = OperationalError(None, None, BaseException(RETRYABLE_MYSQL_ERRORS[0], ""))


@pytest.mark.parametrize(
    ("side_effect", "dialect", "retval", "expected_result", "num_calls"),
    [
        (None, SupportedDialect.MYSQL, None, does_not_raise(), 1),
        (ValueError, SupportedDialect.MYSQL, None, pytest.raises(ValueError), 1),
        (
            NonRetryable,
            SupportedDialect.MYSQL,
            None,
            pytest.raises(OperationalError),
            1,
        ),
        (Retryable, SupportedDialect.MYSQL, None, pytest.raises(OperationalError), 5),
        (
            NonRetryable,
            SupportedDialect.SQLITE,
            None,
            pytest.raises(OperationalError),
            1,
        ),
        (Retryable, SupportedDialect.SQLITE, None, pytest.raises(OperationalError), 1),
    ],
)
def test_database_job_retry_wrapper(
    side_effect: Any,
    dialect: str,
    retval: Any,
    expected_result: AbstractContextManager,
    num_calls: int,
) -> None:
    """Test database_job_retry_wrapper."""

    instance = Mock()
    instance.db_retry_wait = 0
    instance.engine.dialect.name = dialect
    mock_job = Mock(side_effect=side_effect)

    @database_job_retry_wrapper("test", 5)
    def job(instance, *args, **kwargs) -> None:
        mock_job()
        return retval

    with expected_result:
        assert job(instance) == retval

    assert len(mock_job.mock_calls) == num_calls


@pytest.mark.parametrize(
    ("side_effect", "dialect", "retval", "expected_result"),
    [
        (None, SupportedDialect.MYSQL, False, does_not_raise()),
        (None, SupportedDialect.MYSQL, True, does_not_raise()),
        (ValueError, SupportedDialect.MYSQL, False, pytest.raises(ValueError)),
        (NonRetryable, SupportedDialect.MYSQL, True, does_not_raise()),
        (Retryable, SupportedDialect.MYSQL, False, does_not_raise()),
        (NonRetryable, SupportedDialect.SQLITE, True, does_not_raise()),
        (Retryable, SupportedDialect.SQLITE, True, does_not_raise()),
    ],
)
def test_retryable_database_job(
    side_effect: Any,
    retval: bool,
    expected_result: AbstractContextManager,
    dialect: str,
) -> None:
    """Test retryable_database_job."""

    instance = Mock()
    instance.db_retry_wait = 0
    instance.engine.dialect.name = dialect
    mock_job = Mock(side_effect=side_effect)

    @retryable_database_job(description="test")
    def job(instance, *args, **kwargs) -> bool:
        mock_job()
        return retval

    with expected_result:
        assert job(instance) == retval

    assert len(mock_job.mock_calls) == 1


@pytest.mark.parametrize(
    ("side_effect", "dialect", "retval", "expected_result"),
    [
        (None, SupportedDialect.MYSQL, False, does_not_raise()),
        (None, SupportedDialect.MYSQL, True, does_not_raise()),
        (ValueError, SupportedDialect.MYSQL, False, pytest.raises(ValueError)),
        (NonRetryable, SupportedDialect.MYSQL, True, does_not_raise()),
        (Retryable, SupportedDialect.MYSQL, False, does_not_raise()),
        (NonRetryable, SupportedDialect.SQLITE, True, does_not_raise()),
        (Retryable, SupportedDialect.SQLITE, True, does_not_raise()),
    ],
)
def test_retryable_database_job_method(
    side_effect: Any,
    retval: bool,
    expected_result: AbstractContextManager,
    dialect: str,
) -> None:
    """Test retryable_database_job_method."""

    instance = Mock()
    instance.db_retry_wait = 0
    instance.engine.dialect.name = dialect
    mock_job = Mock(side_effect=side_effect)

    class Test:
        @retryable_database_job_method(description="test")
        def job(self, instance, *args, **kwargs) -> bool:
            mock_job()
            return retval

    test = Test()
    with expected_result:
        assert test.job(instance) == retval

    assert len(mock_job.mock_calls) == 1


@pytest.mark.parametrize(
    ("time_zone", "now", "offset", "expected_start", "expected_end"),
    [
        pytest.param(
            "US/Pacific",
            # 01:30 PDT, before the fall-back
            datetime(2022, 11, 6, 8, 30, tzinfo=UTC),
            0,
            "2022-11-06T08:00:00+00:00",
            "2022-11-06T09:00:00+00:00",
            id="fall_back_first_occurrence",
        ),
        pytest.param(
            "US/Pacific",
            # 01:30 PST, the repeated hour after the fall-back
            datetime(2022, 11, 6, 9, 30, tzinfo=UTC),
            0,
            "2022-11-06T09:00:00+00:00",
            "2022-11-06T10:00:00+00:00",
            id="fall_back_repeated_occurrence",
        ),
        pytest.param(
            "US/Pacific",
            datetime(2022, 11, 6, 9, 30, tzinfo=UTC),
            -1,
            "2022-11-06T08:00:00+00:00",
            "2022-11-06T09:00:00+00:00",
            id="fall_back_repeated_occurrence_previous_hour",
        ),
        pytest.param(
            "US/Pacific",
            # 03:30 PDT, right after the spring-forward
            datetime(2022, 3, 13, 10, 30, tzinfo=UTC),
            -1,
            "2022-03-13T09:00:00+00:00",
            "2022-03-13T10:00:00+00:00",
            id="spring_forward_previous_hour",
        ),
        pytest.param(
            "Australia/Lord_Howe",
            # 02:45 +11:00, in the half-hour left after the spring-forward
            datetime(2022, 10, 1, 15, 45, tzinfo=UTC),
            0,
            "2022-10-01T15:30:00+00:00",
            "2022-10-01T16:00:00+00:00",
            id="half_hour_spring_forward",
        ),
        pytest.param(
            "Australia/Lord_Howe",
            datetime(2022, 10, 1, 15, 45, tzinfo=UTC),
            -1,
            "2022-10-01T14:30:00+00:00",
            "2022-10-01T15:30:00+00:00",
            id="half_hour_spring_forward_previous_hour",
        ),
        pytest.param(
            "Australia/Lord_Howe",
            # 01:45 +10:30, before the spring-forward
            datetime(2022, 10, 1, 15, 15, tzinfo=UTC),
            1,
            "2022-10-01T15:30:00+00:00",
            "2022-10-01T16:00:00+00:00",
            id="half_hour_spring_forward_next_hour",
        ),
        pytest.param(
            "Australia/Lord_Howe",
            # 03:15 +11:00
            datetime(2022, 10, 1, 16, 15, tzinfo=UTC),
            -1,
            "2022-10-01T15:30:00+00:00",
            "2022-10-01T16:00:00+00:00",
            id="half_hour_spring_forward_from_next_hour",
        ),
        pytest.param(
            "Australia/Lord_Howe",
            # 01:45 +10:30, in the repeated half-hour after the fall-back
            datetime(2022, 4, 2, 15, 15, tzinfo=UTC),
            0,
            "2022-04-02T15:00:00+00:00",
            "2022-04-02T15:30:00+00:00",
            id="half_hour_fall_back_repeated",
        ),
        pytest.param(
            "Australia/Lord_Howe",
            datetime(2022, 4, 2, 15, 15, tzinfo=UTC),
            -1,
            "2022-04-02T14:00:00+00:00",
            "2022-04-02T15:00:00+00:00",
            id="half_hour_fall_back_repeated_previous_hour",
        ),
        pytest.param(
            "Australia/Lord_Howe",
            # 01:45 +11:00, before the fall-back
            datetime(2022, 4, 2, 14, 45, tzinfo=UTC),
            1,
            "2022-04-02T15:00:00+00:00",
            "2022-04-02T15:30:00+00:00",
            id="half_hour_fall_back_next_hour",
        ),
        pytest.param(
            "Australia/Lord_Howe",
            # 02:15 +10:30
            datetime(2022, 4, 2, 15, 45, tzinfo=UTC),
            -1,
            "2022-04-02T15:00:00+00:00",
            "2022-04-02T15:30:00+00:00",
            id="half_hour_fall_back_from_next_hour",
        ),
        pytest.param(
            "Antarctica/Casey",
            # 03:26 +11:00, after the offset changed from +08:00 at 00:01
            datetime(2022, 10, 1, 16, 26, 13, tzinfo=UTC),
            -1,
            "2022-10-01T16:00:00+00:00",
            "2022-10-01T16:01:00+00:00",
            id="offset_change_within_hour",
        ),
        pytest.param(
            "Pacific/Chatham",
            # 03:50 +13:45, after the spring-forward from 02:45 +12:45
            datetime(2022, 9, 24, 14, 5, tzinfo=UTC),
            0,
            "2022-09-24T14:00:00+00:00",
            "2022-09-24T14:15:00+00:00",
            id="three_quarter_hour_spring_forward",
        ),
        pytest.param(
            "Pacific/Chatham",
            datetime(2022, 9, 24, 14, 5, tzinfo=UTC),
            -1,
            "2022-09-24T13:15:00+00:00",
            "2022-09-24T14:00:00+00:00",
            id="three_quarter_hour_spring_forward_previous_hour",
        ),
        pytest.param(
            "Pacific/Chatham",
            datetime(2022, 9, 24, 14, 5, tzinfo=UTC),
            1,
            "2022-09-24T14:15:00+00:00",
            "2022-09-24T15:15:00+00:00",
            id="three_quarter_hour_spring_forward_next_hour",
        ),
        pytest.param(
            "Pacific/Chatham",
            # 02:55 +12:45, after the fall-back from 03:45 +13:45
            datetime(2022, 4, 2, 14, 10, tzinfo=UTC),
            0,
            "2022-04-02T14:00:00+00:00",
            "2022-04-02T14:15:00+00:00",
            id="three_quarter_hour_fall_back",
        ),
        pytest.param(
            "Pacific/Chatham",
            datetime(2022, 4, 2, 14, 10, tzinfo=UTC),
            -1,
            "2022-04-02T13:15:00+00:00",
            "2022-04-02T14:00:00+00:00",
            id="three_quarter_hour_fall_back_previous_hour",
        ),
        pytest.param(
            "Pacific/Chatham",
            datetime(2022, 4, 2, 14, 10, tzinfo=UTC),
            1,
            "2022-04-02T14:15:00+00:00",
            "2022-04-02T15:15:00+00:00",
            id="three_quarter_hour_fall_back_next_hour",
        ),
        pytest.param(
            "US/Pacific",
            datetime(2022, 11, 6, 9, 30, tzinfo=UTC),
            10**6,
            "2136-12-05T01:00:00+00:00",
            "2136-12-05T02:00:00+00:00",
            id="huge_offset",
        ),
        pytest.param(
            "Australia/Lord_Howe",
            datetime(2022, 10, 1, 15, 45, tzinfo=UTC),
            100000,
            "2034-02-26T20:00:00+00:00",
            "2034-02-26T21:00:00+00:00",
            id="large_offset_half_hour_dst",
        ),
        pytest.param(
            "Australia/Lord_Howe",
            datetime(2022, 10, 1, 15, 45, tzinfo=UTC),
            -100000,
            "2011-05-06T10:30:00+00:00",
            "2011-05-06T11:30:00+00:00",
            id="large_negative_offset_half_hour_dst",
        ),
        pytest.param(
            "Pacific/Chatham",
            datetime(2022, 9, 24, 14, 5, tzinfo=UTC),
            100000,
            "2034-02-19T07:15:00+00:00",
            "2034-02-19T08:15:00+00:00",
            id="large_offset_three_quarter_hour_dst",
        ),
        pytest.param(
            "Pacific/Chatham",
            datetime(2022, 9, 24, 14, 5, tzinfo=UTC),
            -100000,
            "2011-04-29T20:15:00+00:00",
            "2011-04-29T21:15:00+00:00",
            id="large_negative_offset_three_quarter_hour_dst",
        ),
    ],
)
async def test_resolve_period_hour_dst(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    time_zone: str,
    now: datetime,
    offset: int,
    expected_start: str,
    expected_end: str,
) -> None:
    """Test calendar hours follow local hours around DST changes."""
    await hass.config.async_set_time_zone(time_zone)
    freezer.move_to(now)

    start_t, end_t = resolve_period({"calendar": {"period": "hour", "offset": offset}})
    assert start_t.isoformat() == expected_start
    assert end_t.isoformat() == expected_end
