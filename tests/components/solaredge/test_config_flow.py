"""Tests for the SolarEdge config flow."""

from unittest.mock import AsyncMock

from aiohttp import ClientError, ClientResponseError
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.recorder import Recorder
from homeassistant.components.solaredge.const import (
    CONF_SECTION_WEB_AUTH,
    CONF_SITE_ID,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_IGNORE, SOURCE_USER
from homeassistant.const import CONF_API_KEY, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component

from .conftest import API_KEY, PASSWORD, USERNAME, SolarEdgeV2Api
from .test_v2_oauth_web_settings import _authorize, _register_implementation

SITE = "123"


@pytest.fixture(autouse=True)
async def setup_credentials(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """Load application credentials and a SolarEdge application."""
    assert await async_setup_component(hass, "application_credentials", {})
    await _register_implementation(hass)


@pytest.mark.usefixtures("mock_setup_entry")
async def test_already_configured(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    v2_api: SolarEdgeV2Api,
    token_request: AsyncMock,
) -> None:
    """A configured site is refused; another site is set up after sign-in."""
    MockConfigEntry(
        domain=DOMAIN, data={CONF_SITE_ID: SITE, CONF_API_KEY: API_KEY}
    ).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SITE_ID: SITE}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_SITE_ID: "already_configured"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SITE_ID: "456"}
    )
    result = await _authorize(hass, hass_client, v2_api, token_request, result, 456)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_SITE_ID] == "456"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_ignored_entry_does_not_cause_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    v2_api: SolarEdgeV2Api,
    token_request: AsyncMock,
) -> None:
    """An ignored entry does not block setting up a site."""
    MockConfigEntry(domain=DOMAIN, data={}, source=SOURCE_IGNORE).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SITE_ID: SITE}
    )
    result = await _authorize(hass, hass_client, v2_api, token_request, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("api_exception", "expected_error"),
    [
        (ClientResponseError(None, None, status=401), "invalid_auth"),
        (ClientResponseError(None, None, status=403), "invalid_auth"),
        (ClientResponseError(None, None, status=400), "cannot_connect"),
        (ClientResponseError(None, None, status=500), "cannot_connect"),
        (TimeoutError(), "cannot_connect"),
        (ClientError(), "cannot_connect"),
    ],
)
async def test_web_login_errors(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    v2_api: SolarEdgeV2Api,
    token_request: AsyncMock,
    solaredge_web_api: AsyncMock,
    api_exception: Exception,
    expected_error: str,
) -> None:
    """The optional web login is validated before sign-in, and can recover."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    solaredge_web_api.async_get_equipment.side_effect = api_exception
    user_input = {
        CONF_SITE_ID: SITE,
        CONF_SECTION_WEB_AUTH: {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    }
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected_error}

    solaredge_web_api.async_get_equipment.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    result = await _authorize(hass, hass_client, v2_api, token_request, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_USERNAME] == USERNAME
