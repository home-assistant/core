"""Switchable debug recording of pipeline audio."""

from datetime import datetime, timedelta
import logging
from pathlib import Path
import shutil
from stat import S_ISREG
import tempfile
from typing import Any

from homeassistant.const import CONF_ENABLED
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import (
    CONF_DEBUG_RECORDING,
    CONF_DIR,
    CONF_MAX_AGE,
    CONF_MAX_SIZE_MB,
    DATA_CONFIG,
    DOMAIN,
)

DEFAULT_RECORDING_DIR = "assist_pipeline_debug"
ISSUE_DIRECTORY = "debug_recording_directory"
RECENT_RECORDING = timedelta(minutes=1)
DEFAULT_RECORDING_MINUTES = 30
DEFAULT_MAX_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_AGE = timedelta(days=1)

_LOGGER = logging.getLogger(__name__)

KEY_DEBUG_RECORDING: HassKey[DebugRecording] = HassKey(f"{DOMAIN}.debug_recording")


def prepare_default_directory(directory: Path) -> bool:
    """Create an empty recording directory, or empty the existing one.

    Return False when something else is in the way, such as a link or a file, or
    when the directory can't be emptied or created.
    """
    try:
        if directory.exists() or directory.is_symlink():
            shutil.rmtree(directory)
        directory.mkdir(mode=0o700)
    except OSError:
        return False
    return True


def reset_default_directory(directory: Path) -> None:
    """Delete whatever is at the recording directory and create it again."""
    if directory.is_symlink() or not directory.is_dir():
        directory.unlink(missing_ok=True)
    else:
        shutil.rmtree(directory)
    directory.mkdir(mode=0o700)


def prune_recordings(
    directory: Path,
    max_bytes: int | None,
    max_age: timedelta | None,
    active_runs: frozenset[Path] = frozenset(),
) -> None:
    """Delete runs older than max_age, then the oldest runs until max_bytes fit.

    Only the WAV files of runs are deleted. Runs that are still being recorded,
    or were modified in the last minute, are never deleted.
    """
    runs: dict[Path, tuple[float, int, list[Path]]] = {}
    for path in directory.rglob("*.wav"):
        # A recording is <pipeline>/<run>/<name>.wav below the directory
        if len(path.relative_to(directory).parts) < 3 or path.is_symlink():
            continue
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        if not S_ISREG(stat.st_mode):
            continue
        newest, size, files = runs.get(path.parent, (0.0, 0, []))
        files.append(path)
        runs[path.parent] = (max(newest, stat.st_mtime), size + stat.st_size, files)

    oldest_first = sorted(runs.items(), key=lambda run: run[1][0])
    total = sum(size for _, size, _ in runs.values())
    now = dt_util.utcnow().timestamp()
    cutoff = None if max_age is None else now - max_age.total_seconds()
    recent = now - RECENT_RECORDING.total_seconds()
    for run_dir, (newest, size, files) in oldest_first:
        if run_dir in active_runs or newest > recent:
            continue
        too_old = cutoff is not None and newest < cutoff
        too_big = max_bytes is not None and total > max_bytes
        if not too_old and not too_big:
            break
        for file in files:
            file.unlink(missing_ok=True)
        total -= size
        for empty in (run_dir, *run_dir.parents):
            if empty == directory:
                break
            try:
                empty.rmdir()
            except OSError:
                break


