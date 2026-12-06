"""SQLAlchemy util functions."""

from collections.abc import Callable, Generator, Iterable, Sequence
import contextlib
from contextlib import contextmanager
from datetime import date, datetime, timedelta
import functools
import hashlib
import logging
import os
from pathlib import Path
import re
import socket
import stat
import time
from typing import TYPE_CHECKING, Any, Concatenate, NamedTuple, NoReturn, cast

from awesomeversion import (
    AwesomeVersion,
    AwesomeVersionException,
    AwesomeVersionStrategy,
)
import ciso8601
import probatio
from sqlalchemy import inspect, make_url, text
from sqlalchemy.engine import URL, Result, Row
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.exc import OperationalError, SQLAlchemyError, StatementError
from sqlalchemy.orm.query import Query
from sqlalchemy.orm.session import Session
from sqlalchemy.sql.lambdas import StatementLambdaElement
from sqlalchemy.sql.selectable import Select

from homeassistant.const import WEEKDAYS
from homeassistant.core import HomeAssistant, callback
from homeassistant.generated.recorder_database_versions import (
    SUPPORTED_DATABASE_VERSIONS,
)
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.recorder import (  # noqa: F401
    DATA_INSTANCE,
    SESSION_INFO_READ_ONLY,
    get_instance,
    session_scope,
)
from homeassistant.util import dt as dt_util

from .const import DEFAULT_MAX_BIND_VARS, DOMAIN, SupportedDialect
from .db_schema import (
    TABLE_RECORDER_RUNS,
    TABLE_SCHEMA_CHANGES,
    TABLES_TO_CHECK,
    RecorderRuns,
)
from .models import (
    DatabaseEngine,
    DatabaseOptimizer,
    StatisticPeriod,
    UnsupportedDialect,
    process_timestamp,
)

if TYPE_CHECKING:
    from sqlite3.dbapi2 import Cursor as SQLiteCursor

    from . import Recorder

_LOGGER = logging.getLogger(__name__)

RETRIES = 3
QUERY_RETRY_WAIT = 0.1
SQLITE3_POSTFIXES = ["", "-wal", "-shm"]

CORRUPT_DATABASE_ISSUE_PREFIX = "corrupt_database_files"
# The UTC isoformat() time that move_away_broken_database appends.
CORRUPT_DATABASE_TIME = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{6})?\+00:00"
)


# Our minimum versions for each database
#
# Older MariaDB suffers https://jira.mariadb.org/browse/MDEV-25020
# which is fixed in 10.5.17, 10.6.9, 10.7.5, 10.8.4
#
def _simple_version(version: str) -> AwesomeVersion:
    """Return a simple version."""
    return AwesomeVersion(version, ensure_strategy=AwesomeVersionStrategy.SIMPLEVER)


MIN_VERSION_MARIA_DB = _simple_version("10.3.0")
RECOMMENDED_MIN_VERSION_MARIA_DB = _simple_version("10.5.17")
MARIADB_WITH_FIXED_IN_QUERIES_105 = _simple_version("10.5.17")
MARIA_DB_106 = _simple_version("10.6.0")
MARIADB_WITH_FIXED_IN_QUERIES_106 = _simple_version("10.6.9")
RECOMMENDED_MIN_VERSION_MARIA_DB_106 = _simple_version("10.6.9")
MARIA_DB_107 = _simple_version("10.7.0")
RECOMMENDED_MIN_VERSION_MARIA_DB_107 = _simple_version("10.7.5")
MARIADB_WITH_FIXED_IN_QUERIES_107 = _simple_version("10.7.5")
MARIA_DB_108 = _simple_version("10.8.0")
RECOMMENDED_MIN_VERSION_MARIA_DB_108 = _simple_version("10.8.4")
MARIADB_WITH_FIXED_IN_QUERIES_108 = _simple_version("10.8.4")
MIN_VERSION_MYSQL = _simple_version("8.0.0")
MIN_VERSION_PGSQL = _simple_version("12.0")
MIN_VERSION_SQLITE = _simple_version("3.40.1")

# PostgreSQL has no LTS/short-term split, so we warn once the version drops
# below this upcoming minimum, as (version, breaks_in_ha_version).
UPCOMING_MIN_VERSION_PGSQL = (_simple_version("15.0"), "2027.3.0")


# MariaDB and MySQL ship both long-term support (LTS) releases, supported for
# years, and short-term/innovation releases, supported only until the next
# release (~3 months). We allow versions on a currently-supported (non-EoL) LTS
# series and warn against all others (short-term releases and end-of-life LTS
# series).
# Versions newer than the latest known non-LTS release are assumed supported
# so we don't warn about releases we don't know about yet.
class _LTSVersionSupport(NamedTuple):
    """Supported LTS policy for an engine that ships LTS + short-term releases."""

    supported_series: frozenset[tuple[int, int]]
    latest_non_lts_series: tuple[int, int]
    breaks_in_ha_version: str


def _parse_db_series(cycle: str) -> tuple[int, int]:
    """Parse a "<major>.<minor>" release series into a tuple."""
    major, _, minor = cycle.partition(".")
    return int(major), int(minor)


def _lts_support(engine: str, breaks_in_ha_version: str) -> _LTSVersionSupport:
    """Build the LTS support policy for an engine from the generated version file."""
    versions = SUPPORTED_DATABASE_VERSIONS[engine]
    return _LTSVersionSupport(
        supported_series=frozenset(
            _parse_db_series(cycle) for cycle in versions["supported_lts"]
        ),
        latest_non_lts_series=_parse_db_series(versions["latest_non_lts"]),
        breaks_in_ha_version=breaks_in_ha_version,
    )


SUPPORTED_MARIA_DB_LTS = _lts_support("mariadb", "2027.3.0")
SUPPORTED_MYSQL_LTS = _lts_support("mysql", "2027.3.0")


# This is the maximum time after the recorder ends the session
# before we no longer consider startup to be a "restart" and we
# should do a check on the sqlite3 database.
MAX_RESTART_TIME = timedelta(minutes=10)

