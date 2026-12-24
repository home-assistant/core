"""Tests for the NuHeat integration."""

import base64
from collections.abc import Callable
from copy import deepcopy
import hashlib
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlparse

from chemelex_nuheat import (
    Account,
    NuHeatApiError,
    NuHeatAuthError,
    NuHeatDataError,
    NuHeatPermissionError,
    NuHeatRateLimitError,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.application_credentials import (
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN, HVACMode
from homeassistant.components.nuheat.application_credentials import (
    AUTHORIZE_URL,
    TOKEN_URL,
)
from homeassistant.components.nuheat.const import CONF_SERIAL_NUMBER, DOMAIN
from homeassistant.config_entries import (
    SOURCE_DHCP,
    SOURCE_USER,
    ConfigEntryDisabler,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import (
    CONF_ACCESS_TOKEN,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.setup import async_setup_component

from .helpers import (
    ACCOUNT_SUBJECT,
    advance,
    complete_oauth_flow,
    create_customized_registry_records,
    jwt_access_token,
    oauth_data,
    thermostat,
)


@pytest.fixture
async def flow_credentials(hass: HomeAssistant, request: pytest.FixtureRequest) -> str:
    """Register a local implementation under the requested provider ID."""
    provider = getattr(request, "param", "test")
    assert await async_setup_component(hass, "application_credentials", {})
    await async_import_client_credential(
        hass,
        DOMAIN,
        ClientCredential("synthetic-client", "synthetic-secret"),
        auth_domain=provider,
    )
    return provider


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


@pytest.mark.usefixtures("current_request_with_host", "flow_credentials")
async def test_successful_oauth_setup(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_nuheat_client: AsyncMock,
    mock_setup_entry: AsyncMock,
) -> None:
    """Create an account entry without setting up the platform."""
    step = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await complete_oauth_flow(
        hass, hass_client_no_auth, aioclient_mock, step, oauth_data()[CONF_TOKEN]
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Owner@Example.com"
    expected_data = oauth_data()
    expected_data[CONF_TOKEN]["expires_at"] = pytest.approx(time.time() + 3600)
    assert result["data"] == expected_data
    assert result["result"].unique_id == ACCOUNT_SUBJECT
    await hass.async_block_till_done()
    mock_setup_entry.assert_awaited_once()


@pytest.mark.usefixtures("current_request_with_host", "flow_credentials")
async def test_duplicate_account_is_prevented(
    mock_nuheat_client: AsyncMock,
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test duplicate OAuth subjects cannot create another entry."""
    entry = MockConfigEntry(domain=DOMAIN, data=oauth_data(), unique_id=ACCOUNT_SUBJECT)
    entry.add_to_hass(hass)
    step = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await complete_oauth_flow(
        hass, hass_client_no_auth, aioclient_mock, step, oauth_data()[CONF_TOKEN]
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_entries(DOMAIN) == [entry]


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (NuHeatAuthError("rejected"), "invalid_auth"),
        (NuHeatApiError("down"), "cannot_connect"),
        (NuHeatRateLimitError(60), "rate_limited"),
    ],
    ids=["auth", "api", "rate-limit"],
)
@pytest.mark.usefixtures("current_request_with_host", "flow_credentials")
async def test_account_lookup_failures(
    mock_nuheat_client: AsyncMock,
    hass: HomeAssistant,
    error: Exception,
    reason: str,
    caplog: pytest.LogCaptureFixture,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test account lookup failures are translated without token logging."""
    secret = jwt_access_token(ACCOUNT_SUBJECT, marker="must-not-be-logged")
    mock_nuheat_client.get_account.side_effect = error
    step = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await complete_oauth_flow(
        hass, hass_client_no_auth, aioclient_mock, step, oauth_data(secret)[CONF_TOKEN]
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert hass.config_entries.async_entries(DOMAIN) == []
    assert secret not in caplog.text


@pytest.mark.parametrize(
    "flow_credentials",
    ["test", "alternate"],
    indirect=True,
)
@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.usefixtures("current_request_with_host")
async def test_successful_reauthentication(
    mock_nuheat_client: AsyncMock,
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    flow_credentials: str,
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
    mock_nuheat_client.get_account.return_value = Account("Renamed@Example.com")
    confirm = await entry.start_reauth_flow(hass)
    assert confirm["step_id"] == "reauth_confirm"
    step = await hass.config_entries.flow.async_configure(confirm["flow_id"], {})
    result = await complete_oauth_flow(
        hass, hass_client_no_auth, aioclient_mock, step, oauth_data()[CONF_TOKEN]
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data["auth_implementation"] == flow_credentials
    assert entry.data[CONF_TOKEN][CONF_ACCESS_TOKEN] == jwt_access_token(
        ACCOUNT_SUBJECT
    )
    assert entry.title == "Owner@Example.com"
    assert entry.unique_id == ACCOUNT_SUBJECT
    assert entry.version == 2


@pytest.mark.usefixtures("current_request_with_host", "flow_credentials")
async def test_reauthentication_rejects_wrong_account(
    mock_nuheat_client: AsyncMock,
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test reauthentication rejects a different OAuth subject."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=oauth_data(subject=ACCOUNT_SUBJECT),
        unique_id=ACCOUNT_SUBJECT,
    )
    entry.add_to_hass(hass)
    confirm = await entry.start_reauth_flow(hass)
    assert confirm["step_id"] == "reauth_confirm"
    step = await hass.config_entries.flow.async_configure(confirm["flow_id"], {})
    result = await complete_oauth_flow(
        hass,
        hass_client_no_auth,
        aioclient_mock,
        step,
        oauth_data(subject="different-synthetic-subject")[CONF_TOKEN],
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_account_mismatch"
    assert entry.data == oauth_data(subject=ACCOUNT_SUBJECT)


@pytest.mark.parametrize(
    "access_token",
    [
        "synthetic-invalid-oauth-token",
        jwt_access_token(None),
        jwt_access_token(""),
        jwt_access_token("   "),
        123456789987,
    ],
    ids=["malformed", "missing", "empty", "whitespace", "non-string"],
)
@pytest.mark.usefixtures("current_request_with_host", "flow_credentials")
async def test_missing_or_malformed_subject_aborts_without_api_calls(
    mock_nuheat_client: AsyncMock,
    hass: HomeAssistant,
    access_token: str | int,
    caplog: pytest.LogCaptureFixture,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Invalid token identity cannot create or mutate an account entry."""
    step = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await complete_oauth_flow(
        hass,
        hass_client_no_auth,
        aioclient_mock,
        step,
        oauth_data(access_token)[CONF_TOKEN],
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "invalid_account_identity"
    mock_nuheat_client.get_account.assert_not_awaited()
    mock_nuheat_client.list_thermostats.assert_not_awaited()
    assert str(access_token) not in caplog.text
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_dhcp_discovery(hass: HomeAssistant) -> None:
    """DHCP opens the translated OAuth discovery confirmation."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(
            ip="192.0.2.1", hostname=DOMAIN, macaddress="002338000001"
        ),
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "oauth_discovery"


def add_legacy_entry(hass: HomeAssistant, serial: str) -> MockConfigEntry:
    """Add a thermostat entry awaiting OAuth reconnection."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=serial,
        title=serial,
        data={CONF_SERIAL_NUMBER: serial},
        version=2,
    )
    entry.add_to_hass(hass)
    return entry


async def authorize_account(
    mock_nuheat_client: AsyncMock,
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
    serials: tuple[str, ...],
    *,
    access_token: str | None = None,
) -> ConfigFlowResult:
    """Continue the migration flow started during config entry setup."""
    await hass.async_block_till_done()
    (flow,) = (
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"].get("entry_id") == entry.entry_id
    )
    assert flow["step_id"] == "migration_confirm"
    mock_nuheat_client.get_account.return_value = Account("owner@example.com")
    mock_nuheat_client.list_thermostats.return_value = [
        thermostat(serial) for serial in serials
    ]
    step = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    result = await complete_oauth_flow(
        hass,
        hass_client_no_auth,
        aioclient_mock,
        step,
        oauth_data(access_token)[CONF_TOKEN],
    )
    await hass.async_block_till_done()
    return result


@pytest.mark.usefixtures("current_request_with_host", "flow_credentials")
async def test_add_account_with_matching_legacy_entry_requires_reconnect(
    mock_nuheat_client: AsyncMock,
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Direct account setup to reconnect before it can replace the legacy device."""
    serial = "ABC123"
    entry = add_legacy_entry(hass, serial)
    entity, device_id = create_customized_registry_records(hass, entry, serial)
    device = device_registry.async_get(device_id)

    mock_nuheat_client.list_thermostats.return_value = [thermostat(serial)]
    step = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await complete_oauth_flow(
        hass, hass_client_no_auth, aioclient_mock, step, oauth_data()[CONF_TOKEN]
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconnect_legacy"
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entity_registry.async_get(entity.entity_id) == entity
    assert device_registry.async_get(device_id) == device


@pytest.mark.usefixtures("current_request_with_host", "flow_credentials")
async def test_reconnect_disabled_legacy_target(
    mock_nuheat_client: AsyncMock,
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """A disabled destination aborts before credentials or registries are changed."""
    entry = add_legacy_entry(hass, "ABC123")
    sibling = add_legacy_entry(hass, "XYZ789")
    await hass.config_entries.async_set_disabled_by(
        entry.entry_id, ConfigEntryDisabler.USER
    )
    confirm = await entry.start_reauth_flow(hass)
    assert confirm["step_id"] == "migration_confirm"
    entity, device_id = create_customized_registry_records(hass, sibling, "XYZ789")
    device = device_registry.async_get(device_id)
    entries = list(hass.config_entries.async_entries(DOMAIN))
    data = dict(entry.data)
    mock_nuheat_client.list_thermostats.return_value = [
        thermostat("ABC123"),
        thermostat("XYZ789"),
    ]
    step = await hass.config_entries.flow.async_configure(confirm["flow_id"], {})
    result = await complete_oauth_flow(
        hass, hass_client_no_auth, aioclient_mock, step, oauth_data()[CONF_TOKEN]
    )
    assert result["reason"] == "reconnect_disabled"
    assert hass.config_entries.async_entries(DOMAIN) == entries
    assert dict(entry.data) == data
    assert entity_registry.async_get(entity.entity_id) == entity
    assert device_registry.async_get(device_id) == device


@pytest.mark.usefixtures("current_request_with_host", "flow_credentials")
async def test_reconnect_disabled_account_target(
    mock_nuheat_client: AsyncMock,
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """A disabled destination aborts before credentials or registries are changed."""
    entry = add_legacy_entry(hass, "ABC123")
    sibling = add_legacy_entry(hass, "XYZ789")
    target = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=ACCOUNT_SUBJECT,
        data=oauth_data(),
        disabled_by=ConfigEntryDisabler.USER,
    )
    target.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    (confirm,) = (
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"].get("entry_id") == entry.entry_id
    )
    assert confirm["step_id"] == "migration_confirm"
    entity, device_id = create_customized_registry_records(hass, sibling, "XYZ789")
    device = device_registry.async_get(device_id)
    entries = list(hass.config_entries.async_entries(DOMAIN))
    data = dict(target.data)
    mock_nuheat_client.list_thermostats.return_value = [
        thermostat("ABC123"),
        thermostat("XYZ789"),
    ]
    step = await hass.config_entries.flow.async_configure(confirm["flow_id"], {})
    result = await complete_oauth_flow(
        hass, hass_client_no_auth, aioclient_mock, step, oauth_data()[CONF_TOKEN]
    )
    assert result["reason"] == "reconnect_disabled"
    assert hass.config_entries.async_entries(DOMAIN) == entries
    assert dict(target.data) == data
    assert entity_registry.async_get(entity.entity_id) == entity
    assert device_registry.async_get(device_id) == device


@pytest.mark.parametrize(
    "serials",
    [
        pytest.param(("ABC123",), id="single"),
        pytest.param(("ABC123", "XYZ789", "LMN456"), id="several"),
    ],
)
@pytest.mark.usefixtures("current_request_with_host", "flow_credentials")
async def test_reconnect_legacy_thermostats(
    mock_nuheat_client: AsyncMock,
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    serials: tuple[str, ...],
) -> None:
    """Keep registry identities and consolidate only matching thermostat entries."""
    entries = [add_legacy_entry(hass, serial) for serial in serials]
    records = [
        create_customized_registry_records(hass, entry, serial)
        for entry, serial in zip(entries, serials, strict=True)
    ]
    unrelated = add_legacy_entry(hass, "OTHER")
    target = entries[0]

    assert not await hass.config_entries.async_setup(target.entry_id)
    result = await authorize_account(
        mock_nuheat_client, hass, hass_client_no_auth, aioclient_mock, target, serials
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert set(hass.config_entries.async_entries(DOMAIN)) == {target, unrelated}
    assert target.state is ConfigEntryState.LOADED
    assert target.unique_id == ACCOUNT_SUBJECT
    assert target.data[CONF_TOKEN][CONF_ACCESS_TOKEN] == jwt_access_token(
        ACCOUNT_SUBJECT
    )
    assert CONF_SERIAL_NUMBER not in target.data
    for entity, device_id in records:
        moved_entity = entity_registry.async_get(entity.entity_id)
        assert moved_entity is not None
        assert moved_entity.id == entity.id
        assert moved_entity.config_entry_id == target.entry_id
        assert moved_entity.device_id == device_id
        assert moved_entity.name == entity.name
        assert moved_entity.icon == entity.icon
        assert moved_entity.labels == entity.labels
        assert moved_entity.area_id == entity.area_id
        assert moved_entity.disabled_by == entity.disabled_by
        device = device_registry.async_get(device_id)
        assert device is not None
        assert device.config_entry_id == target.entry_id
        assert device.name_by_user == f"Custom device {entity.unique_id}"


@pytest.mark.usefixtures("current_request_with_host", "flow_credentials")
async def test_reconnect_preserves_disabled_v1_sibling(
    mock_nuheat_client: AsyncMock,
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
) -> None:
    """Consolidate a disabled v1 sibling without re-enabling its thermostat."""
    entry = add_legacy_entry(hass, "ABC123")
    serial = "XYZ789"
    password = "obsolete-sibling-password"
    sibling = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        unique_id=serial,
        disabled_by=ConfigEntryDisabler.USER,
        data={
            CONF_SERIAL_NUMBER: serial,
            CONF_USERNAME: "owner@example.com",
            CONF_PASSWORD: password,
        },
    )
    await hass.config_entries.async_add(sibling)
    await advance(hass, freezer, 2)
    stored_sibling = next(
        stored
        for stored in hass_storage["core.config_entries"]["data"]["entries"]
        if stored["entry_id"] == sibling.entry_id
    )
    assert stored_sibling["data"][CONF_PASSWORD] == password
    device = device_registry.async_get_or_create(
        config_entry_id=sibling.entry_id, identifiers={(DOMAIN, serial)}
    )
    entity = entity_registry.async_get_or_create(
        CLIMATE_DOMAIN, DOMAIN, serial, config_entry=sibling, device_id=device.id
    )
    standalone = entity_registry.async_get_or_create(
        CLIMATE_DOMAIN, DOMAIN, "standalone", config_entry=sibling
    )
    assert standalone.disabled_by is er.RegistryEntryDisabler.CONFIG_ENTRY
    assert device.disabled_by is dr.DeviceEntryDisabler.CONFIG_ENTRY
    assert entity.disabled_by is er.RegistryEntryDisabler.CONFIG_ENTRY

    assert entry.state is ConfigEntryState.SETUP_ERROR
    result = await authorize_account(
        mock_nuheat_client,
        hass,
        hass_client_no_auth,
        aioclient_mock,
        entry,
        ("ABC123", serial),
    )

    assert result["reason"] == "reauth_successful"
    moved_standalone = entity_registry.async_get(standalone.entity_id)
    assert moved_standalone.config_entry_id == entry.entry_id
    assert moved_standalone.device_id is None
    assert moved_standalone.disabled_by is er.RegistryEntryDisabler.USER
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    migrated_device = device_registry.async_get(device.id)
    assert migrated_device is not None
    assert migrated_device.config_entry_id == entry.entry_id
    assert migrated_device.disabled_by is dr.DeviceEntryDisabler.USER
    migrated_entity = entity_registry.async_get(entity.entity_id)
    assert migrated_entity is not None
    assert migrated_entity.id == entity.id
    assert migrated_entity.device_id == device.id
    assert migrated_entity.config_entry_id == entry.entry_id
    assert migrated_entity.disabled_by is er.RegistryEntryDisabler.DEVICE

    await advance(hass, freezer, 2)
    stored_entries = hass_storage["core.config_entries"]["data"]["entries"]
    assert [stored["entry_id"] for stored in stored_entries] == [entry.entry_id]
    assert CONF_PASSWORD not in stored_entries[0]["data"]


@pytest.mark.usefixtures("current_request_with_host", "flow_credentials")
async def test_reconnect_rejects_account_without_thermostat(
    mock_nuheat_client: AsyncMock,
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Leave registry ownership and entries intact when the serial is absent."""
    entry = add_legacy_entry(hass, "ABC123")
    other_entry = add_legacy_entry(hass, "XYZ789")
    entity, device_id = create_customized_registry_records(hass, entry, "ABC123")
    device = device_registry.async_get(device_id)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    result = await authorize_account(
        mock_nuheat_client,
        hass,
        hass_client_no_auth,
        aioclient_mock,
        entry,
        ("XYZ789",),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "migration_account_mismatch"
    assert hass.config_entries.async_entries(DOMAIN) == [entry, other_entry]
    assert entry.data == {CONF_SERIAL_NUMBER: "ABC123"}
    assert entity_registry.async_get(entity.entity_id) == entity
    assert device_registry.async_get(device_id) == device


@pytest.mark.usefixtures("current_request_with_host", "flow_credentials")
async def test_reconnect_into_existing_account(
    mock_nuheat_client: AsyncMock,
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Reuse the existing OAuth entry and remove the redundant reauth entry."""
    data = oauth_data()
    data[CONF_TOKEN]["expires_at"] = time.time() + 3600
    target = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=ACCOUNT_SUBJECT,
        data=data,
        title="Custom account",
    )
    target.add_to_hass(hass)
    entry = add_legacy_entry(hass, "ABC123")
    entity, device_id = create_customized_registry_records(hass, entry, "ABC123")

    mock_nuheat_client.list_thermostats.return_value = [thermostat("EXISTING")]
    assert await hass.config_entries.async_setup(target.entry_id)
    assert target.state is ConfigEntryState.LOADED
    result = await authorize_account(
        mock_nuheat_client,
        hass,
        hass_client_no_auth,
        aioclient_mock,
        entry,
        ("ABC123", "EXISTING"),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert hass.config_entries.async_entries(DOMAIN) == [target]
    assert target.title == "Custom account"
    assert target.state is ConfigEntryState.LOADED
    assert target.data[CONF_TOKEN]["refresh_token"] == "synthetic-refresh-token"
    moved_entity = entity_registry.async_get(entity.entity_id)
    assert moved_entity is not None
    assert moved_entity.id == entity.id
    assert moved_entity.config_entry_id == target.entry_id
    device = device_registry.async_get(device_id)
    assert device is not None
    assert device.config_entry_id == target.entry_id


def add_identifier_conflict(
    device_registry: dr.DeviceRegistry, owner: MockConfigEntry, device_id: str
) -> None:
    """Register the migrating thermostat's identifier on another entry."""
    device_registry.async_get_or_create(
        config_entry_id=owner.entry_id, identifiers={(DOMAIN, "ABC123")}
    )


def add_connection_conflict(
    device_registry: dr.DeviceRegistry, owner: MockConfigEntry, device_id: str
) -> None:
    """Register the migrating thermostat's connection on another entry."""
    connection = (dr.CONNECTION_NETWORK_MAC, "02:00:00:00:00:01")
    device_registry.async_update_device(device_id, new_connections={connection})
    device_registry.async_get_or_create(
        config_entry_id=owner.entry_id, connections={connection}
    )


def add_child_conflict(
    device_registry: dr.DeviceRegistry, owner: MockConfigEntry, device_id: str
) -> None:
    """Register the migrating thermostat's identifier as a child device."""
    parent = device_registry.async_get_or_create(
        config_entry_id=owner.entry_id, identifiers={(DOMAIN, "PARENT")}
    )
    device_registry.async_get_or_create_child(
        config_entry_id=owner.entry_id,
        parent_device_id=parent.id,
        identifiers={(DOMAIN, "ABC123")},
    )


@pytest.mark.parametrize(
    ("owner_serial", "add_conflict"),
    [
        pytest.param(ACCOUNT_SUBJECT, add_identifier_conflict, id="account-identifier"),
        pytest.param("XYZ789", add_identifier_conflict, id="legacy-identifier"),
        pytest.param(ACCOUNT_SUBJECT, add_connection_conflict, id="connection"),
        pytest.param(ACCOUNT_SUBJECT, add_child_conflict, id="child-identifier"),
    ],
)
@pytest.mark.usefixtures("current_request_with_host", "flow_credentials")
async def test_reconnect_device_conflict_preserves_all_entries(
    mock_nuheat_client: AsyncMock,
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    owner_serial: str,
    add_conflict: Callable[[dr.DeviceRegistry, MockConfigEntry, str], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Abort before transferring any thermostat if a later device would collide."""
    data = oauth_data()
    data[CONF_TOKEN]["expires_at"] = time.time() + 3600
    target = MockConfigEntry(
        domain=DOMAIN, version=2, unique_id=ACCOUNT_SUBJECT, data=data
    )
    target.add_to_hass(hass)
    sibling = add_legacy_entry(hass, "XYZ789")
    legacy = add_legacy_entry(hass, "ABC123")
    sibling_entity, _ = create_customized_registry_records(hass, sibling, "XYZ789")
    entity, device_id = create_customized_registry_records(hass, legacy, "ABC123")
    owner = next(
        candidate
        for candidate in (target, sibling)
        if candidate.unique_id == owner_serial
    )
    add_conflict(device_registry, owner, device_id)
    original_devices = {device.id: device for device in device_registry.devices}
    original_child = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "ABC123"), owner.entry_id
    )

    mock_nuheat_client.list_thermostats.return_value = [thermostat("EXISTING")]
    assert await hass.config_entries.async_setup(target.entry_id)
    assert target.state is ConfigEntryState.LOADED
    result = await authorize_account(
        mock_nuheat_client,
        hass,
        hass_client_no_auth,
        aioclient_mock,
        legacy,
        ("ABC123", "XYZ789", "EXISTING"),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "migration_device_conflict"
    assert "NuHeat reconnection stopped because device records conflict" in caplog.text
    assert set(hass.config_entries.async_entries(DOMAIN)) == {target, sibling, legacy}
    assert target.data == data
    assert sibling.data == {CONF_SERIAL_NUMBER: "XYZ789"}
    assert legacy.data == {CONF_SERIAL_NUMBER: "ABC123"}
    assert entity_registry.async_get(entity.entity_id) == entity
    assert entity_registry.async_get(sibling_entity.entity_id) == sibling_entity
    assert {
        key: device_registry.async_get(key) for key in original_devices
    } == original_devices
    assert (
        device_registry.async_get_child_device_by_identifier(
            (DOMAIN, "ABC123"), owner.entry_id
        )
        is original_child
    )


@pytest.mark.usefixtures(
    "current_request_with_host", "mock_setup_entry", "mock_nuheat_client"
)
async def test_oauth_authorization_and_token_exchange(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_nuheat_client_class: MagicMock,
) -> None:
    """Exercise the real scope, S256 PKCE and token exchange."""
    assert await async_setup_component(hass, "application_credentials", {})
    await async_import_client_credential(
        hass, DOMAIN, ClientCredential("synthetic-client", "synthetic-secret")
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    query = parse_qs(urlparse(result["url"]).query)
    challenge = query["code_challenge"][0]
    state = query["state"][0]
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    assert result["url"] == (
        f"{AUTHORIZE_URL}?response_type=code&client_id=synthetic-client"
        "&redirect_uri=https://example.com/auth/external/callback"
        f"&state={state}&code_challenge={challenge}&code_challenge_method=S256"
        "&scope=openid+openapi+offline_access"
    )
    client = await hass_client_no_auth()
    response = await client.get(
        f"/auth/external/callback?code=synthetic-code&state={state}"
    )
    assert response.status == 200
    access_token = jwt_access_token()
    aioclient_mock.post(
        TOKEN_URL,
        json={
            "access_token": access_token,
            "refresh_token": "synthetic-refresh",
            "expires_in": 3600,
            "token_type": "Bearer",
        },
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    _, token_callback = mock_nuheat_client_class.call_args.args
    assert await token_callback(False) == access_token
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == ACCOUNT_SUBJECT
    verifier = aioclient_mock.mock_calls[0][2]["code_verifier"]
    assert challenge == base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()
    ).decode().rstrip("=")
    assert aioclient_mock.mock_calls[0][2] == {
        "grant_type": "authorization_code",
        "code": "synthetic-code",
        "redirect_uri": "https://example.com/auth/external/callback",
        "code_verifier": verifier,
        "client_id": "synthetic-client",
        "client_secret": "synthetic-secret",
    }


@pytest.mark.parametrize("flow_credentials", ["community", "custom"], indirect=True)
@pytest.mark.usefixtures("current_request_with_host")
async def test_permission_failure_during_reauth_keeps_entry_and_registries(
    mock_nuheat_client: AsyncMock,
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    flow_credentials: str,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Permission failure during reauth keeps entry and registries."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=ACCOUNT_SUBJECT,
        data={**oauth_data(), "auth_implementation": flow_credentials},
        options={"synthetic": "kept"},
    )
    entry.add_to_hass(hass)
    create_customized_registry_records(hass, entry, "ABC123")
    entities = dict(entity_registry.entities)
    devices = deepcopy(list(device_registry.devices))
    original = deepcopy(dict(entry.data))
    mock_nuheat_client.get_account.side_effect = NuHeatPermissionError(
        "synthetic", status=403
    )
    confirm = await entry.start_reauth_flow(hass)
    assert confirm["step_id"] == "reauth_confirm"
    step = await hass.config_entries.flow.async_configure(confirm["flow_id"], {})
    result = await complete_oauth_flow(
        hass, hass_client_no_auth, aioclient_mock, step, oauth_data()[CONF_TOKEN]
    )
    assert result["reason"] == "permission_denied"
    assert dict(entry.data) == original and entry.options == {"synthetic": "kept"}
    assert list(hass.config_entries.async_entries(DOMAIN)) == [entry]
    assert dict(entity_registry.entities) == entities
    assert list(device_registry.devices) == devices


@pytest.mark.parametrize("method", ["get_account", "list_thermostats"])
@pytest.mark.parametrize(
    ("error", "reason"),
    [
        pytest.param(NuHeatDataError("invalid"), "cannot_connect", id="data"),
        pytest.param(NuHeatApiError("down"), "cannot_connect", id="api"),
        pytest.param(
            NuHeatPermissionError("denied"), "permission_denied", id="permission"
        ),
    ],
)
@pytest.mark.usefixtures("current_request_with_host", "flow_credentials")
async def test_legacy_reconnect_failures_preserve_registries(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    method: str,
    error: Exception,
    reason: str,
) -> None:
    """Failed account reads leave all legacy data and registry ownership intact."""
    entry = add_legacy_entry(hass, "ABC123")
    entity, device_id = create_customized_registry_records(hass, entry, "ABC123")
    device = device_registry.async_get(device_id)
    getattr(mock_nuheat_client, method).side_effect = error
    assert not await hass.config_entries.async_setup(entry.entry_id)
    result = await authorize_account(
        mock_nuheat_client,
        hass,
        hass_client_no_auth,
        aioclient_mock,
        entry,
        ("ABC123",),
    )
    assert result["reason"] == reason
    assert entry.data == {CONF_SERIAL_NUMBER: "ABC123"}
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entity_registry.async_get(entity.entity_id) == entity
    assert device_registry.async_get(device_id) == device


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.usefixtures("current_request_with_host", "flow_credentials")
async def test_account_title_fallback(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """An account without a username uses the integration name."""
    mock_nuheat_client.get_account.return_value = Account(None)
    step = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await complete_oauth_flow(
        hass, hass_client_no_auth, aioclient_mock, step, oauth_data()[CONF_TOKEN]
    )
    assert result["title"] == "NuHeat"


@pytest.mark.usefixtures("current_request_with_host", "flow_credentials")
async def test_reconnect_uses_server_serial(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Migration matches the original server identity rather than typed input."""
    entry = add_legacy_entry(hass, "ABC123")
    hass.config_entries.async_update_entry(entry, data={CONF_SERIAL_NUMBER: " ABC123 "})
    assert not await hass.config_entries.async_setup(entry.entry_id)
    result = await authorize_account(
        mock_nuheat_client,
        hass,
        hass_client_no_auth,
        aioclient_mock,
        entry,
        ("ABC123",),
    )
    assert result["reason"] == "reauth_successful"
    assert entry.unique_id == ACCOUNT_SUBJECT
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


@pytest.mark.usefixtures("current_request_with_host", "flow_credentials")
async def test_reconnect_preserves_enabled_entity(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """An enabled migrated entity retains its ID and loads without duplicates."""
    entry = add_legacy_entry(hass, "ABC123")
    entity, device_id = create_customized_registry_records(hass, entry, "ABC123")
    entity_registry.async_update_entity(entity.entity_id, disabled_by=None)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    result = await authorize_account(
        mock_nuheat_client,
        hass,
        hass_client_no_auth,
        aioclient_mock,
        entry,
        ("ABC123",),
    )
    assert result["reason"] == "reauth_successful"
    assert hass.states.get(entity.entity_id).state == HVACMode.HEAT
    migrated = entity_registry.async_get(entity.entity_id)
    assert migrated.id == entity.id
    assert migrated.icon == entity.icon
    assert migrated.labels == entity.labels
    assert migrated.device_id == device_id
    assert len(er.async_entries_for_config_entry(entity_registry, entry.entry_id)) == 1
    assert len(dr.async_entries_for_config_entry(device_registry, entry.entry_id)) == 1


@pytest.mark.usefixtures("current_request_with_host", "flow_credentials")
async def test_invalid_identity_preserves_legacy_entry(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Invalid OAuth identity cannot alter a legacy entry or its registries."""
    entry = add_legacy_entry(hass, "ABC123")
    entity, device_id = create_customized_registry_records(hass, entry, "ABC123")
    device = device_registry.async_get(device_id)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    result = await authorize_account(
        mock_nuheat_client,
        hass,
        hass_client_no_auth,
        aioclient_mock,
        entry,
        ("ABC123",),
        access_token="invalid",
    )
    assert result["reason"] == "invalid_account_identity"
    assert entry.data == {CONF_SERIAL_NUMBER: "ABC123"}
    assert entity_registry.async_get(entity.entity_id) == entity
    assert device_registry.async_get(device_id) == device
    mock_nuheat_client.get_account.assert_not_awaited()
