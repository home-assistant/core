"""SolarEdge OAuth contract tests using synthetic credentials and responses."""

import asyncio
from unittest.mock import AsyncMock, patch

from aiosolaredge.v2 import (
    AuthenticationError,
    InvalidResponseError,
    RateLimitError,
    SolarEdgeV2ConnectionError,
    SolarEdgeV2Error,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry
from yarl import URL

from homeassistant.components.application_credentials import ClientCredential
from homeassistant.components.solaredge.application_credentials import (
    async_get_auth_implementation,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    OAuth2TokenRequestConnectionError,
    OAuth2TokenRequestReauthError,
    OAuth2TokenRequestTransientError,
)
from homeassistant.helpers import config_entry_oauth2_flow
from homeassistant.helpers.network import NoURLAvailableError


async def test_exchange_and_refresh(
    hass: HomeAssistant, token_request: AsyncMock
) -> None:
    """Both requests carry the client credentials and keep the rotated token."""
    implementation = await async_get_auth_implementation(
        hass, "solaredge", ClientCredential("synthetic-client", "synthetic-secret")
    )
    token_request.return_value = {
        "access_token": "synthetic-access",
        "refresh_token": "synthetic-refresh",
        "expires_in": 7200,
        "token_type": "Bearer",
    }
    result = await implementation.async_resolve_external_data(
        {
            "code": "synthetic-code",
            "state": {"redirect_uri": "https://example.com/callback"},
        }
    )
    assert result["refresh_token"] == "synthetic-refresh"
    body = token_request.call_args.args[1]
    assert body["grant_type"] == "authorization_code"
    assert body["redirect_uri"] == "https://example.com/callback"
    assert body["client_id"] == "synthetic-client"
    assert body["client_secret"] == "synthetic-secret"
    token_request.return_value = {
        "access_token": "synthetic-access-2",
        "refresh_token": "synthetic-refresh-2",
        "expires_in": 7200,
        "token_type": "Bearer",
    }
    result = await implementation.async_refresh_token(result)
    assert result["refresh_token"] == "synthetic-refresh-2"
    assert token_request.call_args.args[1]["grant_type"] == "refresh_token"
    assert token_request.call_args.args[1]["refresh_token"] == "synthetic-refresh"


@pytest.mark.parametrize(
    ("raised", "error"),
    [
        (AuthenticationError(http_status=400), OAuth2TokenRequestReauthError),
        (AuthenticationError(http_status=401), OAuth2TokenRequestReauthError),
        (
            RateLimitError(None, monthly_exhausted=False),
            OAuth2TokenRequestTransientError,
        ),
        (
            SolarEdgeV2ConnectionError(http_status=503),
            OAuth2TokenRequestTransientError,
        ),
        (SolarEdgeV2Error(http_status=302), OAuth2TokenRequestConnectionError),
        (SolarEdgeV2ConnectionError(), OAuth2TokenRequestConnectionError),
        (InvalidResponseError(http_status=200), OAuth2TokenRequestConnectionError),
    ],
)
async def test_token_errors_mapped(
    hass: HomeAssistant,
    token_request: AsyncMock,
    raised: Exception,
    error: type[Exception],
) -> None:
    """Library errors map to Home Assistant's token errors."""
    implementation = await async_get_auth_implementation(
        hass, "solaredge", ClientCredential("synthetic-client", "synthetic-secret")
    )
    token_request.side_effect = raised
    with pytest.raises(error):
        await implementation.async_refresh_token({"refresh_token": "synthetic-refresh"})
    token_request.assert_awaited_once()


async def test_authorize_preserves_signed_state_and_generated_redirect(
    hass: HomeAssistant,
    token_request: AsyncMock,
) -> None:
    """Never work around a provider by removing HA's CSRF state."""
    implementation = await async_get_auth_implementation(
        hass, "solaredge", ClientCredential("synthetic-client", "synthetic-secret")
    )
    hass.config.components.add("my")
    hass.config.external_url = "https://example.com"
    url = URL(await implementation.async_generate_authorize_url("synthetic-flow"))
    assert url.host == "connect.solaredge.com"
    assert (
        url.query["redirect_uri"]
        == "https://example.com/auth/external/callback/solaredge"
    )
    assert url.query["external_id"] == url.query["state"]
    state = config_entry_oauth2_flow._decode_jwt(hass, url.query["state"])
    assert state["flow_id"] == "synthetic-flow"
    assert state["redirect_uri"] == url.query["redirect_uri"]
    assert state["exp"] > 0
    assert state["nonce"]
    assert url.query["scope"] == "SITE_DATA DEVICE_DATA"
    assert "synthetic-secret" not in str(url)
    token_request.return_value = {
        "access_token": "synthetic-access",
        "refresh_token": "synthetic-refresh",
        "expires_in": 7200,
        "token_type": "Bearer",
    }
    await implementation.async_resolve_external_data(
        {"code": "synthetic-code", "state": state}
    )
    assert token_request.call_args.args[1]["redirect_uri"] == url.query["redirect_uri"]
    assert (
        config_entry_oauth2_flow._decode_jwt(hass, url.query["state"] + "tampered")
        is None
    )


async def test_refresh_serialized_and_persisted(hass: HomeAssistant) -> None:
    """Concurrent reads must not consume the one-use refresh token twice."""
    entry = MockConfigEntry(
        domain="solaredge",
        data={
            "token": {
                "access_token": "synthetic-access",
                "refresh_token": "synthetic-refresh",
                "expires_at": 0,
            }
        },
    )
    entry.add_to_hass(hass)
    implementation = await async_get_auth_implementation(
        hass, "solaredge", ClientCredential("synthetic-client", "synthetic-secret")
    )
    session = config_entry_oauth2_flow.OAuth2Session(hass, entry, implementation)
    with patch.object(
        implementation,
        "async_refresh_token",
        new=AsyncMock(
            return_value={
                "access_token": "synthetic-access-2",
                "refresh_token": "synthetic-refresh-2",
                "expires_at": 9999999999,
            }
        ),
    ) as refresh:
        await asyncio.gather(
            session.async_ensure_token_valid(), session.async_ensure_token_valid()
        )
        refresh.assert_awaited_once()
    assert entry.data["token"]["refresh_token"] == "synthetic-refresh-2"


@pytest.mark.parametrize("external_url", [None, "http://example.com"])
async def test_direct_callback_does_not_fall_back_to_relay(
    hass: HomeAssistant,
    external_url: str | None,
) -> None:
    """Fail closed when the instance has no eligible HTTPS external URL."""
    hass.config.components.add("my")
    hass.config.external_url = external_url
    implementation = await async_get_auth_implementation(
        hass, "solaredge", ClientCredential("synthetic-client", "synthetic-secret")
    )
    with pytest.raises(NoURLAvailableError):
        await implementation.async_generate_authorize_url("synthetic-flow")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("access_token", ""),
        ("refresh_token", ""),
        ("expires_in", True),
        ("expires_in", -1),
        ("expires_in", "synthetic-secret-echo"),
        ("token_type", 42),
        ("token_type", "NotBearer"),
    ],
)
async def test_malformed_token_is_not_logged_or_persisted(
    hass: HomeAssistant,
    token_request: AsyncMock,
    field: str,
    value: object,
) -> None:
    """Reject malformed token responses before generic helpers can log them."""
    implementation = await async_get_auth_implementation(
        hass, "solaredge", ClientCredential("synthetic-client", "synthetic-secret")
    )
    token = {
        "access_token": "synthetic-access",
        "refresh_token": "synthetic-refresh",
        "expires_in": 7200,
        "token_type": "Bearer",
    }
    token[field] = value
    token_request.return_value = token
    with pytest.raises(OAuth2TokenRequestConnectionError):
        await implementation.async_resolve_external_data(
            {
                "code": "synthetic-code",
                "state": {"redirect_uri": "https://example.com/auth/external/callback"},
            }
        )