# A MySQL connection whose peer went away, for example across a network partition
# around a database restart, otherwise blocks the recorder forever. Keepalive does
# not limit how long a query may run, since the server acknowledges the probes.
MYSQL_TCP_KEEPALIVE_IDLE = 60
MYSQL_TCP_KEEPALIVE_INTERVAL = 10
MYSQL_TCP_KEEPALIVE_COUNT = 6
MYSQL_TCP_USER_TIMEOUT_MS = (
    MYSQL_TCP_KEEPALIVE_IDLE + MYSQL_TCP_KEEPALIVE_INTERVAL * MYSQL_TCP_KEEPALIVE_COUNT
) * 1000
MYSQL_TCP_SOCKET_OPTIONS = tuple(
    (level, getattr(socket, name), value)
    for level, name, value in (
        (socket.SOL_SOCKET, "SO_KEEPALIVE", 1),
        # Linux names the idle time TCP_KEEPIDLE, macOS names it TCP_KEEPALIVE
        (socket.IPPROTO_TCP, "TCP_KEEPIDLE", MYSQL_TCP_KEEPALIVE_IDLE),
        (socket.IPPROTO_TCP, "TCP_KEEPALIVE", MYSQL_TCP_KEEPALIVE_IDLE),
        (socket.IPPROTO_TCP, "TCP_KEEPINTVL", MYSQL_TCP_KEEPALIVE_INTERVAL),
        (socket.IPPROTO_TCP, "TCP_KEEPCNT", MYSQL_TCP_KEEPALIVE_COUNT),
        # Keepalive only probes an idle connection, this bounds how long a
        # query sent into a partition is retransmitted
        (socket.IPPROTO_TCP, "TCP_USER_TIMEOUT", MYSQL_TCP_USER_TIMEOUT_MS),
    )
    if hasattr(socket, name)
)

# Retry when one of the following MySQL errors occurred:
RETRYABLE_MYSQL_ERRORS = (1205, 1206, 1213)
# The error codes are hard coded because the PyMySQL library may not be
# installed when using database engines other than MySQL or MariaDB.
# 1205: Lock wait timeout exceeded; try restarting transaction
# 1206: The total number of locks exceeds the lock table size
# 1213: Deadlock found when trying to get lock; try restarting transaction

FIRST_POSSIBLE_SUNDAY = 8
SUNDAY_WEEKDAY = 6
DAYS_IN_WEEK = 7


def _rollback_read_only_session(session: Session) -> None:
    """Roll back a read-only session so a retried query can reconnect.

    A query after a lost connection otherwise raises PendingRollbackError. Only a
    read-only session is rolled back: it is never committed, so nothing is lost. A
    session holding writes is left alone, a rollback would discard them while the
    retry succeeds and the caller commits what is left of its unit of work.
    """
    if not session.info.get(SESSION_INFO_READ_ONLY):
        return
    try:
        session.rollback()
    except SQLAlchemyError as err:
        _LOGGER.error("Error rolling back the session: %s", err)


def execute(qry: Query) -> list[Row]:
    """Query the database and convert the objects to HA native form.

    This method also retries a few times in the case of stale connections.
    """
    debug = _LOGGER.isEnabledFor(logging.DEBUG)
    for tryno in range(RETRIES):
        try:
            if debug:
                timer_start = time.perf_counter()
            result = qry.all()

            if debug:
                elapsed = time.perf_counter() - timer_start
                _LOGGER.debug(
                    "querying %d rows took %fs",
                    len(result),
                    elapsed,
                )

        except SQLAlchemyError as err:
            _LOGGER.error("Error executing query: %s", err)

            if tryno == RETRIES - 1:
                raise
            _rollback_read_only_session(qry.session)
            time.sleep(QUERY_RETRY_WAIT)
        else:
            return result

    # Unreachable
    raise RuntimeError  # pragma: no cover


def execute_stmt_lambda_element(
    session: Session,
    stmt: StatementLambdaElement,
    orm_rows: bool = True,
    stream: bool = False,
) -> Sequence[Row] | Result:
    """Execute a StatementLambdaElement.

    If stream is True the result is returned without building a list of
    rows, so rows can be consumed one at a time and freed right away, which
    avoids promoting large result sets into the oldest garbage collector
    generation. Errors raised while consuming the rows are not retried.
    """
    for tryno in range(RETRIES):
        try:
            if orm_rows:
                executed = session.execute(stmt)
            else:
                executed = session.connection().execute(stmt)
            if stream:
                return executed
            return executed.all()
        except SQLAlchemyError as err:
            _LOGGER.error("Error executing query: %s", err)
            if tryno == RETRIES - 1:
                raise
            _rollback_read_only_session(session)
            time.sleep(QUERY_RETRY_WAIT)

    # Unreachable
    raise RuntimeError  # pragma: no cover


def execute_stmt_lambda_element_streamed[_T](
    session: Session,
    stmt: StatementLambdaElement,
    convert: Callable[[Iterable[Row], Iterable[str]], _T],
) -> _T:
    """Execute a StatementLambdaElement and convert the rows while they are read.

    The rows and their field names are passed to convert. Rows are not kept in a
    list, so they are freed as soon as they are converted. Errors raised while
    reading the rows are not retried by execute_stmt_lambda_element, so all rows
    are read again at once when reading them fails.
    """
    result = cast(
        Result, execute_stmt_lambda_element(session, stmt, orm_rows=False, stream=True)
    )
    fields = result.keys()
    try:
        return convert(result, fields)
    except SQLAlchemyError as err:
        _LOGGER.error("Error reading rows, retrying: %s", err)
        _rollback_read_only_session(session)
        rows = cast(
            Sequence[Row], execute_stmt_lambda_element(session, stmt, orm_rows=False)
        )
        return convert(rows, fields)


def execute_select(
    session: Session, stmt: Select, params: dict[str, Any]
) -> Sequence[Row]:
    """Execute a Select with bound parameters and return all rows.

    Unlike execute_stmt_lambda_element, the statement is not analyzed on every
    call, which matters for lookups that run on every write.
    """
    for tryno in range(RETRIES):
        try:
            return session.connection().execute(stmt, params).all()
        except SQLAlchemyError as err:
            _LOGGER.error("Error executing query: %s", err)
            if tryno == RETRIES - 1:
                raise
            _rollback_read_only_session(session)
            time.sleep(QUERY_RETRY_WAIT)

    # Unreachable
    raise RuntimeError  # pragma: no cover


