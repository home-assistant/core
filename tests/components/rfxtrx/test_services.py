"""The tests for the Rfxtrx services."""

import probatio
import pytest

from homeassistant.components.rfxtrx import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .conftest import setup_rfx_test_cfg


async def test_send_invalid_event(hass: HomeAssistant) -> None:
    """Test send of an invalid event fails validation."""
    await setup_rfx_test_cfg(hass)

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN, "send", {"event": "invalid"}, blocking=True
        )


async def test_send_not_connected(hass: HomeAssistant) -> None:
    """Test send fails if there is no active RFXtrx connection."""
    entry = await setup_rfx_test_cfg(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)

    with pytest.raises(HomeAssistantError, match="RFXtrx is not connected"):
        await hass.services.async_call(
            DOMAIN, "send", {"event": "0a520802060101ff0f0269"}, blocking=True
        )
