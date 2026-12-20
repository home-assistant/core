"""Test util for the homekit integration."""

import asyncio
import itertools
from typing import Any
from unittest.mock import Mock, patch

from freezegun.api import FrozenDateTimeFactory
import probatio
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_platform,
)
from pytest_homeassistant.typing import MockHAClientWebSocket
from syrupy.types import PropertyMatcher, PropertyPath, SerializableData

from homeassistant.components.device_automation import DEVICE_TRIGGER_BASE_SCHEMA
from homeassistant.components.homekit.accessories import HomeAccessory
from homeassistant.components.homekit.const import (
    CONF_ENTITY_CONFIG,
    CONF_EXCLUDE_ACCESSORY_MODE,
    CONF_FILTER,
    CONF_HOMEKIT_MODE,
    DOMAIN,
    HOMEKIT_MODE_BRIDGE,
    MANAGEMENT_AUTO,
)
from homeassistant.components.homekit.manager import NOTIFY_COOLDOWN
from homeassistant.components.homekit.rules import Rules
from homeassistant.components.homekit.store import STORAGE_KEY
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_DEVICES, CONF_NAME, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entityfilter import (
    CONF_EXCLUDE_DOMAINS,
    CONF_EXCLUDE_ENTITIES,
    CONF_INCLUDE_DOMAINS,
    CONF_INCLUDE_ENTITIES,
)
from homeassistant.setup import async_setup_component

PATH_HOMEKIT = "homeassistant.components.homekit"