def get_engine_db_url(db_url: str) -> URL:
    """Return the SQLAlchemy URL to create a database engine for db_url.

    A PostgreSQL URL without a driver uses psycopg2, which Home Assistant
    installations ship, instead of SQLAlchemy's default driver, which is
    psycopg 3 from SQLAlchemy 2.1.
    """
    url = make_url(db_url)
    if url.drivername == "postgresql":
        url = url.set(drivername="postgresql+psycopg2")
    return url


def is_file_sqlite_url(url: URL) -> bool:
    """Return if the URL is for a SQLite database stored in a file."""
    if url.get_backend_name() != "sqlite" or not url.database:
        return False
    return ":memory:" not in url.database


def validate_or_move_away_sqlite_database(dburl: str) -> bool:
    """Ensure that the database is valid or move it away."""
    dbpath = dburl_to_path(dburl)

    if not os.path.isfile(dbpath):
        # Database does not exist yet, or the path is not a file, like a directory
        return True

    if not validate_sqlite_database(dbpath):
        move_away_broken_database(dbpath)
        return False

    return True


def dburl_to_path(dburl: str) -> str:
    """Convert the db url into a filesystem path."""
    return make_url(dburl).database or ""


def last_run_was_recently_clean(cursor: SQLiteCursor) -> bool:
    """Verify the last recorder run was recently clean."""

    cursor.execute("SELECT end FROM recorder_runs ORDER BY start DESC LIMIT 1;")
    end_time = cursor.fetchone()

    if not end_time or not end_time[0]:
        return False

    last_run_end_time = process_timestamp(dt_util.parse_datetime(end_time[0]))
    assert last_run_end_time is not None
    now = dt_util.utcnow()

    _LOGGER.debug("The last run ended at: %s (now: %s)", last_run_end_time, now)

    if last_run_end_time + MAX_RESTART_TIME < now:
        return False

    return True


def basic_sanity_check(cursor: SQLiteCursor) -> bool:
    """Check tables to make sure select does not fail."""

    for table in TABLES_TO_CHECK:
        if table in (TABLE_RECORDER_RUNS, TABLE_SCHEMA_CHANGES):
            cursor.execute(f"SELECT * FROM {table};")  # noqa: S608 # not injection
        else:
            cursor.execute(
                f"SELECT * FROM {table} LIMIT 1;"  # noqa: S608 # not injection
            )

    return True


def validate_sqlite_database(dbpath: str) -> bool:
    """Run a quick check on an sqlite database to see if it is corrupt."""
    import sqlite3  # noqa: PLC0415

    try:
        with contextlib.closing(sqlite3.connect(dbpath)) as conn:
            run_checks_on_open_db(dbpath, conn.cursor())
    except sqlite3.DatabaseError:
        _LOGGER.exception("The database at %s is corrupt or malformed", dbpath)
        return False

    return True


def run_checks_on_open_db(dbpath: str, cursor: SQLiteCursor) -> None:
    """Run checks that will generate a sqlite3 exception if there is corruption."""
    sanity_check_passed = basic_sanity_check(cursor)
    last_run_was_clean = last_run_was_recently_clean(cursor)

    if sanity_check_passed and last_run_was_clean:
        _LOGGER.debug(
            "The system was restarted cleanly and passed the basic sanity check"
        )
        return

    if not sanity_check_passed:
        _LOGGER.warning(
            "The database sanity check failed to validate the sqlite3 database at %s",
            dbpath,
        )

    if not last_run_was_clean:
        _LOGGER.warning(
            (
                "The system could not validate that the sqlite3 database at %s was"
                " shutdown cleanly"
            ),
            dbpath,
        )


def move_away_broken_database(dbfile: str) -> None:
    """Move away a broken sqlite3 database."""

    isotime = dt_util.utcnow().isoformat()
    corrupt_postfix = f".corrupt.{isotime}"

    _LOGGER.error(
        (
            "The system will rename the corrupt database file %s to %s in order to"
            " allow startup to proceed"
        ),
        dbfile,
        f"{dbfile}{corrupt_postfix}",
    )

    for postfix in SQLITE3_POSTFIXES:
        path = f"{dbfile}{postfix}"
        if not os.path.exists(path):
            continue
        os.rename(path, f"{path}{corrupt_postfix}")


def find_corrupt_database_files(dbfile: str) -> dict[Path, int]:
    """Return the files move_away_broken_database kept, with their size."""
    # The path from a sqlite://// URL starts with //, which resolve() normalizes.
    path = Path(dbfile).resolve()
    postfixes = "|".join(re.escape(postfix) for postfix in SQLITE3_POSTFIXES)
    corrupt_name = re.compile(
        rf"{re.escape(path.name)}(?:{postfixes})\.corrupt\.{CORRUPT_DATABASE_TIME.pattern}"
    )
    corrupt_files: dict[Path, int] = {}
    # Unlike glob, iterdir raises when the directory can't be listed.
    for corrupt_file in path.parent.iterdir():
        if not corrupt_name.fullmatch(corrupt_file.name):
            continue
        try:
            file_stat = corrupt_file.stat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(file_stat.st_mode):
            corrupt_files[corrupt_file] = file_stat.st_size
    return corrupt_files


def delete_corrupt_database_files(dbfile: str, names: Iterable[str]) -> None:
    """Delete the given corrupt database files next to the database."""
    directory = Path(dbfile).resolve().parent
    for name in names:
        (directory / name).unlink(missing_ok=True)


@callback
def async_update_corrupt_database_issue(
    hass: HomeAssistant, corrupt_files: dict[Path, int]
) -> None:
    """Create or delete the repair issue for kept corrupt database files."""
    issue_id: str | None = None
    if corrupt_files:
        # Joined with "/", which can't be in a file name.
        names = "/".join(sorted(file.name for file in corrupt_files))
        # Other files get a new issue, so ignoring an older one doesn't hide them.
        issue_id = f"{CORRUPT_DATABASE_ISSUE_PREFIX}_{hashlib.sha256(names.encode()).hexdigest()[:16]}"
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            learn_more_url="https://www.home-assistant.io/integrations/recorder/#handling-disk-corruption-and-hardware-failures",
            translation_key="corrupt_database_files",
            # The fix flow deletes only these files.
            data={"files": names},
            translation_placeholders={
                "date": dt_util.as_local(
                    max(
                        datetime.fromisoformat(file.name.rpartition(".corrupt.")[2])
                        for file in corrupt_files
                    )
                )
                .date()
                .isoformat(),
                "size": f"{sum(corrupt_files.values()) / 1_000_000:.1f}",
                "path": str(next(iter(corrupt_files)).parent),
            },
        )
    for domain, other_issue_id in list(ir.async_get(hass).issues):
        if (
            domain == DOMAIN
            and other_issue_id.startswith(CORRUPT_DATABASE_ISSUE_PREFIX)
            and other_issue_id != issue_id
        ):
            ir.async_delete_issue(hass, DOMAIN, other_issue_id)


