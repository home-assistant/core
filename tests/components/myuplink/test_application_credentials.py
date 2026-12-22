"""Test the myUplink application credentials."""

from homeassistant.components.myuplink.application_credentials import (
    async_get_description_placeholders,
)
from homeassistant.core import HomeAssistant


async def test_description_placeholders(hass: HomeAssistant) -> None:
    """Test the links shown when the credentials are added."""
    assert await async_get_description_placeholders(hass) == {
        "more_info_url": "https://www.home-assistant.io/integrations/myuplink/",
        "create_creds_url": "https://dev.myuplink.com/apps",
        "callback_url": "https://my.home-assistant.io/redirect/oauth",
    }
