"""Tests for YoLink select."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from yolink.const import ATTR_DEVICE_SPRINKLER
from yolink.model import BRDP

from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant

from . import setup_device

ENTITY_ID = "select.device_mode"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_sprinkler_mode(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Change the sprinkler operating mode."""
    client, _ = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SPRINKLER,
        {"state": {"mode": "manual"}},
    )
    client.execute.return_value = BRDP(code="000000", data={"state": {"mode": "auto"}})
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {SelectServiceArgument.OPTION: "auto"},
        target={TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    client.execute.assert_awaited_once()
    request = client.execute.await_args.kwargs["bsdp"]
    assert request["method"] == "Sprinkler.setState"
    assert request["params"] == {"state": {"mode": "auto"}}
    assert hass.states.get(ENTITY_ID).state == "auto"
