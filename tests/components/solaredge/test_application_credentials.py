"""Tests for the SolarEdge OAuth implementation."""

import time
from unittest.mock import Mock, patch

from aiosolaredge.v2 import (
    AuthenticationError,
    InvalidResponseError,
    SolarEdgeV2ConnectionError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.solaredge.const import CONF_SITE_ID, DOMAIN
from homeassistant.const import CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    OAuth2TokenRequestConnectionError,
    OAuth2TokenRequestReauthError,
    OAuth2TokenRequestTransientError,
)
from homeassistant.helpers import config_entry_oauth2_flow

from .conftest import SITE_ID


async def test_rotated_refresh_token_is_persisted(
    hass: HomeAssistant,
    setup_credentials: None,
) -> None:
    """Test every rotated refresh token is stored in the config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="SolarEdge",
        unique_id=SITE_ID,
        data={
            CONF_SITE_ID: SITE_ID,
            "auth_implementation": DOMAIN,
            CONF_TOKEN: {
                "access_token": "expired-access-token",
                "refresh_token": "old-refresh-token",
                "expires_at": time.time() - 60,
                "expires_in": 7200,
            },
        },
        version=2,
    )
    entry.add_to_hass(hass)
    implementation = (
        await config_entry_oauth2_flow.async_get_config_entry_implementation(
            hass, entry
        )
    )
    session = config_entry_oauth2_flow.OAuth2Session(hass, entry, implementation)

    with patch(
        "homeassistant.components.solaredge.application_credentials.async_request_token",
        return_value={
            "access_token": "new-access-token",
            "refresh_token": "rotated-refresh-token",
            "expires_in": 7200,
            "token_type": "Bearer",
        },
    ) as request_token:
        await session.async_ensure_token_valid()

    assert request_token.call_args.args[1]["grant_type"] == "refresh_token"

    assert entry.data[CONF_TOKEN]["access_token"] == "new-access-token"
    assert entry.data[CONF_TOKEN]["refresh_token"] == "rotated-refresh-token"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (SolarEdgeV2ConnectionError(), OAuth2TokenRequestConnectionError),
        (
            InvalidResponseError(http_status=200, request_info=Mock()),
            OAuth2TokenRequestConnectionError,
        ),
        (
            AuthenticationError(http_status=400, request_info=Mock()),
            OAuth2TokenRequestReauthError,
        ),
        (
            SolarEdgeV2ConnectionError(http_status=503, request_info=Mock()),
            OAuth2TokenRequestTransientError,
        ),
    ],
)
async def test_token_request_errors_are_mapped(
    hass: HomeAssistant,
    setup_credentials: None,
    error: Exception,
    expected: type[Exception],
) -> None:
    """Test token request failures map to Home Assistant's OAuth errors."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=SITE_ID,
        data={CONF_SITE_ID: SITE_ID, "auth_implementation": DOMAIN},
        version=2,
    )
    entry.add_to_hass(hass)
    implementation = (
        await config_entry_oauth2_flow.async_get_config_entry_implementation(
            hass, entry
        )
    )

    with (
        patch(
            "homeassistant.components.solaredge.application_credentials.async_request_token",
            side_effect=error,
        ),
        pytest.raises(expected),
    ):
        await implementation.async_refresh_token(
            {"refresh_token": "refresh-token", "expires_in": 7200}
        )
