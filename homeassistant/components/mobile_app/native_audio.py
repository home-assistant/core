"""Device-owned, expiring commands for an explicitly authorized native audio player."""

import asyncio
from datetime import timedelta
import math
from typing import Any
from uuid import uuid4

import probatio

from homeassistant.components.websocket_api import ActiveConnection, messages
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

COMMAND_TIMEOUT = 10
STATE_TIMEOUT = 30
COMMANDS = (
    "pause",
    "resume",
    "stop",
    "next",
    "previous",
    "select",
    "play_media",
    "seek",
    "volume",
    "queue/append",
    "queue/remove",
    "queue/reorder",
    "queue/resource",
)


def finite_number(value: Any) -> float:
    """Reject non-finite media positions and levels."""
    number = float(value)
    if not math.isfinite(number):
        raise probatio.Invalid("Expected a finite number")
    return number


STATE_SCHEMA = probatio.Schema(
    {
        probatio.Required("session_id"): probatio.Any(str, None),
        probatio.Required("sequence"): probatio.All(int, probatio.Range(min=0)),
        probatio.Required("queue_revision"): probatio.All(int, probatio.Range(min=0)),
        probatio.Required("queue_length"): probatio.All(int, probatio.Range(min=0)),
        probatio.Required("state"): probatio.In(
            (
                "idle",
                "buffering",
                "playing",
                "paused",
                "ended",
                "resource_required",
                "error",
            )
        ),
        probatio.Required("position"): probatio.All(
            finite_number, probatio.Range(min=0)
        ),
        probatio.Required("volume"): probatio.All(
            finite_number, probatio.Range(min=0, max=1)
        ),
        probatio.Required("can_next"): bool,
        probatio.Required("can_previous"): bool,
        probatio.Optional("duration"): probatio.All(
            finite_number, probatio.Range(min=0)
        ),
        probatio.Optional("current_item"): {
            probatio.Required("id"): str,
            probatio.Required("title"): str,
            probatio.Optional("artist"): str,
            probatio.Optional("album"): str,
        },
        probatio.Optional("error"): {
            probatio.Required("code"): str,
            probatio.Required("message"): str,
            probatio.Optional("item_id"): str,
        },
    }
)


class NativeAudioChannel:
    """One registration's native playback channel, independent of notifications."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize a disconnected channel."""
        self.hass = hass
        self.connection: ActiveConnection | None = None
        self.channel_id: str | None = None
        self.session_id: str | None = None
        self.supports_server_paths = False
        self.state: dict[str, Any] | None = None
        self.updated_at = dt_util.utcnow()
        self._subscription_id: int | None = None
        self._listeners: set[CALLBACK_TYPE] = set()
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._cancel_expiry: CALLBACK_TYPE | None = None
        self._sequence = -1
        self._session_ended = False

    @callback
    def listen(self, listener: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Listen for connection and playback changes."""
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    @callback
    def _notify(self) -> None:
        for listener in tuple(self._listeners):
            listener()

    @callback
    def connect(
        self,
        connection: ActiveConnection,
        subscription_id: int,
        session_id: str,
        *,
        supports_server_paths: bool = False,
    ) -> str:
        """Replace only this device's previous native audio channel."""
        self.disconnect()
        self.connection = connection
        self._subscription_id = subscription_id
        self.session_id = session_id
        self.supports_server_paths = supports_server_paths
        self.channel_id = uuid4().hex
        self._sequence = -1
        self._session_ended = False
        self._cancel_expiry = async_track_time_interval(
            self.hass, self._expire, timedelta(seconds=10)
        )
        self._notify()
        return self.channel_id

    @callback
    def disconnect(self, *, remove_subscription: bool = True) -> None:
        """Fail unacknowledged commands instead of treating delivery as execution."""
        if (
            remove_subscription
            and self.connection is not None
            and self._subscription_id is not None
        ):
            self.connection.subscriptions.pop(self._subscription_id, None)
        self.connection = None
        self.channel_id = None
        self.session_id = None
        self.supports_server_paths = False
        self._subscription_id = None
        self.state = None
        if self._cancel_expiry:
            self._cancel_expiry()
            self._cancel_expiry = None
        for future in self._pending.values():
            if not future.done():
                future.set_exception(
                    HomeAssistantError("Native audio device disconnected")
                )
        self._pending.clear()
        self._notify()

    @callback
    def _expire(self, _now: Any) -> None:
        if (
            self.state is not None
            and (dt_util.utcnow() - self.updated_at).total_seconds() > STATE_TIMEOUT
        ):
            self.state = None
            self._notify()

    @callback
    def owns(self, connection: ActiveConnection, channel_id: str) -> bool:
        """Bind state and acknowledgements to the subscribed authenticated socket."""
        return self.connection is connection and self.channel_id == channel_id

    @callback
    def update(self, state: dict[str, Any], *, acknowledgement: bool = False) -> None:
        """Accept metadata only for the authorized session."""
        if state["session_id"] not in (self.session_id, None):
            raise HomeAssistantError("Native audio session changed")
        if self._session_ended and state["session_id"] is not None:
            raise HomeAssistantError("Native audio authorization ended")
        if state["sequence"] < self._sequence:
            if acknowledgement:
                return
            raise HomeAssistantError("Stale native audio state")
        self._sequence = state["sequence"]
        if state["session_id"] is None:
            self._session_ended = True
        self.state = state
        self.updated_at = dt_util.utcnow()
        self._notify()

    @callback
    def complete(
        self, command_id: str, state: dict[str, Any], error: str | None
    ) -> bool:
        """Resolve an outstanding command only after the native player replies."""
        if (future := self._pending.get(command_id)) is None or future.done():
            return False
        self.update(state, acknowledgement=True)
        if error is not None:
            future.set_exception(
                HomeAssistantError(f"Native audio command failed: {error}")
            )
        else:
            future.set_result(state)
        return True

    async def command(
        self, command: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Send a bounded command; never queue work for an offline phone."""
        if (
            self.connection is None
            or self._subscription_id is None
            or self.state is None
            or self.state["session_id"] is None
            or (dt_util.utcnow() - self.updated_at).total_seconds() > STATE_TIMEOUT
        ):
            raise HomeAssistantError(
                "Native audio device is unavailable or not authorized"
            )
        if command not in COMMANDS:
            raise HomeAssistantError("Unsupported native audio command")
        if self._pending:
            raise HomeAssistantError("A native audio command is already pending")
        command_id = uuid4().hex
        future: asyncio.Future[dict[str, Any]] = self.hass.loop.create_future()
        self._pending[command_id] = future
        self.connection.send_message(
            messages.event_message(
                self._subscription_id,
                {
                    "type": command,
                    "command_id": command_id,
                    "channel_id": self.channel_id,
                    "session_id": self.session_id,
                    "expected_revision": self.state["queue_revision"],
                    "expires_at": dt_util.utcnow().timestamp() + COMMAND_TIMEOUT,
                    "payload": payload or {},
                },
            )
        )
        try:
            async with asyncio.timeout(COMMAND_TIMEOUT):
                return await future
        except TimeoutError as err:
            self.state = None
            self._notify()
            raise HomeAssistantError(
                "Native audio command timed out; execution unconfirmed"
            ) from err
        finally:
            self._pending.pop(command_id, None)
