"""deCONZ switch platform tests."""

from collections.abc import Callable
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import snapshot_platform
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.siren import (
    DOMAIN as SIREN_DOMAIN,
    SirenService,
    SirenServiceArgument,
)
from homeassistant.const import STATE_OFF, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import ConfigEntryFactoryType, WebsocketDataType


@pytest.mark.parametrize(
    "light_payload",
    [
        {
            "name": "Warning device",
            "type": "Warning device",
            "state": {"alert": "lselect", "reachable": True},
            "uniqueid": "00:00:00:00:00:00:00:00-00",
        }
    ],
)
async def test_sirens(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    config_entry_factory: ConfigEntryFactoryType,
    light_ws_data: WebsocketDataType,
    mock_put_request: Callable[[str, str], AiohttpClientMocker],
) -> None:
    """Test that siren entities are created."""
    with patch("homeassistant.components.deconz.PLATFORMS", [Platform.SIREN]):
        config_entry = await config_entry_factory()
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)

    await light_ws_data({"state": {"alert": None}})
    assert hass.states.get("siren.warning_device").state == STATE_OFF

    # Verify service calls

    aioclient_mock = mock_put_request("/lights/0/state")

    # Service turn on siren

    await hass.services.async_call(
        SIREN_DOMAIN,
        SirenService.TURN_ON,
        {TargetKey.ENTITY_ID: "siren.warning_device"},
        blocking=True,
    )
    assert aioclient_mock.mock_calls[1][2] == {"alert": "lselect"}

    # Service turn off siren

    await hass.services.async_call(
        SIREN_DOMAIN,
        SirenService.TURN_OFF,
        {TargetKey.ENTITY_ID: "siren.warning_device"},
        blocking=True,
    )
    assert aioclient_mock.mock_calls[2][2] == {"alert": "none"}

    # Service turn on siren with duration

    await hass.services.async_call(
        SIREN_DOMAIN,
        SirenService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "siren.warning_device",
            SirenServiceArgument.DURATION: 10,
        },
        blocking=True,
    )
    assert aioclient_mock.mock_calls[3][2] == {"alert": "lselect", "ontime": 100}