async def async_init_integration(hass: HomeAssistant) -> MockConfigEntry:
    """Set up the homekit integration in Home Assistant."""

    with patch(f"{PATH_HOMEKIT}.HomeKit.async_start"):
        entry = MockConfigEntry(
            domain=DOMAIN, data={CONF_NAME: "mock_name", CONF_PORT: 12345}
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return entry


async def async_init_entry(hass: HomeAssistant, entry: MockConfigEntry):
    """Set up the homekit integration in Home Assistant."""

    with patch(f"{PATH_HOMEKIT}.HomeKit.async_start"):
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return entry


class AppleHomeClient:
    """A websocket connection that matches each response to its request.

    Subscription events can arrive between a request and its response, so
    messages for other ids are kept until they are asked for.
    """

    def __init__(self, hass: HomeAssistant, client: MockHAClientWebSocket) -> None:
        """Initialize the client."""
        self._hass = hass
        self._client = client
        self._ids = itertools.count(1)
        self._received: list[dict[str, Any]] = []

    async def _receive(self, msg_id: int) -> dict[str, Any]:
        for index, message in enumerate(self._received):
            if message["id"] == msg_id:
                return self._received.pop(index)
        async with asyncio.timeout(5):
            while (message := await self._client.receive_json())["id"] != msg_id:
                self._received.append(message)
        return message

    async def _send(self, msg: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        msg_id = next(self._ids)
        await self._client.send_json({**msg, "id": msg_id})
        return msg_id, await self._receive(msg_id)

    async def command(self, **msg: Any) -> Any:
        """Send a command that must succeed, and return its result."""
        _, response = await self._send(msg)
        assert response["success"], response
        await self._hass.async_block_till_done()
        return response["result"]

    async def error(self, **msg: Any) -> str:
        """Send a command that must fail, and return the error code."""
        return (await self.failure(**msg))["code"]

    async def failure(self, **msg: Any) -> dict[str, Any]:
        """Send a command that must fail, and return the error."""
        _, response = await self._send(msg)
        assert not response["success"], response
        error: dict[str, Any] = response["error"]
        return error

    async def subscribe(self) -> int:
        """Subscribe to the Apple Home updates, returning the subscription id."""
        msg_id, response = await self._send({"type": "homekit/subscribe"})
        assert response["success"], response
        return msg_id

    async def event(self, subscription: int) -> dict[str, Any]:
        """Return the next event of a subscription."""
        return (await self._receive(subscription))["event"]

    async def received_events(self, subscription: int) -> list[dict[str, Any]]:
        """Return the events of a subscription sent so far, without waiting for one.

        A command answered after them makes sure they arrived.
        """
        await self.command(type="homekit/trigger_devices")
        events = [m["event"] for m in self._received if m["id"] == subscription]
        self._received = [m for m in self._received if m["id"] != subscription]
        return events

    async def unsubscribe(self, subscription: int) -> None:
        """End a subscription, dropping the events not read yet."""
        await self.command(type="unsubscribe_events", subscription=subscription)
        self._received = [
            message for message in self._received if message["id"] != subscription
        ]

    async def first_event(self) -> dict[str, Any]:
        """Return the event a new subscription starts with."""
        subscription = await self.subscribe()
        event = await self.event(subscription)
        await self.unsubscribe(subscription)
        return event

    async def overview(self) -> dict[str, Any]:
        """Return the Apple Home overview."""
        return (await self.first_event())["overview"]


async def async_setup_homekit(hass: HomeAssistant) -> None:
    """Set up the homekit integration without a bridge."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()


async def async_set_up_apple_home(hass: HomeAssistant, share: str) -> str:
    """Set up Apple Home through the config flow, returning the bridge."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"share": share}
    )
    await hass.async_block_till_done()
    return result["result"].entry_id


async def async_notify(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Let the debounced update of the Apple Home page go out."""
    freezer.tick(NOTIFY_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def async_reconcile(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Let the debounced reconcile run, and the page hear of it."""
    for _ in range(2):
        freezer.tick(2)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


def bridged_entities(hass: HomeAssistant, entry_id: str) -> set[str]:
    """Return the entities the running bridge has as accessories."""
    entry = hass.config_entries.async_get_entry(entry_id)
    assert entry is not None
    bridge = entry.runtime_data.homekit.bridge
    assert bridge is not None
    return {
        acc.entity_id
        for acc in bridge.accessories.values()
        if isinstance(acc, HomeAccessory) and acc.entity_id
    }


def apple_home_matcher(hass: HomeAssistant) -> PropertyMatcher:
    """Return a snapshot matcher that replaces the random values of Apple Home.

    Entry ids show as the title of their entry, pairing codes as placeholders.
    """
    titles = {
        entry.entry_id: f"<entry {entry.title}>"
        for entry in hass.config_entries.async_entries(DOMAIN)
    }

    def _matcher(*, data: SerializableData, path: PropertyPath) -> SerializableData:
        if not isinstance(data, str):
            return data
        if path and path[-1][0] in ("setup_code", "pairing_qr_url"):
            return f"<{path[-1][0]}>"
        return titles.get(data, data)

    return _matcher


def legacy_bridge(
    title: str,
    port: int,
    entity_filter: dict[str, list[str]] | None = None,
    entity_config: dict[str, Any] | None = None,
    *,
    exclude_accessory_mode: bool = False,
    source: str = SOURCE_USER,
    options_devices: list[str] | None = None,
    **kwargs: Any,
) -> MockConfigEntry:
    """Return a bridge entry as legacy HomeKit left it once it had been set up."""
    data: dict[str, Any] = {CONF_NAME: title, CONF_PORT: port}
    if exclude_accessory_mode:
        data[CONF_EXCLUDE_ACCESSORY_MODE] = True
    return MockConfigEntry(
        domain=DOMAIN,
        source=source,
        title=title,
        data=data,
        options={
            CONF_HOMEKIT_MODE: HOMEKIT_MODE_BRIDGE,
            CONF_FILTER: {
                CONF_INCLUDE_DOMAINS: [],
                CONF_INCLUDE_ENTITIES: [],
                CONF_EXCLUDE_DOMAINS: [],
                CONF_EXCLUDE_ENTITIES: [],
                **(entity_filter or {}),
            },
            CONF_ENTITY_CONFIG: entity_config or {},
            **({CONF_DEVICES: options_devices} if options_devices else {}),
        },
        **kwargs,
    )


def store_aids(
    hass_storage: dict[str, Any], entry: MockConfigEntry, allocations: dict[str, int]
) -> None:
    """Store the accessory IDs a bridge allocated."""
    key = f"{DOMAIN}.{entry.entry_id}.aids"
    hass_storage[key] = {
        "version": 1,
        "minor_version": 1,
        "key": key,
        "data": {"allocations": allocations},
    }


def stored_apple_home(
    main_bridge: str, bridges: dict[str, list[str]], **data: Any
) -> dict[str, Any]:
    """Return what the Apple Home store saves, with the defaults of a new setup."""
    return {
        "version": 1,
        "minor_version": 1,
        "key": STORAGE_KEY,
        "data": {
            "management": MANAGEMENT_AUTO,
            "rules": Rules().as_dict(),
            "main_bridge": main_bridge,
            "bridges": bridges,
            "entity_config": {},
            "entity_config_overrides": {},
            "paused": False,
            "dismissed_suggestions": [],
            "known_suggestions": None,
            "new_accessories": [],
            "pending_moves": [],
            "imported_yaml": [],
            **data,
        },
    }


def mock_device_triggers(
    hass: HomeAssistant, triggers: dict[str, list[dict[str, str]]]
) -> None:
    """Give devices of the test integration their triggers."""

    async def async_get_triggers(
        hass: HomeAssistant, device_id: str
    ) -> list[dict[str, str]]:
        return [
            {
                "platform": "device",
                "domain": "test",
                "device_id": device_id,
                "type": "pressed",
                **trigger,
            }
            for trigger in triggers.get(device_id, [])
        ]

    mock_platform(
        hass,
        "test.device_trigger",
        Mock(
            TRIGGER_SCHEMA=DEVICE_TRIGGER_BASE_SCHEMA.extend(
                {
                    probatio.Required("type"): "pressed",
                    probatio.Required("event_type"): str,
                }
            ),
            async_get_triggers=async_get_triggers,
            spec=["TRIGGER_SCHEMA", "async_get_triggers"],
        ),
    )
