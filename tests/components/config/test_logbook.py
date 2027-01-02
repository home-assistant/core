"""Test config logbook."""

from homeassistant.components.config import auth as auth_config
from homeassistant.components.config.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from tests.components.logbook.common import MockRow, mock_humanify


async def test_humanify_impersonation_events(hass: HomeAssistant) -> None:
    """Test humanifying impersonation events."""
    hass.config.components.add("recorder")
    assert await async_setup_component(hass, DOMAIN, {})
    assert await async_setup_component(hass, "logbook", {})
    await hass.async_block_till_done()
    data = {
        "user_id": "kid-id",
        "user_name": "Kid",
        "impersonator_user_id": "admin-id",
        "impersonator_name": "Admin",
    }

    started, ended = mock_humanify(
        hass,
        [
            MockRow(auth_config.EVENT_USER_IMPERSONATED, data),
            MockRow(auth_config.EVENT_USER_IMPERSONATION_ENDED, data),
        ],
    )

    assert started["name"] == "Admin"
    assert started["message"] == "started viewing as Kid"
    assert started["icon"] == "mdi:account-eye"
    assert ended["name"] == "Admin"
    assert ended["message"] == "stopped viewing as Kid"
