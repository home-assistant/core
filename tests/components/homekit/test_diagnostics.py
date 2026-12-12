"""Test homekit diagnostics."""

from unittest.mock import ANY, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.homekit.const import (
    CAMERA_MODE_SECURE_VIDEO,
    CONF_CAMERA_MODE,
    CONF_DEVICES,
    CONF_ENTITY_CONFIG,
    CONF_HOMEKIT_MODE,
    CONF_LINKED_MOTION_SENSOR,
    CONF_STREAM_SOURCE,
    DOMAIN,
    HOMEKIT_MODE_ACCESSORY,
    SHARED_DOMAINS,
)
from homeassistant.components.homekit.rules import Rules
from homeassistant.const import (
    ATTR_CODE,
    CONF_NAME,
    CONF_PORT,
    EVENT_HOMEASSISTANT_STARTED,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from .util import async_init_integration


@pytest.mark.usefixtures("mock_async_zeroconf")
async def test_config_entry_not_running(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hk_driver,
) -> None:
    """Test generating diagnostics for a config entry."""
    entry = await async_init_integration(hass)
    diag = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert diag == {
        "config-entry": {
            "data": {
                "name": "mock_name",
                "port": 12345,
                "unique_linked_sensors": False,
            },
            # A bridge from before Apple Home gets rules that share the same
            "options": {"rules": Rules(domains=frozenset(SHARED_DOMAINS)).as_dict()},
            "title": "Mock Title",
            "version": 2,
        },
        "entity_config": {},
        "entity_config_overrides": {},
        "status": 0,
    }


@pytest.mark.usefixtures("mock_async_zeroconf", "hk_driver")
async def test_config_entry_redacts_codes(
    hass: HomeAssistant, hass_client: ClientSessionGenerator
) -> None:
    """Test lock codes and camera stream sources are left out of diagnostics."""
    hass.states.async_set("lock.front_door", "locked")
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "mock_name", CONF_PORT: 12345},
        options={
            "filter": {
                "exclude_domains": [],
                "exclude_entities": [],
                "include_domains": [],
                "include_entities": ["lock.front_door"],
            },
            CONF_ENTITY_CONFIG: {
                "lock.front_door": {ATTR_CODE: "1234"},
                "camera.porch": {CONF_STREAM_SOURCE: "rtsp://user:secret@porch"},
            },
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    diag = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert diag["entity_config"] == {
        "lock.front_door": {ATTR_CODE: "**REDACTED**"},
        "camera.porch": {CONF_STREAM_SOURCE: "**REDACTED**"},
    }
    # The accessory's own config holds the code too
    assert [accessory["config"] for accessory in diag["bridge"].values()] == [
        {ATTR_CODE: "**REDACTED**"}
    ]
    with (
        patch("pyhap.accessory_driver.AccessoryDriver.async_start"),
        patch("homeassistant.components.homekit.HomeKit.async_stop"),
        patch("homeassistant.components.homekit.async_port_is_available"),
    ):
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_async_zeroconf")
async def test_config_entry_running(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hk_driver,
) -> None:
    """Test generating diagnostics for a bridge config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_NAME: "mock_name", CONF_PORT: 12345}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    diag = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert diag == {
        "bridge": {},
        "iid_storage": {
            "1": {
                "3E__14_": 2,
                "3E__20_": 3,
                "3E__21_": 4,
                "3E__23_": 5,
                "3E__30_": 6,
                "3E__52_": 7,
                "A2__37_": 9,
                "A2___": 8,
            }
        },
        "accessories": [
            {
                "aid": 1,
                "services": [
                    {
                        "characteristics": [
                            {"format": "bool", "iid": 2, "perms": ["pw"], "type": "14"},
                            {
                                "format": "string",
                                "iid": 3,
                                "perms": ["pr"],
                                "type": "20",
                                "value": "Home Assistant",
                            },
                            {
                                "format": "string",
                                "iid": 4,
                                "perms": ["pr"],
                                "type": "21",
                                "value": "Bridge",
                            },
                            {
                                "format": "string",
                                "iid": 5,
                                "perms": ["pr"],
                                "type": "23",
                                "value": "mock_name",
                            },
                            {
                                "format": "string",
                                "iid": 6,
                                "perms": ["pr"],
                                "type": "30",
                                "value": "homekit.bridge",
                            },
                            {
                                "format": "string",
                                "iid": 7,
                                "perms": ["pr"],
                                "type": "52",
                                "value": ANY,
                            },
                        ],
                        "iid": 1,
                        "type": "3E",
                    },
                    {
                        "characteristics": [
                            {
                                "format": "string",
                                "iid": 9,
                                "perms": ["pr"],
                                "type": "37",
                                "value": "01.01.00",
                            }
                        ],
                        "iid": 8,
                        "type": "A2",
                    },
                ],
            }
        ],
        "client_properties": {},
        "config-entry": {
            "data": {
                "name": "mock_name",
                "port": 12345,
                "unique_linked_sensors": False,
            },
            # A bridge from before Apple Home gets rules that share the same
            "options": {"rules": Rules(domains=frozenset(SHARED_DOMAINS)).as_dict()},
            "title": "Mock Title",
            "version": 2,
        },
        "config_version": 2,
        "pairing_id": ANY,
        "entity_config": {},
        "entity_config_overrides": {},
        "status": 1,
    }

    with (
        patch("pyhap.accessory_driver.AccessoryDriver.async_start"),
        patch("homeassistant.components.homekit.HomeKit.async_stop"),
        patch("homeassistant.components.homekit.async_port_is_available"),
    ):
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_async_zeroconf")
async def test_config_entry_accessory(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hk_driver,
) -> None:
    """Test generating diagnostics for an accessory config entry."""
    hass.states.async_set("light.demo", "on")

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_NAME: "mock_name",
            CONF_PORT: 12345,
            CONF_HOMEKIT_MODE: HOMEKIT_MODE_ACCESSORY,
            "filter": {
                "exclude_domains": [],
                "exclude_entities": [],
                "include_domains": [],
                "include_entities": ["light.demo"],
            },
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    diag = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert diag == {
        "accessories": [
            {
                "aid": 1,
                "services": [
                    {
                        "characteristics": [
                            {"format": "bool", "iid": 2, "perms": ["pw"], "type": "14"},
                            {
                                "format": "string",
                                "iid": 3,
                                "perms": ["pr"],
                                "type": "20",
                                "value": "Home Assistant Light",
                            },
                            {
                                "format": "string",
                                "iid": 4,
                                "perms": ["pr"],
                                "type": "21",
                                "value": "Light",
                            },
                            {
                                "format": "string",
                                "iid": 5,
                                "perms": ["pr"],
                                "type": "23",
                                "value": "demo",
                            },
                            {
                                "format": "string",
                                "iid": 6,
                                "perms": ["pr"],
                                "type": "30",
                                "value": "light.demo",
                            },
                            {
                                "format": "string",
                                "iid": 7,
                                "perms": ["pr"],
                                "type": "52",
                                "value": ANY,
                            },
                        ],
                        "iid": 1,
                        "type": "3E",
                    },
                    {
                        "characteristics": [
                            {
                                "format": "string",
                                "iid": 9,
                                "perms": ["pr"],
                                "type": "37",
                                "value": "01.01.00",
                            }
                        ],
                        "iid": 8,
                        "type": "A2",
                    },
                    {
                        "characteristics": [
                            {
                                "format": "bool",
                                "iid": 11,
                                "perms": ["pr", "pw", "ev"],
                                "type": "25",
                                "value": True,
                            }
                        ],
                        "iid": 10,
                        "type": "43",
                    },
                ],
            }
        ],
        "accessory": {
            "aid": 1,
            "category": 5,
            "config": {},
            "entity_id": "light.demo",
            "entity_state": {
                "attributes": {},
                "context": {"id": ANY, "parent_id": None, "user_id": None},
                "entity_id": "light.demo",
                "last_changed": ANY,
                "last_reported": ANY,
                "last_updated": ANY,
                "state": "on",
            },
            "name": "demo",
        },
        "client_properties": {},
        "config-entry": {
            "data": {
                "name": "mock_name",
                "port": 12345,
                "unique_linked_sensors": False,
            },
            "options": {
                "filter": {
                    "exclude_domains": [],
                    "exclude_entities": [],
                    "include_domains": [],
                    "include_entities": ["light.demo"],
                },
                "mode": "accessory",
            },
            "title": "Mock Title",
            "version": 2,
        },
        "config_version": 2,
        "pairing_id": ANY,
        "iid_storage": {
            "1": {
                "3E__14_": 2,
                "3E__20_": 3,
                "3E__21_": 4,
                "3E__23_": 5,
                "3E__30_": 6,
                "3E__52_": 7,
                "43__25_": 11,
                "43___": 10,
                "A2__37_": 9,
                "A2___": 8,
            }
        },
        "entity_config": {},
        "entity_config_overrides": {},
        "status": 1,
    }
    with (
        patch("pyhap.accessory_driver.AccessoryDriver.async_start"),
        patch("homeassistant.components.homekit.HomeKit.async_stop"),
        patch("homeassistant.components.homekit.async_port_is_available"),
    ):
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_async_zeroconf")
async def test_config_entry_with_trigger_accessory(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hk_driver,
    demo_cleanup,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test diagnostics for a bridge config entry with trigger accessory."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "demo", {"demo": {}})
    hk_driver.publish = MagicMock()

    demo_config_entry = MockConfigEntry(domain="domain")
    demo_config_entry.add_to_hass(hass)
    assert await async_setup_component(hass, "demo", {"demo": {}})
    await hass.async_block_till_done()

    entry = entity_registry.async_get("light.ceiling_lights")
    assert entry is not None
    device_id = entry.device_id

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_NAME: "mock_name",
            CONF_PORT: 12345,
            CONF_DEVICES: [device_id],
            "filter": {
                "exclude_domains": [],
                "exclude_entities": [],
                "include_domains": [],
                "include_entities": ["light.none"],
            },
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    diag = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    diag.pop("iid_storage")
    diag.pop("bridge")
    assert diag == {
        "accessories": [
            {
                "aid": 1,
                "services": [
                    {
                        "characteristics": [
                            {"format": "bool", "iid": 2, "perms": ["pw"], "type": "14"},
                            {
                                "format": "string",
                                "iid": 3,
                                "perms": ["pr"],
                                "type": "20",
                                "value": "Home Assistant",
                            },
                            {
                                "format": "string",
                                "iid": 4,
                                "perms": ["pr"],
                                "type": "21",
                                "value": "Bridge",
                            },
                            {
                                "format": "string",
                                "iid": 5,
                                "perms": ["pr"],
                                "type": "23",
                                "value": "mock_name",
                            },
                            {
                                "format": "string",
                                "iid": 6,
                                "perms": ["pr"],
                                "type": "30",
                                "value": "homekit.bridge",
                            },
                            {
                                "format": "string",
                                "iid": 7,
                                "perms": ["pr"],
                                "type": "52",
                                "value": ANY,
                            },
                        ],
                        "iid": 1,
                        "type": "3E",
                    },
                    {
                        "characteristics": [
                            {
                                "format": "string",
                                "iid": 9,
                                "perms": ["pr"],
                                "type": "37",
                                "value": "01.01.00",
                            }
                        ],
                        "iid": 8,
                        "type": "A2",
                    },
                ],
            },
            {
                "aid": ANY,
                "services": [
                    {
                        "characteristics": [
                            {"format": "bool", "iid": 2, "perms": ["pw"], "type": "14"},
                            {
                                "format": "string",
                                "iid": 3,
                                "perms": ["pr"],
                                "type": "20",
                                "value": "Demo",
                            },
                            {
                                "format": "string",
                                "iid": 4,
                                "perms": ["pr"],
                                "type": "21",
                                "value": "Home Assistant",
                            },
                            {
                                "format": "string",
                                "iid": 5,
                                "perms": ["pr"],
                                "type": "23",
                                "value": "Ceiling Lights",
                            },
                            {
                                "format": "string",
                                "iid": 6,
                                "perms": ["pr"],
                                "type": "30",
                                "value": device_id,
                            },
                            {
                                "format": "string",
                                "iid": 7,
                                "perms": ["pr"],
                                "type": "52",
                                "value": ANY,
                            },
                        ],
                        "iid": 1,
                        "type": "3E",
                    },
                    {
                        "characteristics": [
                            {
                                "format": "uint8",
                                "iid": 9,
                                "perms": ["pr", "ev"],
                                "type": "73",
                                "valid-values": [0],
                                "value": None,
                            },
                            {
                                "format": "string",
                                "iid": 10,
                                "perms": ["pr"],
                                "type": "23",
                                "value": "Ceiling Lights Changed States",
                            },
                            {
                                "format": "string",
                                "iid": 11,
                                "perms": ["pr", "pw", "ev"],
                                "type": "E3",
                                "value": "Ceiling Lights Changed States",
                            },
                            {
                                "format": "uint8",
                                "iid": 12,
                                "maxValue": 255,
                                "minStep": 1,
                                "minValue": 1,
                                "perms": ["pr"],
                                "type": "CB",
                                "value": 1,
                            },
                        ],
                        "iid": 8,
                        "linked": [13],
                        "type": "89",
                    },
                    {
                        "characteristics": [
                            {
                                "format": "uint8",
                                "iid": 14,
                                "perms": ["pr"],
                                "type": "CD",
                                "valid-values": [0, 1],
                                "value": 1,
                            }
                        ],
                        "iid": 13,
                        "type": "CC",
                    },
                    {
                        "characteristics": [
                            {
                                "format": "uint8",
                                "iid": 16,
                                "perms": ["pr", "ev"],
                                "type": "73",
                                "valid-values": [0],
                                "value": None,
                            },
                            {
                                "format": "string",
                                "iid": 17,
                                "perms": ["pr"],
                                "type": "23",
                                "value": "Ceiling Lights Turned Off",
                            },
                            {
                                "format": "string",
                                "iid": 18,
                                "perms": ["pr", "pw", "ev"],
                                "type": "E3",
                                "value": "Ceiling Lights Turned Off",
                            },
                            {
                                "format": "uint8",
                                "iid": 19,
                                "maxValue": 255,
                                "minStep": 1,
                                "minValue": 1,
                                "perms": ["pr"],
                                "type": "CB",
                                "value": 2,
                            },
                        ],
                        "iid": 15,
                        "linked": [20],
                        "type": "89",
                    },
                    {
                        "characteristics": [
                            {
                                "format": "uint8",
                                "iid": 21,
                                "perms": ["pr"],
                                "type": "CD",
                                "valid-values": [0, 1],
                                "value": 1,
                            }
                        ],
                        "iid": 20,
                        "type": "CC",
                    },
                    {
                        "characteristics": [
                            {
                                "format": "uint8",
                                "iid": 23,
                                "perms": ["pr", "ev"],
                                "type": "73",
                                "valid-values": [0],
                                "value": None,
                            },
                            {
                                "format": "string",
                                "iid": 24,
                                "perms": ["pr"],
                                "type": "23",
                                "value": "Ceiling Lights Turned On",
                            },
                            {
                                "format": "string",
                                "iid": 25,
                                "perms": ["pr", "pw", "ev"],
                                "type": "E3",
                                "value": "Ceiling Lights Turned On",
                            },
                            {
                                "format": "uint8",
                                "iid": 26,
                                "maxValue": 255,
                                "minStep": 1,
                                "minValue": 1,
                                "perms": ["pr"],
                                "type": "CB",
                                "value": 3,
                            },
                        ],
                        "iid": 22,
                        "linked": [27],
                        "type": "89",
                    },
                    {
                        "characteristics": [
                            {
                                "format": "uint8",
                                "iid": 28,
                                "perms": ["pr"],
                                "type": "CD",
                                "valid-values": [0, 1],
                                "value": 1,
                            }
                        ],
                        "iid": 27,
                        "type": "CC",
                    },
                ],
            },
        ],
        "client_properties": {},
        "config-entry": {
            "data": {
                "name": "mock_name",
                "port": 12345,
                "unique_linked_sensors": False,
            },
            "options": {
                "devices": [device_id],
                "filter": {
                    "exclude_domains": [],
                    "exclude_entities": [],
                    "include_domains": [],
                    "include_entities": ["light.none"],
                },
                "rules": Rules(domains=frozenset(), always=("light.none",)).as_dict(),
            },
            "title": "Mock Title",
            "version": 2,
        },
        "config_version": 2,
        "pairing_id": ANY,
        "entity_config": {},
        "entity_config_overrides": {},
        "status": 1,
    }

    with (
        patch("pyhap.accessory_driver.AccessoryDriver.async_start"),
        patch("homeassistant.components.homekit.HomeKit.async_stop"),
        patch("homeassistant.components.homekit.async_port_is_available"),
    ):
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_async_zeroconf", "hk_driver", "recording_transport")
async def test_config_entry_secure_video_camera(
    hass: HomeAssistant, hass_client: ClientSessionGenerator
) -> None:
    """Test diagnostics of a camera that records to HomeKit Secure Video."""
    hass.states.async_set("camera.front", "idle")
    hass.states.async_set("binary_sensor.motion", "off")
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_NAME: "mock_name",
            CONF_PORT: 12345,
            CONF_HOMEKIT_MODE: HOMEKIT_MODE_ACCESSORY,
            "filter": {
                "exclude_domains": [],
                "exclude_entities": [],
                "include_domains": [],
                "include_entities": ["camera.front"],
            },
        },
        options={
            CONF_ENTITY_CONFIG: {
                "camera.front": {
                    CONF_STREAM_SOURCE: "rtsp://cam",
                    CONF_LINKED_MOTION_SENSOR: "binary_sensor.motion",
                    CONF_CAMERA_MODE: CAMERA_MODE_SECURE_VIDEO,
                }
            }
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    diag = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert diag["accessory"]["secure_video"] == {
        "active": False,
        "audio_active": False,
        "homekit_camera_active": True,
        "selected_configuration": None,
        "transport_port": None,
        "connections": 0,
    }
    with (
        patch("pyhap.accessory_driver.AccessoryDriver.async_start"),
        patch("homeassistant.components.homekit.HomeKit.async_stop"),
        patch("homeassistant.components.homekit.async_port_is_available"),
    ):
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