def execute_on_connection(dbapi_connection: DBAPIConnection, statement: str) -> None:
    """Execute a single statement with a dbapi connection."""
    cursor = dbapi_connection.cursor()
    cursor.execute(statement)
    cursor.close()


def query_on_connection(dbapi_connection: DBAPIConnection, statement: str) -> Any:
    """Execute a single statement with a dbapi connection and return the result."""
    cursor = dbapi_connection.cursor()
    cursor.execute(statement)
    result = cursor.fetchall()
    cursor.close()
    return result


def _fail_unsupported_dialect(dialect_name: str) -> NoReturn:
    """Warn about unsupported database version."""
    _LOGGER.error(
        (
            "Database %s is not supported; Home Assistant supports %s. "
            "Starting with Home Assistant 2022.6 this prevents the recorder from "
            "starting. Please migrate your database to a supported software"
        ),
        dialect_name,
        "MariaDB ≥ 10.3, MySQL ≥ 8.0, PostgreSQL ≥ 12, SQLite ≥ 3.31.0",
    )
    raise UnsupportedDialect


def _raise_if_version_unsupported(
    server_version: str, dialect_name: str, minimum_version: str
) -> NoReturn:
    """Warn about unsupported database version."""
    _LOGGER.error(
        (
            "Version %s of %s is not supported; minimum supported version is %s. "
            "Starting with Home Assistant 2022.6 this prevents the recorder from "
            "starting. Please upgrade your database software"
        ),
        server_version,
        dialect_name,
        minimum_version,
    )
    raise UnsupportedDialect


@callback
def _async_delete_issue_deprecated_version(hass: HomeAssistant, issue_id: str) -> None:
    """Delete a deprecated database version repair issue."""
    ir.async_delete_issue(hass, DOMAIN, issue_id)


@callback
def _async_create_issue_deprecated_version(
    hass: HomeAssistant,
    server_version: AwesomeVersion,
    database_engine: str,
    min_version: AwesomeVersion,
    breaks_in_ha_version: str,
) -> None:
    """Warn about upcoming unsupported database version."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        "database_engine_too_old",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="database_engine_too_old",
        translation_placeholders={
            "database_engine": database_engine,
            "server_version": str(server_version),
            "min_version": str(min_version),
        },
        breaks_in_ha_version=breaks_in_ha_version,
    )


@callback
def _async_create_issue_not_supported_lts(
    hass: HomeAssistant,
    server_version: AwesomeVersion,
    database_engine: str,
    lts_versions: str,
    breaks_in_ha_version: str,
) -> None:
    """Warn about a database version that is not a supported LTS release."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        "database_engine_not_supported_lts",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="database_engine_not_supported_lts",
        translation_placeholders={
            "database_engine": database_engine,
            "server_version": str(server_version),
            "lts_versions": lts_versions,
        },
        breaks_in_ha_version=breaks_in_ha_version,
    )


def _check_deprecated_version(
    hass: HomeAssistant,
    server_version: AwesomeVersion,
    database_engine: str,
    upcoming_min_version: tuple[AwesomeVersion, str],
) -> None:
    """Create or remove the issue about an upcoming unsupported database version."""
    min_version, breaks_in_ha_version = upcoming_min_version
    if server_version < min_version:
        hass.add_job(
            _async_create_issue_deprecated_version,
            hass,
            server_version,
            database_engine,
            min_version,
            breaks_in_ha_version,
        )
    else:
        hass.add_job(
            _async_delete_issue_deprecated_version, hass, "database_engine_too_old"
        )


def _check_lts_version(
    hass: HomeAssistant,
    server_version: AwesomeVersion,
    database_engine: str,
    lts_support: _LTSVersionSupport,
) -> None:
    """Warn unless the version is on a supported LTS series or newer than we know.

    MariaDB and MySQL only support long-term support (LTS) releases for years;
    short-term releases and end-of-life LTS series are deprecated. Versions newer
    than the latest known non-LTS release are assumed supported to avoid warning
    about releases we don't know about yet.
    """
    series = (server_version.section(0), server_version.section(1))
    if (
        series in lts_support.supported_series
        or series > lts_support.latest_non_lts_series
    ):
        hass.add_job(
            _async_delete_issue_deprecated_version,
            hass,
            "database_engine_not_supported_lts",
        )
    else:
        lts_versions = ", ".join(
            f"{major}.{minor}" for major, minor in sorted(lts_support.supported_series)
        )
        hass.add_job(
            _async_create_issue_not_supported_lts,
            hass,
            server_version,
            database_engine,
            lts_versions,
            lts_support.breaks_in_ha_version,
        )


def _extract_version_from_server_response_or_raise(
    server_response: str,
) -> AwesomeVersion:
    """Extract version from server response."""
    return AwesomeVersion(
        server_response,
        ensure_strategy=AwesomeVersionStrategy.SIMPLEVER,
        find_first_match=True,
    )


def _extract_version_from_server_response(
    server_response: str,
) -> AwesomeVersion | None:
    """Attempt to extract version from server response."""
    try:
        return _extract_version_from_server_response_or_raise(server_response)
    except AwesomeVersionException:
        return None


def _datetime_or_none(value: str) -> datetime | None:
    """Fast version of mysqldb DateTime_or_None.

    https://github.com/PyMySQL/mysqlclient/blob/v2.1.0/MySQLdb/times.py#L66
    """
    try:
        return ciso8601.parse_datetime(value)
    except ValueError:
        return None


