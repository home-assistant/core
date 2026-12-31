"""Support for LG ThinQ Connect API."""

import asyncio
from datetime import datetime
import json
import logging
from typing import Any

from aiohttp import ClientError
from thinqconnect import (
    DeviceDeletedError,
    DeviceType,
    ThinQApi,
    ThinQAPIErrorCodes,
    ThinQAPIException,
    ThinQMQTTClient,
)

from homeassistant.core import Event, HomeAssistant

from .const import DEVICE_PUSH_MESSAGE, DEVICE_STATUS_MESSAGE
from .coordinator import DeviceDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)


class ThinQMQTT:
    """A class that implements MQTT connection."""

    def __init__(
        self,
        hass: HomeAssistant,
        thinq_api: ThinQApi,
        client_id: str,
        coordinators: dict[str, DeviceDataUpdateCoordinator],
    ) -> None:
        """Initialize a mqtt."""
        self.hass = hass
        self.thinq_api = thinq_api
        self.client_id = client_id
        self.coordinators = coordinators
        self.client: ThinQMQTTClient | None = None

    async def async_connect(self) -> bool:
        """Create a mqtt client and then try to connect."""

        self.client = await ThinQMQTTClient(
            self.thinq_api, self.client_id, self.on_message_received
        )
        if self.client is None:
            return False

        # Connect to server and create certificate.
        return await self.client.async_prepare_mqtt()

    async def async_disconnect(self, event: Event | None = None) -> None:
        """Unregister client and disconnects handlers."""
        await self.async_end_subscribes()

        if self.client is not None:
            try:
                await self.client.async_disconnect()
            except ThinQAPIException, TypeError, ValueError, ClientError, TimeoutError:
                # Saying goodbye is a courtesy, never a reason to fail the unload
                _LOGGER.exception("Failed to disconnect")

    def _process_subscribe_results(
        self,
        results: list[tuple[DeviceDataUpdateCoordinator, dict | BaseException | None]],
        *,
        handle_deleted: bool = True,
    ) -> int:
        """Handle deleted devices and return the number of failed subscriptions."""
        # Note that result code '1207' means 'Already subscribed push'
        # and is not actually fail.
        failed = 0
        handled_deleted: set[str] = set()
        for coordinator, result in results:
            if isinstance(result, DeviceDeletedError):
                # Push and event subscribes report the same deletion, and
                # WashTower siblings share a device_id: handle and count
                # it once per device.
                if coordinator.device_id not in handled_deleted:
                    handled_deleted.add(coordinator.device_id)
                    if handle_deleted:
                        coordinator.async_handle_device_deleted()
                    failed += 1
                continue
            if handle_deleted and (
                not isinstance(result, BaseException)
                or (
                    isinstance(result, ThinQAPIException)
                    and result.code == ThinQAPIErrorCodes.ALREADY_SUBSCRIBED_PUSH
                )
            ):
                # A successful subscription proves the device still exists.
                coordinator.async_clear_device_deleted()
            if isinstance(result, (TypeError, ValueError)) or (
                isinstance(result, ThinQAPIException)
                and result.code != ThinQAPIErrorCodes.ALREADY_SUBSCRIBED_PUSH
            ):
                failed += 1
        return failed

    async def async_refresh_subscribe(self, now: datetime | None = None) -> None:
        """Update event subscribes."""
        _LOGGER.debug("async_refresh_subscribe: now=%s", now)

        coordinators = list(self.coordinators.values())
        tasks = [
            self.hass.async_create_task(
                self.thinq_api.async_post_event_subscribe(coordinator.device_id)
            )
            for coordinator in coordinators
        ]
        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            paired = list(zip(coordinators, results, strict=True))
            if (count := self._process_subscribe_results(paired)) > 0:
                _LOGGER.error("Failed to refresh subscription on %s devices", count)

    async def async_start_subscribes(self) -> None:
        """Start push/event subscribes."""
        _LOGGER.debug("async_start_subscribes")

        if self.client is None:
            _LOGGER.error("Failed to start subscription: No client")
            return

        coordinators = list(self.coordinators.values())
        tasks = [
            self.hass.async_create_task(
                self.thinq_api.async_post_push_subscribe(coordinator.device_id)
            )
            for coordinator in coordinators
        ]
        tasks.extend(
            self.hass.async_create_task(
                self.thinq_api.async_post_event_subscribe(coordinator.device_id)
            )
            for coordinator in coordinators
        )
        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            paired = list(zip(coordinators * 2, results, strict=True))
            if (count := self._process_subscribe_results(paired)) > 0:
                _LOGGER.error("Failed to start subscription on %s devices", count)

        await self.client.async_connect_mqtt()

    async def async_end_subscribes(self) -> None:
        """Start push/event unsubscribes."""
        _LOGGER.debug("async_end_subscribes")

        coordinators = list(self.coordinators.values())
        tasks = [
            self.hass.async_create_task(
                self.thinq_api.async_delete_push_subscribe(coordinator.device_id)
            )
            for coordinator in coordinators
        ]
        tasks.extend(
            self.hass.async_create_task(
                self.thinq_api.async_delete_event_subscribe(coordinator.device_id)
            )
            for coordinator in coordinators
        )
        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            paired = list(zip(coordinators * 2, results, strict=True))
            # Unsubscribing happens while unloading, so a deleted device
            # needs no unavailable marking or reload from here.
            if (
                count := self._process_subscribe_results(paired, handle_deleted=False)
            ) > 0:
                _LOGGER.error("Failed to end subscription on %s devices", count)

    def on_message_received(
        self,
        topic: str,
        payload: bytes,
        dup: bool,
        qos: Any,
        retain: bool,
        **kwargs: dict,
    ) -> None:
        """Handle the received message that matching the topic."""
        decoded = payload.decode()
        try:
            message = json.loads(decoded)
        except ValueError:
            _LOGGER.error("Failed to parse message: payload=%s", decoded)
            return

        asyncio.run_coroutine_threadsafe(
            self.async_handle_device_event(message), self.hass.loop
        ).result()

    async def async_handle_device_event(self, message: dict) -> None:
        """Handle received mqtt message."""
        unique_id = (
            f"{message['deviceId']}_{list(message['report'].keys())[0]}"
            if message["deviceType"] == DeviceType.WASHTOWER
            else message["deviceId"]
        )
        coordinator = self.coordinators.get(unique_id)
        if coordinator is None:
            _LOGGER.error("Failed to handle device event: No device")
            return

        _LOGGER.debug(
            "async_handle_device_event: %s, model:%s, message=%s",
            coordinator.device_name,
            coordinator.api.device.model_name,
            message,
        )
        push_type = message.get("pushType")

        if push_type == DEVICE_STATUS_MESSAGE:
            coordinator.handle_update_status(message.get("report", {}))
        elif push_type == DEVICE_PUSH_MESSAGE:
            coordinator.handle_notification_message(message.get("pushCode"))
