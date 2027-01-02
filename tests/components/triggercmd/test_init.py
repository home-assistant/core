"""Tests for the triggercmd integration setup."""

from http import HTTPStatus

from pytest_homeassistant.common import MockConfigEntry
import respx

from homeassistant.components.triggercmd.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_TOKEN
from homeassistant.core import HomeAssistant

from .test_config_flow import invalid_token_with_length_100_or_more


@respx.mock
async def test_setup_retry_on_rejected_token(hass: HomeAssistant) -> None:
    """Test setup is retried when TRIGGERcmd rejects the token."""
    respx.get(url__startswith="https://www.triggercmd.com/api/").respond(
        HTTPStatus.UNAUTHORIZED, json={"err": "Invalid Token!"}
    )
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_TOKEN: invalid_token_with_length_100_or_more}
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
