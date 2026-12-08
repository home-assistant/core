"""deCONZ lock platform tests."""

from collections.abc import Callable
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import snapshot_platform
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN, LockService, LockState
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import ConfigEntryFactoryType, WebsocketDataType


@pytest.mark.parametrize(
    "light_payload",
    [
        {
            "etag": "5c2ec06cde4bd654aef3a555fcd8ad12",
            "hascolor": False,
            "lastannounced": None,
            "lastseen": "2020-08-22T15:29:03Z",
            "manufacturername": "Danalock",
            "modelid": "V3-BTZB",
            "name": "Door lock",
            "state": {"alert": "none", "on": False, "reachable": True},
            "swversion": "19042019",
            "type": "Door Lock",
            "uniqueid": "00:00:00:00:00:00:00:00-00",
        }
    ],
)
async def test_lock_from_light(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    config_entry_factory: ConfigEntryFactoryType,
    mock_put_request: Callable[[str, str], AiohttpClientMocker],
    light_ws_data: WebsocketDataType,
) -> None:
    """Test that all supported lock entities based on lights are created."""
    with patch("homeassistant.components.deconz.PLATFORMS", [Platform.LOCK]):
        config_entry = await config_entry_factory()
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)

    await light_ws_data({"state": {"on": True}})
    assert hass.states.get("lock.door_lock").state == LockState.LOCKED

    # Verify service calls

    aioclient_mock = mock_put_request("/lights/0/state")

    # Service lock door

    await hass.services.async_call(
        LOCK_DOMAIN,
        LockService.LOCK,
        {TargetKey.ENTITY_ID: "lock.door_lock"},
        blocking=True,
    )
    assert aioclient_mock.mock_calls[1][2] == {"on": True}

    # Service unlock door

    await hass.services.async_call(
        LOCK_DOMAIN,
        LockService.UNLOCK,
        {TargetKey.ENTITY_ID: "lock.door_lock"},
        blocking=True,
    )
    assert aioclient_mock.mock_calls[2][2] == {"on": False}


@pytest.mark.parametrize(
    "sensor_payload",
    [
        {
            "config": {
                "battery": 100,
                "lock": False,
                "on": True,
                "reachable": True,
            },
            "ep": 11,
            "etag": "a43862f76b7fa48b0fbb9107df123b0e",
            "lastseen": "2021-03-06T22:25Z",
            "manufacturername": "Onesti Products AS",
            "modelid": "easyCodeTouch_v1",
            "name": "Door lock",
            "state": {
                "lastupdated": "2021-03-06T21:25:45.624",
                "lockstate": "unlocked",
            },
            "swversion": "20201211",
            "type": "ZHADoorLock",
            "uniqueid": "00:00:00:00:00:00:00:00-00",
        }
    ],
)
async def test_lock_from_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    config_entry_factory: ConfigEntryFactoryType,
    mock_put_request: Callable[[str, str], AiohttpClientMocker],
    sensor_ws_data: WebsocketDataType,
) -> None:
    """Test that all supported lock entities based on sensors are created."""
    with patch("homeassistant.components.deconz.PLATFORMS", [Platform.LOCK]):
        config_entry = await config_entry_factory()
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)

    await sensor_ws_data({"state": {"lockstate": "locked"}})
    assert hass.states.get("lock.door_lock").state == LockState.LOCKED

    # Verify service calls

    aioclient_mock = mock_put_request("/sensors/0/config")

    # Service lock door

    await hass.services.async_call(
        LOCK_DOMAIN,
        LockService.LOCK,
        {TargetKey.ENTITY_ID: "lock.door_lock"},
        blocking=True,
    )
    assert aioclient_mock.mock_calls[1][2] == {"lock": True}

    # Service unlock door

    await hass.services.async_call(
        LOCK_DOMAIN,
        LockService.UNLOCK,
        {TargetKey.ENTITY_ID: "lock.door_lock"},
        blocking=True,
    )
    assert aioclient_mock.mock_calls[2][2] == {"lock": False}
