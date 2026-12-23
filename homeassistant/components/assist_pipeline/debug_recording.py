"""Switchable debug recording of pipeline audio."""

from datetime import datetime, timedelta
from pathlib import Path
import shutil
import tempfile

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import CONF_DEBUG_RECORDING_DIR, DATA_CONFIG, DOMAIN

DEFAULT_RECORDING_DIR = "assist_pipeline_debug"
DEFAULT_RECORDING_MINUTES = 30
MAX_RECORDING_BYTES = 256 * 1024 * 1024

KEY_DEBUG_RECORDING: HassKey[DebugRecording] = HassKey(f"{DOMAIN}.debug_recording")


def prepare_default_directory() -> str:
    """Return the temporary recording directory, emptied of earlier recordings."""
    directory = Path(tempfile.gettempdir()) / DEFAULT_RECORDING_DIR
    shutil.rmtree(directory, ignore_errors=True)
    return str(directory)


def prune_recordings(directory: Path, max_bytes: int) -> None:
    """Delete the oldest runs until the recordings fit in max_bytes."""
    runs: dict[Path, tuple[float, int]] = {}
    for path in directory.rglob("*.wav"):
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        newest, size = runs.get(path.parent, (0.0, 0))
        runs[path.parent] = (max(newest, stat.st_mtime), size + stat.st_size)

    total = sum(size for _, size in runs.values())
    for run_dir, (_, size) in sorted(runs.items(), key=lambda run: run[1][0]):
        if total <= max_bytes:
            break
        shutil.rmtree(run_dir, ignore_errors=True)
        total -= size
        for parent in run_dir.parents:
            if parent == directory:
                break
            try:
                parent.rmdir()
            except OSError:
                break


class DebugRecording:
    """Decide where the audio of pipeline runs is recorded for debugging.

    A `debug_recording_dir` in the YAML configuration records every run of every
    pipeline. Without it, recording is switched on per pipeline for a limited
    time and is off after a restart. Those recordings are kept in the temporary
    directory, which is emptied on startup and limited in size.
    """

    def __init__(self, hass: HomeAssistant, default_directory: str) -> None:
        """Initialize."""
        self._hass = hass
        self._default_directory = default_directory
        self._cancel_timers: dict[str, CALLBACK_TYPE] = {}
        self._expires_at: dict[str, datetime] = {}
        self._sessions: dict[str, object] = {}
        self._yaml_session = object()

    @property
    def yaml_directory(self) -> str | None:
        """Return the recording directory set in the YAML configuration."""
        return self._hass.data[DATA_CONFIG].get(CONF_DEBUG_RECORDING_DIR) or None

    @property
    def directory(self) -> str:
        """Return the directory that recordings are written to."""
        return self.yaml_directory or self._default_directory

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
        if self.yaml_directory:
            return self._yaml_session
        return self._sessions.get(pipeline_id)

    async def async_prune(self) -> None:
        """Delete the oldest recordings of the temporary directory when it is full."""
        if self.yaml_directory:
            return
        await self._hass.async_add_executor_job(
            prune_recordings, Path(self._default_directory), MAX_RECORDING_BYTES
        )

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