class DebugRecording:
    """Decide where the audio of pipeline runs is recorded for debugging.

    With `debug_recording: enabled: true` in the YAML configuration, every run of
    every pipeline is recorded. Otherwise recording is switched on per pipeline
    for a limited time and is off after a restart. Recordings go to the `dir` of
    the YAML configuration, or else to the temporary directory, which is emptied
    on startup.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize."""
        self._hass = hass
        self._default_directory = Path(tempfile.gettempdir()) / DEFAULT_RECORDING_DIR
        self._default_directory_ready = False
        self._cancel_timers: dict[str, CALLBACK_TYPE] = {}
        self._expires_at: dict[str, datetime] = {}
        self._sessions: dict[str, object] = {}
        self._yaml_session = object()
        self._active_runs: set[Path] = set()

    @property
    def _options(self) -> dict[str, Any]:
        """Return the debug_recording options of the YAML configuration."""
        options: dict[str, Any] = self._hass.data[DATA_CONFIG].get(
            CONF_DEBUG_RECORDING, {}
        )
        return options

    async def async_prepare_default_directory(self) -> None:
        """Empty the temporary directory, or raise an issue if it can't be used.

        Nothing is done when the YAML configuration sets a `dir`.
        """
        if self._options.get(CONF_DIR):
            return
        self._default_directory_ready = await self._hass.async_add_executor_job(
            prepare_default_directory, self._default_directory
        )
        if not self._default_directory_ready:
            ir.async_create_issue(
                self._hass,
                DOMAIN,
                ISSUE_DIRECTORY,
                is_fixable=True,
                severity=ir.IssueSeverity.ERROR,
                translation_key=ISSUE_DIRECTORY,
                translation_placeholders={"directory": str(self._default_directory)},
            )

    async def async_reset_default_directory(self) -> None:
        """Delete whatever is in the way of the temporary directory."""
        await self._hass.async_add_executor_job(
            reset_default_directory, self._default_directory
        )
        self._default_directory_ready = True

    @property
    def always_on(self) -> bool:
        """Return if the YAML configuration records every run."""
        always_on: bool = self._options.get(CONF_ENABLED, False)
        return always_on

    @property
    def directory(self) -> str:
        """Return the directory that recordings are written to."""
        return self._options.get(CONF_DIR) or str(self._default_directory)

    @property
    def expires_at(self) -> dict[str, datetime]:
        """Return when the recording of each switched on pipeline stops."""
        self._prune_expired()
        return self._expires_at

    def session(self, pipeline_id: str) -> object | None:
        """Return the recording session of the pipeline, or None when not recording.

        A run keeps recording only while the pipeline stays in the session the
        run started in. Switching recording off and on starts a new session,
        and extending the time of a running one keeps it.
        """
        self._prune_expired()
        if not (self._options.get(CONF_DIR) or self._default_directory_ready):
            return None
        if self.always_on:
            return self._yaml_session
        return self._sessions.get(pipeline_id)

    @callback
    def async_run_started(self, run_dir: Path) -> None:
        """Keep the recordings of the run from being pruned."""
        self._active_runs.add(run_dir)

    @callback
    def async_run_finished(self, run_dir: Path) -> None:
        """Allow the recordings of the run to be pruned."""
        self._active_runs.discard(run_dir)

    async def async_prune(self, _now: datetime | None = None) -> None:
        """Delete the recordings that are too old or no longer fit.

        The temporary directory is always limited. A `dir` set in the YAML
        configuration is only limited by the options set there.
        """
        options = self._options
        max_size = options.get(CONF_MAX_SIZE_MB)
        max_bytes = None if max_size is None else max_size * 1024 * 1024
        max_age = options.get(CONF_MAX_AGE)
        if directory := options.get(CONF_DIR):
            if max_bytes is None and max_age is None:
                return
        elif self._default_directory_ready:
            directory = self._default_directory
            max_bytes = DEFAULT_MAX_BYTES if max_bytes is None else max_bytes
            max_age = DEFAULT_MAX_AGE if max_age is None else max_age
        else:
            return
        try:
            await self._hass.async_add_executor_job(
                prune_recordings,
                Path(directory),
                max_bytes,
                max_age,
                frozenset(self._active_runs),
            )
        except OSError:
            _LOGGER.warning("Could not delete old debug recordings", exc_info=True)

    @callback
    def enable(self, pipeline_id: str, duration: timedelta) -> None:
        """Record the pipeline for the given time."""
        if cancel := self._cancel_timers.pop(pipeline_id, None):
            cancel()
        self._sessions.setdefault(pipeline_id, object())
        self._expires_at[pipeline_id] = dt_util.utcnow() + duration

        @callback
        def _async_expired(_now: datetime) -> None:
            self.disable(pipeline_id)

        self._cancel_timers[pipeline_id] = async_call_later(
            self._hass, duration, _async_expired
        )

    @callback
    def disable(self, pipeline_id: str) -> None:
        """Stop recording the pipeline."""
        if cancel := self._cancel_timers.pop(pipeline_id, None):
            cancel()
        self._expires_at.pop(pipeline_id, None)
        self._sessions.pop(pipeline_id, None)

    @callback
    def disable_all(self) -> None:
        """Stop recording all pipelines."""
        for pipeline_id in list(self._expires_at):
            self.disable(pipeline_id)

    def _prune_expired(self) -> None:
        """Stop recording pipelines whose deadline has passed.

        The timers do not run while the host is suspended or after the clock
        jumps forward.
        """
        now = dt_util.utcnow()
        for pipeline_id, expires_at in list(self._expires_at.items()):
            if expires_at <= now:
                self.disable(pipeline_id)