def build_mysqldb_conv() -> dict:
    """Build a MySQLDB conv dict that uses cisco8601 to parse datetimes."""
    # Late imports since we only call this if they are using mysqldb
    from MySQLdb.constants import FIELD_TYPE  # noqa: PLC0415
    from MySQLdb.converters import conversions  # noqa: PLC0415

    return {**conversions, FIELD_TYPE.DATETIME: _datetime_or_none}


@callback
def _async_create_mariadb_range_index_regression_issue(
    hass: HomeAssistant, version: AwesomeVersion
) -> None:
    """Create an issue for the index range regression in older MariaDB.

    The range scan issue was fixed in MariaDB 10.5.17, 10.6.9, 10.7.5, 10.8.4 and later.
    """
    if version >= MARIA_DB_108:
        min_version = RECOMMENDED_MIN_VERSION_MARIA_DB_108
    elif version >= MARIA_DB_107:
        min_version = RECOMMENDED_MIN_VERSION_MARIA_DB_107
    elif version >= MARIA_DB_106:
        min_version = RECOMMENDED_MIN_VERSION_MARIA_DB_106
    else:
        min_version = RECOMMENDED_MIN_VERSION_MARIA_DB
    ir.async_create_issue(
        hass,
        DOMAIN,
        "maria_db_range_index_regression",
        is_fixable=False,
        severity=ir.IssueSeverity.CRITICAL,
        learn_more_url="https://jira.mariadb.org/browse/MDEV-25020",
        translation_key="maria_db_range_index_regression",
        translation_placeholders={"min_version": str(min_version)},
    )


