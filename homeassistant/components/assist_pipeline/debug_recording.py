"""Switchable debug recording of pipeline audio."""

from datetime import datetime, timedelta

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import CONF_DEBUG_RECORDING_DIR, DATA_CONFIG

DEFAULT_RECORDING_DIR = "assist_pipeline_debug"
DEFAULT_RECORDING_MINUTES = 30

KEY_DEBUG_RECORDING: HassKey[DebugRecording] = HassKey(
    "assist_pipeline.debug_recording"
)


class DebugRecording:
    """Decide where the audio of pipeline runs is recorded for debugging.

    A `debug_recording_dir` in the YAML configuration records every run of every
    pipeline. Without it, recording is switched on per pipeline for a limited
    time and is off after a restart.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize."""
        self._hass = hass
        self._cancel_timers: dict[str, CALLBACK_TYPE] = {}
        self._expires_at: dict[str, datetime] = {}

    @property
    def yaml_directory(self) -> str | None:
        """Return the recording directory set in the YAML configuration."""
        return self._hass.data[DATA_CONFIG].get(CONF_DEBUG_RECORDING_DIR) or None

    @property
    def directory(self) -> str:
        """Return the directory that recordings are written to."""
        return self.yaml_directory or self._hass.config.path(DEFAULT_RECORDING_DIR)

    @property
    def expires_at(self) -> dict[str, datetime]:
        """Return when the recording of each switched on pipeline stops."""
        return self._expires_at

    def directory_for_run(self, pipeline_id: str) -> str | None:
        """Return the directory a new run of the pipeline records to, if any."""
        if self.yaml_directory or pipeline_id in self._expires_at:
            return self.directory
        return None

    @callback
    def enable(self, pipeline_id: str, duration: timedelta) -> None:
        """Record new runs of the pipeline for the given time."""
        self.disable(pipeline_id)
        self._expires_at[pipeline_id] = dt_util.utcnow() + duration

        @callback
        def _async_expired(_now: datetime) -> None:
            self._cancel_timers.pop(pipeline_id)
            del self._expires_at[pipeline_id]

        self._cancel_timers[pipeline_id] = async_call_later(
            self._hass, duration, _async_expired
        )

    @callback
    def disable(self, pipeline_id: str) -> None:
        """Stop recording new runs of the pipeline."""
        if cancel := self._cancel_timers.pop(pipeline_id, None):
            cancel()
        self._expires_at.pop(pipeline_id, None)
