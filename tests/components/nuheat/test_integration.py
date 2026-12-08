"""Tests for the NuHeat integration."""

from datetime import UTC, datetime
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from chemelex_nuheat import (
    Account,
    HoldUntilStatus,
    NuHeatApiError,
    NuHeatAuthError,
    NuHeatRateLimitError,
    Thermostat,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.application_credentials import (
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.components.nuheat.application_credentials import (
    async_get_auth_implementation,
)
from homeassistant.components.nuheat.climate import NuHeatClimateEntity
from homeassistant.components.nuheat.const import DOMAIN
from homeassistant.components.nuheat.coordinator import NuHeatCoordinator
from homeassistant.config_entries import SOURCE_DHCP, SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_TOKEN
from homeassistant.core import HomeAssistant, State
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    OAuth2TokenRequestReauthError,
    OAuth2TokenRequestTransientError,
)
from homeassistant.helpers.config_entry_oauth2_flow import (
    LocalOAuth2ImplementationWithPkce,
)
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.setup import async_setup_component

from .helpers import FakeOAuthImplementation, complete_oauth_flow, jwt_access_token

ACCOUNT_SUBJECT = "synthetic-account-subject"


def thermostat(
    serial: str = "ABC123",
    *,
    mode: int = 2,
    raw_target_temperature: float | None = 2300,
    hold_until: datetime | None = datetime(2026, 7, 8, 1, tzinfo=UTC),
    hold_until_status: HoldUntilStatus = HoldUntilStatus.VALUE,
    heating: bool = True,
    online: bool = True,
) -> Thermostat:
    """Return a normalized API model for integration tests."""
    return Thermostat(
        serial_number=serial,
        name="Bathroom" if serial == "ABC123" else "Kitchen",
        current_temperature=21.5,
        target_temperature=(
            None
            if raw_target_temperature in (None, 0)
            else float(raw_target_temperature) / 100
        ),
        heating=heating,
        online=online,
        mode=mode,
        raw_target_temperature=raw_target_temperature,
        hold_until=hold_until,
        raw_hold_until=hold_until.isoformat() if hold_until is not None else None,
        hold_until_status=hold_until_status,
    )


def oauth_data(
    access_token: str | None = None, *, subject: str = ACCOUNT_SUBJECT
) -> dict[str, Any]:
    """Return synthetic OAuth config-entry data."""
    return {
        "auth_implementation": "test",
        CONF_TOKEN: {
            CONF_ACCESS_TOKEN: (
                jwt_access_token(subject) if access_token is None else access_token
            )
        },
    }


def oauth_implementation(
    access_token: str | int | None = None,
    *,
    subject: str = ACCOUNT_SUBJECT,
    domain: str = "test",
) -> FakeOAuthImplementation:
    """Return a synthetic implementation with a valid OAuth token response."""
    return FakeOAuthImplementation(
        token={
            CONF_ACCESS_TOKEN: (
                jwt_access_token(subject) if access_token is None else access_token
            ),
            "refresh_token": "synthetic-refresh-token",
            "expires_in": 3600,
        },
        domain=domain,
    )


async def coordinator_with(
    hass: HomeAssistant, *thermostats: Thermostat
) -> tuple[NuHeatCoordinator, AsyncMock, MockConfigEntry]:
    """Return a refreshed coordinator with synthetic thermostats."""
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
    api = AsyncMock()
    api.cooldown_remaining = 0.0
    api.list_thermostats.return_value = list(thermostats)
    coordinator = NuHeatCoordinator(hass, entry, api)
    await coordinator.async_config_entry_first_refresh()
    return coordinator, api, entry


@pytest.mark.asyncio
@pytest.mark.parametrize("client_secret", ["issued-client-secret", ""])
async def test_local_application_credentials_path(
    hass: HomeAssistant, client_secret: str
) -> None:
    """Test local Application Credentials retain PKCE behavior."""
    implementation = await async_get_auth_implementation(
        hass,
        "local-test",
        ClientCredential("issued-client-id", client_secret),
    )
    assert isinstance(implementation, LocalOAuth2ImplementationWithPkce)
    assert implementation.domain == "local-test"
    assert implementation.client_id == "issued-client-id"
    assert implementation.extra_authorize_data["code_challenge_method"] == "S256"
    assert len(implementation.extra_token_resolve_data["code_verifier"]) == 128


async def test_local_credentials_without_cloud(hass: HomeAssistant) -> None:
    """A registered local PKCE client is available while Cloud is unloaded."""
    assert await async_setup_component(hass, "application_credentials", {})
    await async_import_client_credential(
        hass,
        DOMAIN,
        ClientCredential("synthetic-client", "synthetic-secret"),
        auth_domain="local-test",
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert "cloud" not in hass.config.components
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pick_implementation"
    assert result["data_schema"]({"implementation": "local-test"}) == {
        "implementation": "local-test"
    }


async def test_missing_credentials_without_cloud(hass: HomeAssistant) -> None:
    """Use the standard Application Credentials prompt with no OAuth provider."""
    assert await async_setup_component(hass, "application_credentials", {})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "missing_credentials"


@pytest.mark.asyncio
async def test_successful_oauth_setup(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test successful OAuth account setup."""
    aioclient_mock.get(
        "https://api.nam.mynuheat.com/api/v2/Account",
        json={"userName": "Owner@Example.com"},
    )
    aioclient_mock.get("https://api.nam.mynuheat.com/api/v2/Thermostat", json=[])
    implementation = oauth_implementation()
    with patch(
        "homeassistant.components.nuheat.async_get_config_entry_implementation",
        return_value=implementation,
    ):
        result = await complete_oauth_flow(hass, hass_client_no_auth, implementation)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Owner@Example.com"
    assert result["data"]["auth_implementation"] == "test"
    assert result["data"][CONF_TOKEN][CONF_ACCESS_TOKEN] == jwt_access_token()
    assert result["result"].unique_id == ACCOUNT_SUBJECT
    for _, _, _, headers in aioclient_mock.mock_calls[:2]:
        assert headers["Authorization"] == f"Bearer {jwt_access_token()}"


@pytest.mark.asyncio
async def test_duplicate_account_is_prevented(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test duplicate OAuth subjects cannot create another entry."""
    entry = MockConfigEntry(domain=DOMAIN, data=oauth_data(), unique_id=ACCOUNT_SUBJECT)
    entry.add_to_hass(hass)
    with (
        patch("homeassistant.components.nuheat.config_flow.async_get_clientsession"),
        patch(
            "homeassistant.components.nuheat.config_flow.NuHeatClient.get_account",
            AsyncMock(return_value=Account("Owner@Example.com")),
        ),
        patch(
            "homeassistant.components.nuheat.config_flow.NuHeatClient.list_thermostats",
            AsyncMock(return_value=[thermostat()]),
        ),
    ):
        result = await complete_oauth_flow(
            hass, hass_client_no_auth, oauth_implementation()
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_entries(DOMAIN) == [entry]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (NuHeatAuthError("rejected"), "invalid_auth"),
        (NuHeatApiError("down"), "cannot_connect"),
        (NuHeatRateLimitError(60), "rate_limited"),
    ],
)
async def test_account_lookup_failures(
    hass: HomeAssistant,
    error: Exception,
    reason: str,
    caplog: pytest.LogCaptureFixture,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test account lookup failures are translated without token logging."""
    secret = jwt_access_token(ACCOUNT_SUBJECT, marker="must-not-be-logged")
    with (
        patch("homeassistant.components.nuheat.config_flow.async_get_clientsession"),
        patch(
            "homeassistant.components.nuheat.config_flow.NuHeatClient.get_account",
            AsyncMock(side_effect=error),
        ),
    ):
        result = await complete_oauth_flow(
            hass, hass_client_no_auth, oauth_implementation(secret)
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert hass.config_entries.async_entries(DOMAIN) == []
    assert secret not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "implementation_domain",
    ["test", "alternate"],
)
async def test_successful_reauthentication(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    implementation_domain: str,
) -> None:
    """Reauth can use the stored implementation or an available replacement."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=oauth_data(subject=ACCOUNT_SUBJECT),
        unique_id=ACCOUNT_SUBJECT,
        title="Owner@Example.com",
        version=2,
    )
    entry.add_to_hass(hass)
    with (
        patch("homeassistant.components.nuheat.config_flow.async_get_clientsession"),
        patch(
            "homeassistant.components.nuheat.config_flow.NuHeatClient.get_account",
            AsyncMock(return_value=Account("Renamed@Example.com")),
        ),
        patch(
            "homeassistant.components.nuheat.config_flow.NuHeatClient.list_thermostats",
            AsyncMock(return_value=[thermostat()]),
        ),
    ):
        result = await complete_oauth_flow(
            hass,
            hass_client_no_auth,
            oauth_implementation(subject=ACCOUNT_SUBJECT, domain=implementation_domain),
            entry=entry,
            confirmation_step="reauth_confirm",
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data["auth_implementation"] == implementation_domain
    assert entry.data[CONF_TOKEN][CONF_ACCESS_TOKEN] == jwt_access_token(
        ACCOUNT_SUBJECT
    )
    assert entry.title == "Renamed@Example.com"
    assert entry.unique_id == ACCOUNT_SUBJECT
    assert entry.version == 2


@pytest.mark.asyncio
async def test_reauthentication_rejects_wrong_account(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test reauthentication rejects a different OAuth subject."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=oauth_data(subject=ACCOUNT_SUBJECT),
        unique_id=ACCOUNT_SUBJECT,
    )
    entry.add_to_hass(hass)
    with (
        patch("homeassistant.components.nuheat.config_flow.async_get_clientsession"),
        patch(
            "homeassistant.components.nuheat.config_flow.NuHeatClient.get_account",
            AsyncMock(return_value=Account("Owner@Example.com")),
        ),
        patch(
            "homeassistant.components.nuheat.config_flow.NuHeatClient.list_thermostats",
            AsyncMock(return_value=[thermostat()]),
        ),
    ):
        result = await complete_oauth_flow(
            hass,
            hass_client_no_auth,
            oauth_implementation(subject="different-synthetic-subject"),
            entry=entry,
            confirmation_step="reauth_confirm",
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_account_mismatch"
    assert entry.data == oauth_data(subject=ACCOUNT_SUBJECT)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "access_token",
    [
        "synthetic-invalid-oauth-token",
        jwt_access_token(None),
        jwt_access_token(""),
        jwt_access_token("   "),
        pytest.param(123456789987, id="non-string-access-token"),
    ],
)
async def test_missing_or_malformed_subject_aborts_without_api_calls(
    hass: HomeAssistant,
    access_token: str | int,
    caplog: pytest.LogCaptureFixture,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Invalid token identity cannot create or mutate an account entry."""
    get_account = AsyncMock()
    list_thermostats = AsyncMock()
    with (
        patch("homeassistant.components.nuheat.config_flow.async_get_clientsession"),
        patch(
            "homeassistant.components.nuheat.config_flow.NuHeatClient.get_account",
            get_account,
        ),
        patch(
            "homeassistant.components.nuheat.config_flow.NuHeatClient.list_thermostats",
            list_thermostats,
        ),
    ):
        result = await complete_oauth_flow(
            hass, hass_client_no_auth, oauth_implementation(access_token)
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "invalid_account_identity"
    get_account.assert_not_awaited()
    list_thermostats.assert_not_awaited()
    assert str(access_token) not in caplog.text
    assert hass.config_entries.async_entries(DOMAIN) == []


async def add_entity_state(
    hass: HomeAssistant, entity: NuHeatClimateEntity, entity_id: str
) -> State:
    """Add an entity and return its Home Assistant state."""
    entity.hass = hass
    entity.entity_id = entity_id
    await entity.async_added_to_hass()
    entity.async_write_ha_state()
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    return state


@pytest.mark.asyncio
async def test_refresh_token_rotation_is_stored(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test rotated refresh tokens are persisted in the config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "auth_implementation": "test",
            CONF_TOKEN: {
                "access_token": "expired-access",
                "refresh_token": "old-refresh",
                "expires_at": time.time() - 60,
                "expires_in": 0,
            },
        },
        unique_id=ACCOUNT_SUBJECT,
        version=2,
    )
    entry.add_to_hass(hass)
    aioclient_mock.get("https://api.nam.mynuheat.com/api/v2/Thermostat", json=[])
    with (
        patch(
            "homeassistant.components.nuheat.async_get_config_entry_implementation",
            AsyncMock(return_value=FakeOAuthImplementation()),
        ),
        patch.object(hass.config_entries, "async_forward_entry_setups", AsyncMock()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id) is True
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_TOKEN]["access_token"] == "rotated-access"
    assert entry.data[CONF_TOKEN]["refresh_token"] == "rotated-refresh"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            OAuth2TokenRequestReauthError(domain=DOMAIN, request_info=MagicMock()),
            ConfigEntryAuthFailed,
        ),
        (
            OAuth2TokenRequestTransientError(domain=DOMAIN, request_info=MagicMock()),
            ConfigEntryNotReady,
        ),
    ],
)
async def test_rejected_and_transient_refresh_tokens(
    hass: HomeAssistant, error: Exception, expected: type[Exception]
) -> None:
    """Test token refresh failures map to setup exceptions."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=oauth_data(),
        unique_id=ACCOUNT_SUBJECT,
        version=2,
    )
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.nuheat.async_get_config_entry_implementation",
            AsyncMock(return_value=FakeOAuthImplementation()),
        ),
        patch(
            "homeassistant.components.nuheat.OAuth2Session.async_ensure_token_valid",
            AsyncMock(side_effect=error),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id) is False

    assert entry.state is (
        ConfigEntryState.SETUP_ERROR
        if expected is ConfigEntryAuthFailed
        else ConfigEntryState.SETUP_RETRY
    )


async def test_dhcp_discovery(hass: HomeAssistant) -> None:
    """DHCP opens the translated OAuth discovery confirmation."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(
            ip="192.0.2.1", hostname="nuheat", macaddress="002338000001"
        ),
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "oauth_discovery"