@callback
def async_create_backup_failure_issue(
    hass: HomeAssistant,
    local_start_time: datetime,
) -> None:
    """Create an issue when the backup fails because we run out of resources."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        "backup_failed_out_of_resources",
        is_fixable=False,
        severity=ir.IssueSeverity.CRITICAL,
        learn_more_url="https://www.home-assistant.io/integrations/recorder",
        translation_key="backup_failed_out_of_resources",
        translation_placeholders={"start_time": local_start_time.strftime("%H:%M:%S")},
    )


def _set_mysql_socket_options(sock: socket.SocketType) -> None:
    """Set the TCP keepalive options on a MySQL connection socket."""
    if sock.family not in (socket.AF_INET, socket.AF_INET6):
        return
    for level, option, value in MYSQL_TCP_SOCKET_OPTIONS:
        sock.setsockopt(level, option, value)


def _set_mysql_fd_socket_options(fd: int) -> None:
    """Set the TCP keepalive options on a MySQL connection file descriptor."""
    # Wrapping the descriptor makes it non-blocking if a default socket timeout
    # is set, which the driver does not expect
    blocking = os.get_blocking(fd)
    sock = socket.SocketType(fileno=fd)
    try:
        _set_mysql_socket_options(sock)
    finally:
        sock.detach()
        os.set_blocking(fd, blocking)


def _enable_mysql_tcp_keepalive(dbapi_connection: DBAPIConnection) -> None:
    """Make a MySQL connection fail when its peer is gone instead of hanging."""
    try:
        if isinstance(
            sock := getattr(dbapi_connection, "_sock", None), socket.SocketType
        ):
            # PyMySQL
            _set_mysql_socket_options(sock)
        elif callable(fileno := getattr(dbapi_connection, "fileno", None)) and (
            isinstance(fd := fileno(), int)
        ):
            # mysqlclient only exposes the file descriptor
            _set_mysql_fd_socket_options(fd)
    except OSError:
        _LOGGER.debug(
            "Could not enable TCP keepalive on the database connection", exc_info=True
        )


def setup_connection_for_dialect(
    instance: Recorder,
    dialect_name: str,
    dbapi_connection: DBAPIConnection,
    first_connection: bool,
) -> DatabaseEngine | None:
    """Execute statements needed for dialect connection."""
    version: AwesomeVersion | None = None
    slow_range_in_select = False
    slow_dependent_subquery = False
    if dialect_name == SupportedDialect.SQLITE:
        if first_connection:
            old_isolation = dbapi_connection.isolation_level
            dbapi_connection.isolation_level = None
            execute_on_connection(dbapi_connection, "PRAGMA journal_mode=WAL")
            dbapi_connection.isolation_level = old_isolation
            # WAL mode only needs to be setup once
            # instead of every time we open the sqlite connection
            # as its persistent and isn't free to call every time.
            result = query_on_connection(dbapi_connection, "SELECT sqlite_version()")
            version_string = result[0][0]
            version = _extract_version_from_server_response_or_raise(version_string)

            if version < MIN_VERSION_SQLITE:
                _raise_if_version_unsupported(
                    version or version_string, "SQLite", MIN_VERSION_SQLITE
                )

        # The upper bound on the cache size is approximately 16MiB of memory
        execute_on_connection(dbapi_connection, "PRAGMA cache_size = -16384")

        #
        # Enable FULL synchronous if they have a commit interval of 0
        # or NORMAL if they do not.
        #
        # https://sqlite.org/pragma.html#pragma_synchronous
        # The synchronous=NORMAL setting is a good choice for most applications
        # running in WAL mode.
        #
        synchronous = "NORMAL" if instance.commit_interval else "FULL"
        execute_on_connection(dbapi_connection, f"PRAGMA synchronous={synchronous}")

        # enable support for foreign keys
        execute_on_connection(dbapi_connection, "PRAGMA foreign_keys=ON")

    elif dialect_name == SupportedDialect.MYSQL:
        _enable_mysql_tcp_keepalive(dbapi_connection)
        execute_on_connection(dbapi_connection, "SET session wait_timeout=28800")
        if first_connection:
            result = query_on_connection(dbapi_connection, "SELECT VERSION()")
            version_string = result[0][0]
            version = _extract_version_from_server_response(version_string)

            if "mariadb" in version_string.lower():
                if not version or version < MIN_VERSION_MARIA_DB:
                    _raise_if_version_unsupported(
                        version or version_string, "MariaDB", MIN_VERSION_MARIA_DB
                    )
                # No elif here since _raise_if_version_unsupported raises
                _check_lts_version(
                    instance.hass, version, "MariaDB", SUPPORTED_MARIA_DB_LTS
                )
                if version and (
                    (version < RECOMMENDED_MIN_VERSION_MARIA_DB)
                    or (MARIA_DB_106 <= version < RECOMMENDED_MIN_VERSION_MARIA_DB_106)
                    or (MARIA_DB_107 <= version < RECOMMENDED_MIN_VERSION_MARIA_DB_107)
                    or (MARIA_DB_108 <= version < RECOMMENDED_MIN_VERSION_MARIA_DB_108)
                ):
                    instance.hass.add_job(
                        _async_create_mariadb_range_index_regression_issue,
                        instance.hass,
                        version,
                    )
                slow_range_in_select = bool(
                    not version
                    or version < MARIADB_WITH_FIXED_IN_QUERIES_105
                    or MARIA_DB_106 <= version < MARIADB_WITH_FIXED_IN_QUERIES_106
                    or MARIA_DB_107 <= version < MARIADB_WITH_FIXED_IN_QUERIES_107
                    or MARIA_DB_108 <= version < MARIADB_WITH_FIXED_IN_QUERIES_108
                )
            elif not version or version < MIN_VERSION_MYSQL:
                _raise_if_version_unsupported(
                    version or version_string, "MySQL", MIN_VERSION_MYSQL
                )
            else:
                # MySQL
                # https://github.com/home-assistant/core/issues/137178
                slow_dependent_subquery = True
                _check_lts_version(instance.hass, version, "MySQL", SUPPORTED_MYSQL_LTS)

        # Ensure all times are using UTC to avoid issues with daylight savings
        execute_on_connection(dbapi_connection, "SET time_zone = '+00:00'")
    elif dialect_name == SupportedDialect.POSTGRESQL:
        # PostgreSQL does not support a skip/loose index scan so its
        # also slow for large distinct queries:
        # https://wiki.postgresql.org/wiki/Loose_indexscan
        # https://github.com/home-assistant/core/issues/126084
        # so we set slow_range_in_select to True
        slow_range_in_select = True
        if first_connection:
            # server_version_num was added in 2006
            result = query_on_connection(dbapi_connection, "SHOW server_version")
            version_string = result[0][0]
            version = _extract_version_from_server_response(version_string)
            if version is None:
                # PostgreSQL prereleases such as 19beta3 are not SimpleVer.
                result = query_on_connection(
                    dbapi_connection, "SHOW server_version_num"
                )
                version_num = int(result[0][0])
                # PostgreSQL < 12 is rejected regardless of the minor version.
                version = _simple_version(
                    f"{version_num // 10000}.{version_num % 10000}"
                )
            if not version or version < MIN_VERSION_PGSQL:
                _raise_if_version_unsupported(
                    version or version_string, "PostgreSQL", MIN_VERSION_PGSQL
                )
            # No elif here since _raise_if_version_unsupported raises
            _check_deprecated_version(
                instance.hass, version, "PostgreSQL", UPCOMING_MIN_VERSION_PGSQL
            )

    else:
        _fail_unsupported_dialect(dialect_name)

    if not first_connection:
        return None

    return DatabaseEngine(
        dialect=SupportedDialect(dialect_name),
        version=version,
        optimizer=DatabaseOptimizer(
            slow_range_in_select=slow_range_in_select,
            slow_dependent_subquery=slow_dependent_subquery,
        ),
        max_bind_vars=DEFAULT_MAX_BIND_VARS,
    )


def end_incomplete_runs(session: Session, start_time: datetime) -> None:
    """End any incomplete recorder runs."""
    for run in session.query(RecorderRuns).filter_by(end=None):
        run.closed_incorrect = True
        run.end = start_time
        _LOGGER.warning(
            "Ended unfinished session (id=%s from %s)", run.run_id, run.start
        )
        session.add(run)


def _is_retryable_error(instance: Recorder, err: OperationalError) -> bool:
    """Return True if the error is retryable."""
    assert instance.engine is not None
    return bool(
        instance.engine.dialect.name == SupportedDialect.MYSQL
        and isinstance(err.orig, BaseException)
        and err.orig.args
        and err.orig.args[0] in RETRYABLE_MYSQL_ERRORS
    )


type _FuncType[**P, R] = Callable[Concatenate[Recorder, P], R]
type _MethType[Self, **P, R] = Callable[Concatenate[Self, Recorder, P], R]
type _FuncOrMethType[**_P, _R] = Callable[_P, _R]


def retryable_database_job[**_P](
    description: str,
) -> Callable[[_FuncType[_P, bool]], _FuncType[_P, bool]]:
    """Execute a database job repeatedly until it succeeds.

    The job should return True if it finished, and False if it needs to be rescheduled.
    """

    def decorator(job: _FuncType[_P, bool]) -> _FuncType[_P, bool]:
        return _wrap_retryable_database_job_func_or_meth(job, description, False)

    return decorator


def retryable_database_job_method[_Self, **_P](
    description: str,
) -> Callable[[_MethType[_Self, _P, bool]], _MethType[_Self, _P, bool]]:
    """Execute a database job repeatedly until it succeeds.

    The job should return True if it finished, and False if it needs to be rescheduled.
    """

    def decorator(job: _MethType[_Self, _P, bool]) -> _MethType[_Self, _P, bool]:
        return _wrap_retryable_database_job_func_or_meth(job, description, True)

    return decorator


def _wrap_retryable_database_job_func_or_meth[**_P](
    job: _FuncOrMethType[_P, bool], description: str, method: bool
) -> _FuncOrMethType[_P, bool]:
    recorder_pos = 1 if method else 0

    @functools.wraps(job)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> bool:
        instance: Recorder = args[recorder_pos]  # type: ignore[assignment]
        try:
            return job(*args, **kwargs)
        except OperationalError as err:
            if _is_retryable_error(instance, err):
                assert isinstance(err.orig, BaseException)  # noqa: PT017
                _LOGGER.info(
                    "%s; %s not completed, retrying", err.orig.args[1], description
                )
                time.sleep(instance.db_retry_wait)
                # Failed with retryable error
                return False

            _LOGGER.error("Error executing %s: %s", description, err)

        # Failed with permanent error
        return True

    return wrapper


def database_job_retry_wrapper[**_P, _R](
    description: str, attempts: int
) -> Callable[[_FuncType[_P, _R]], _FuncType[_P, _R]]:
    """Execute a database job repeatedly until it succeeds, at most attempts times.

    This wrapper handles InnoDB deadlocks and lock timeouts.

    This is different from retryable_database_job in that it will retry the job
    attempts number of times instead of returning False if the job fails.
    """

    def decorator(
        job: _FuncType[_P, _R],
    ) -> _FuncType[_P, _R]:
        return _database_job_retry_wrapper_func_or_meth(
            job, description, attempts, False
        )

    return decorator


def database_job_retry_wrapper_method[_Self, **_P, _R](
    description: str, attempts: int
) -> Callable[[_MethType[_Self, _P, _R]], _MethType[_Self, _P, _R]]:
    """Execute a database job repeatedly until it succeeds, at most attempts times.

    This wrapper handles InnoDB deadlocks and lock timeouts.

    This is different from retryable_database_job in that it will retry the job
    attempts number of times instead of returning False if the job fails.
    """

    def decorator(
        job: _MethType[_Self, _P, _R],
    ) -> _MethType[_Self, _P, _R]:
        return _database_job_retry_wrapper_func_or_meth(
            job, description, attempts, True
        )

    return decorator


def _database_job_retry_wrapper_func_or_meth[**_P, _R](
    job: _FuncOrMethType[_P, _R],
    description: str,
    attempts: int,
    method: bool,
) -> _FuncOrMethType[_P, _R]:
    recorder_pos = 1 if method else 0

    @functools.wraps(job)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        instance: Recorder = args[recorder_pos]  # type: ignore[assignment]
        for attempt in range(attempts):
            try:
                return job(*args, **kwargs)
            except OperationalError as err:
                # Failed with retryable error
                if attempt == attempts - 1 or not _is_retryable_error(instance, err):
                    raise
                assert isinstance(err.orig, BaseException)  # noqa: PT017
                _LOGGER.info("%s; %s failed, retrying", err.orig.args[1], description)
                time.sleep(instance.db_retry_wait)

        raise ValueError("attempts must be a positive integer")

    return wrapper


def periodic_db_cleanups(instance: Recorder) -> None:
    """Run any database cleanups that need to happen periodically.

    These cleanups will happen nightly or after any purge.
    """
    assert instance.engine is not None
    if instance.engine.dialect.name == SupportedDialect.SQLITE:
        # Execute sqlite to create a wal checkpoint and free up disk space
        _LOGGER.debug("WAL checkpoint")
        with instance.engine.connect() as connection:
            connection.execute(text("PRAGMA wal_checkpoint(TRUNCATE);"))
            connection.execute(text("PRAGMA OPTIMIZE;"))


@contextmanager
def write_lock_db_sqlite(instance: Recorder) -> Generator[None]:
    """Lock database for writes."""
    assert instance.engine is not None
    with instance.engine.connect() as connection:
        # Execute sqlite to create a wal checkpoint
        # This is optional but makes sure the backup is going to be minimal
        connection.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
        # Create write lock
        _LOGGER.debug("Lock database")
        connection.execute(text("BEGIN IMMEDIATE;"))
        try:
            yield
        finally:
            _LOGGER.debug("Unlock database")
            connection.execute(text("END;"))


def async_migration_in_progress(hass: HomeAssistant) -> bool:
    """Determine if a migration is in progress.

    This is a thin wrapper that allows us to change
    out the implementation later.
    """
    if DATA_INSTANCE not in hass.data:
        return False
    return hass.data[DATA_INSTANCE].migration_in_progress


def async_migration_is_live(hass: HomeAssistant) -> bool:
    """Determine if a migration is live.

    This is a thin wrapper that allows us to change
    out the implementation later.
    """
    if DATA_INSTANCE not in hass.data:
        return False
    return hass.data[DATA_INSTANCE].migration_is_live


def second_sunday(year: int, month: int) -> date:
    """Return the datetime.date for the second sunday of a month."""
    second = date(year, month, FIRST_POSSIBLE_SUNDAY)
    day_of_week = second.weekday()
    if day_of_week == SUNDAY_WEEKDAY:
        return second
    return second.replace(
        day=(FIRST_POSSIBLE_SUNDAY + (SUNDAY_WEEKDAY - day_of_week) % DAYS_IN_WEEK)
    )


def is_second_sunday(date_time: datetime) -> bool:
    """Check if a time is the second sunday of the month."""
    return bool(second_sunday(date_time.year, date_time.month).day == date_time.day)


PERIOD_SCHEMA = probatio.Schema(
    {
        probatio.Exclusive("calendar", "period"): probatio.Schema(
            {
                probatio.Required("period"): probatio.Any(
                    "hour", "day", "week", "month", "year"
                ),
                probatio.Optional("offset"): int,
                probatio.Optional("first_weekday"): probatio.Any(*WEEKDAYS),
            }
        ),
        probatio.Exclusive("fixed_period", "period"): probatio.Schema(
            {
                probatio.Optional("start_time"): probatio.All(
                    cv.datetime, dt_util.as_utc
                ),
                probatio.Optional("end_time"): probatio.All(
                    cv.datetime, dt_util.as_utc
                ),
            }
        ),
        probatio.Exclusive("rolling_window", "period"): probatio.Schema(
            {
                probatio.Required("duration"): cv.time_period_dict,
                probatio.Optional("offset"): cv.time_period_dict,
            }
        ),
    }
)


_HOUR = timedelta(hours=1)
_OFFSET_CHANGE_SCAN_STEP = timedelta(days=1)


def _utc_offset_change(low: datetime, high: datetime) -> datetime:
    """Return when the local UTC offset changes between two UTC times.

    Assumes a single change, after low and no later than high.
    """
    offset = dt_util.as_local(high).utcoffset()
    while high - low > timedelta(seconds=1):
        middle = low + (high - low) / 2
        if dt_util.as_local(middle).utcoffset() == offset:
            high = middle
        else:
            low = middle
    # Offset changes happen on whole seconds
    return high.replace(microsecond=0)


def _start_of_local_hour(utc_time: datetime) -> datetime:
    """Return the start of the local calendar hour containing a UTC time.

    A calendar hour starts at the top of a local hour or at a UTC offset change,
    so DST changes of half an hour give half-hour calendar hours.
    """
    local_time = dt_util.as_local(utc_time)
    start = utc_time - timedelta(
        minutes=local_time.minute,
        seconds=local_time.second,
        microseconds=local_time.microsecond,
    )
    if dt_util.as_local(start).utcoffset() != local_time.utcoffset():
        return _utc_offset_change(start, utc_time)
    return start


def _local_hours_later(start: datetime, hours: int) -> datetime:
    """Return the start of the local calendar hour a number of hours later.

    Jumps whole hours in UTC while the UTC offset is unchanged and only searches
    for offset changes, which are assumed to be more than a day apart.
    """
    while True:
        local_start = dt_util.as_local(start)
        offset = local_start.utcoffset()
        next_top = (
            start
            - timedelta(
                minutes=local_start.minute,
                seconds=local_start.second,
                microseconds=local_start.microsecond,
            )
            + _HOUR
        )
        target = next_top + (hours - 1) * _HOUR
        low = start
        while low < target:
            high = min(low + _OFFSET_CHANGE_SCAN_STEP, target)
            if dt_util.as_local(high).utcoffset() != offset:
                break
            low = high
        else:
            return target
        start = _utc_offset_change(low, high)
        # Skip the hours that started before the offset change, and the change
        hours -= max(0, -((next_top - start) // _HOUR)) + 1
        if not hours:
            return start


def _local_hours_earlier(start: datetime, hours: int) -> datetime:
    """Return the start of the local calendar hour a number of hours earlier.

    Jumps whole hours in UTC while the UTC offset is unchanged and only searches
    for offset changes, which are assumed to be more than a day apart.
    """
    while True:
        high = start - timedelta(microseconds=1)
        local_high = dt_util.as_local(high)
        offset = local_high.utcoffset()
        last_top = high - timedelta(
            minutes=local_high.minute,
            seconds=local_high.second,
            microseconds=local_high.microsecond,
        )
        target = last_top - (hours - 1) * _HOUR
        while high > target:
            low = max(high - _OFFSET_CHANGE_SCAN_STEP, target)
            if dt_util.as_local(low).utcoffset() != offset:
                break
            high = low
        else:
            return target
        start = _utc_offset_change(low, high)
        # Skip the hours that started after the offset change, and the change
        hours -= max(0, -((start - last_top) // _HOUR)) + 1
        if not hours:
            return start


def resolve_period(
    period_def: StatisticPeriod,
) -> tuple[datetime | None, datetime | None]:
    """Return start and end datetimes for a statistic period definition."""
    start_time = None
    end_time = None

    if "calendar" in period_def:
        calendar_period = period_def["calendar"]["period"]
        start_of_day = dt_util.start_of_local_day()
        cal_offset = period_def["calendar"].get("offset", 0)
        if calendar_period == "hour":
            start_time = _start_of_local_hour(dt_util.utcnow())
            if cal_offset > 0:
                start_time = _local_hours_later(start_time, cal_offset)
            elif cal_offset < 0:
                start_time = _local_hours_earlier(start_time, -cal_offset)
            end_time = _local_hours_later(start_time, 1)
        elif calendar_period == "day":
            start_time = start_of_day
            start_time += timedelta(days=cal_offset)
            end_time = start_time + timedelta(days=1)
        elif calendar_period == "week":
            first_weekday = WEEKDAYS.index(
                period_def["calendar"].get("first_weekday", WEEKDAYS[0])
            )
            start_time = start_of_day - timedelta(
                days=(start_of_day.weekday() - first_weekday) % 7
            )
            start_time += timedelta(days=cal_offset * 7)
            end_time = start_time + timedelta(weeks=1)
        elif calendar_period == "month":
            month_now = start_of_day.month
            new_month = (month_now - 1 + cal_offset) % 12 + 1
            new_year = start_of_day.year + (month_now - 1 + cal_offset) // 12
            start_time = start_of_day.replace(year=new_year, month=new_month, day=1)
            end_time = (start_time + timedelta(days=31)).replace(day=1)
        else:  # calendar_period = "year"
            start_time = start_of_day.replace(
                year=start_of_day.year + cal_offset, month=1, day=1
            )
            end_time = (start_time + timedelta(days=366)).replace(day=1)

        start_time = dt_util.as_utc(start_time)
        end_time = dt_util.as_utc(end_time)

    elif "fixed_period" in period_def:
        start_time = period_def["fixed_period"].get("start_time")
        end_time = period_def["fixed_period"].get("end_time")

    elif "rolling_window" in period_def:
        duration = period_def["rolling_window"]["duration"]
        now = dt_util.utcnow()
        start_time = now - duration
        end_time = start_time + duration

        if offset := period_def["rolling_window"].get("offset"):
            start_time += offset
            end_time += offset

    return (start_time, end_time)


def get_index_by_name(session: Session, table_name: str, index_name: str) -> str | None:
    """Get an index by name."""
    connection = session.connection()
    inspector = inspect(connection)
    indexes = inspector.get_indexes(table_name)
    return next(
        (
            possible_index["name"]
            for possible_index in indexes
            if possible_index["name"]
            and (
                possible_index["name"] == index_name
                or possible_index["name"].endswith(f"_{index_name}")
            )
        ),
        None,
    )


def filter_unique_constraint_integrity_error(
    instance: Recorder, row_type: str
) -> Callable[[Exception], bool]:
    """Create a filter for unique constraint integrity errors."""

    def _filter_unique_constraint_integrity_error(err: Exception) -> bool:
        """Handle unique constraint integrity errors."""
        if not isinstance(err, StatementError):
            return False

        assert instance.engine is not None
        dialect_name = instance.engine.dialect.name

        ignore = False
        if (
            dialect_name == SupportedDialect.SQLITE
            and "UNIQUE constraint failed" in str(err)
        ):
            ignore = True
        if (
            dialect_name == SupportedDialect.POSTGRESQL
            and err.orig
            and hasattr(err.orig, "pgcode")
            and err.orig.pgcode == "23505"
        ):
            ignore = True
        if (
            dialect_name == SupportedDialect.MYSQL
            and err.orig
            and hasattr(err.orig, "args")
        ):
            with contextlib.suppress(TypeError):
                if err.orig.args[0] == 1062:
                    ignore = True

        if ignore:
            _LOGGER.warning(
                "Blocked attempt to insert duplicated %s rows, please report at %s",
                row_type,
                "https://github.com/home-assistant/core/issues?q=is%3Aopen+is%3Aissue+label%3A%22integration%3A+recorder%22",
                exc_info=err,
            )

        return ignore

    return _filter_unique_constraint_integrity_error
