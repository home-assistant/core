"""Tests for the Mobile App config flow."""

from homeassistant.components.mobile_app.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType


async def test_user_step_aborts(hass: HomeAssistant) -> None:
    """Test the user step tells the user to set up from the app."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "install_app"
    assert result["description_placeholders"] == {
        "apps_url": "https://www.home-assistant.io/integrations/mobile_app/#apps"
    }
