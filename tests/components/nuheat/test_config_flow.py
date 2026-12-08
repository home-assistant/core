"""Test legacy NuHeat reconnection through the config flow."""

import time
from typing import Any
from unittest.mock import patch

from chemelex_nuheat import Account
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.nuheat.const import CONF_SERIAL_NUMBER, DOMAIN
from homeassistant.config_entries import (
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

from .control_helpers import advance
from .helpers import (
    complete_oauth_flow,
    create_customized_registry_records,
    jwt_access_token,
)
from .test_integration import (
    ACCOUNT_SUBJECT,
    oauth_data,
    oauth_implementation,
    thermostat,
)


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
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    entry: MockConfigEntry | None,
    serials: tuple[str, ...],
    *,
    existing_account: MockConfigEntry | None = None,
    enable_after_reauth: bool = False,
) -> ConfigFlowResult:
    """Authorize an account that owns the given thermostats."""
    implementation = oauth_implementation()
    with (
        patch(
            "homeassistant.components.nuheat.async_get_config_entry_implementation",
            return_value=implementation,
        ),
        patch(
            "homeassistant.components.nuheat.NuHeatClient.get_account",
            return_value=Account("owner@example.com"),
        ),
        patch(
            "homeassistant.components.nuheat.NuHeatClient.list_thermostats",
        ) as list_thermostats,
    ):
        if existing_account is not None:
            list_thermostats.return_value = [thermostat("EXISTING")]
            assert await hass.config_entries.async_setup(existing_account.entry_id)
            assert existing_account.state is ConfigEntryState.LOADED
        list_thermostats.return_value = [thermostat(serial) for serial in serials]
        result = await complete_oauth_flow(
            hass,
            hass_client_no_auth,
            implementation,
            entry=entry,
            confirmation_step="migration_confirm" if entry is not None else None,
        )
        await hass.async_block_till_done()
        if enable_after_reauth:
            assert entry is not None
            assert entry.disabled_by is ConfigEntryDisabler.USER
            await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
            await hass.async_block_till_done()
    return result


async def test_add_account_with_matching_legacy_entry_requires_reconnect(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Direct account setup to reconnect before it can replace the legacy device."""
    serial = "ABC123"
    entry = add_legacy_entry(hass, serial)
    entity, device_id = create_customized_registry_records(hass, entry, serial)
    device = device_registry.async_get(device_id)

    result = await authorize_account(hass, hass_client_no_auth, None, (serial,))

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconnect_legacy"
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entity_registry.async_get(entity.entity_id) == entity
    assert device_registry.async_get(device_id) == device

    result = await authorize_account(hass, hass_client_no_auth, entry, (serial,))
    assert result["reason"] == "reauth_successful"
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.state is ConfigEntryState.LOADED
    migrated = entity_registry.async_get(entity.entity_id)
    assert migrated is not None and migrated.id == entity.id
    assert migrated.device_id == device_id


async def test_reconnect_disabled_v1_before_setup(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Reconnect before setup and load the same entry when it is enabled."""
    serial = "ABC123"
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        unique_id=serial,
        disabled_by=ConfigEntryDisabler.USER,
        data={
            CONF_SERIAL_NUMBER: serial,
            CONF_USERNAME: "owner@example.com",
            CONF_PASSWORD: "obsolete-password",
        },
    )
    entry.add_to_hass(hass)
    entity, device_id = create_customized_registry_records(hass, entry, serial)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.version == 1

    result = await authorize_account(
        hass, hass_client_no_auth, entry, (serial,), enable_after_reauth=True
    )

    assert result["reason"] == "reauth_successful"
    assert entry.state is ConfigEntryState.LOADED
    assert entry.version == 2
    assert set(entry.data) == {"auth_implementation", CONF_TOKEN}
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    migrated_entity = entity_registry.async_get(entity.entity_id)
    assert migrated_entity is not None
    assert migrated_entity.id == entity.id
    assert migrated_entity.device_id == device_id
    device = device_registry.async_get(device_id)
    assert device is not None
    assert device.config_entry_id == entry.entry_id


@pytest.mark.parametrize(
    "serials",
    [
        pytest.param(("ABC123",), id="single"),
        pytest.param(("ABC123", "XYZ789", "LMN456"), id="several"),
    ],
)
async def test_reconnect_legacy_thermostats(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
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

    result = await authorize_account(hass, hass_client_no_auth, target, serials)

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
        assert moved_entity.area_id == entity.area_id
        assert moved_entity.disabled_by == entity.disabled_by
        device = device_registry.async_get(device_id)
        assert device is not None
        assert device.config_entry_id == target.entry_id
        assert device.name_by_user == f"Custom device {entity.unique_id}"


async def test_reconnect_preserves_disabled_v1_sibling(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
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
        "climate", DOMAIN, serial, config_entry=sibling, device_id=device.id
    )
    assert device.disabled_by is dr.DeviceEntryDisabler.CONFIG_ENTRY
    assert entity.disabled_by is er.RegistryEntryDisabler.CONFIG_ENTRY

    result = await authorize_account(
        hass, hass_client_no_auth, entry, ("ABC123", serial)
    )

    assert result["reason"] == "reauth_successful"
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


async def test_reconnect_rejects_account_without_thermostat(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Leave registry ownership and entries intact when the serial is absent."""
    entry = add_legacy_entry(hass, "ABC123")
    other_entry = add_legacy_entry(hass, "XYZ789")
    entity, device_id = create_customized_registry_records(hass, entry, "ABC123")
    device = device_registry.async_get(device_id)

    result = await authorize_account(hass, hass_client_no_auth, entry, ("XYZ789",))

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "migration_account_mismatch"
    assert hass.config_entries.async_entries(DOMAIN) == [entry, other_entry]
    assert entry.data == {CONF_SERIAL_NUMBER: "ABC123"}
    assert entity_registry.async_get(entity.entity_id) == entity
    assert device_registry.async_get(device_id) == device


async def test_reconnect_into_existing_account(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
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
    )
    target.add_to_hass(hass)
    entry = add_legacy_entry(hass, "ABC123")
    entity, device_id = create_customized_registry_records(hass, entry, "ABC123")

    result = await authorize_account(
        hass,
        hass_client_no_auth,
        entry,
        ("ABC123", "EXISTING"),
        existing_account=target,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert hass.config_entries.async_entries(DOMAIN) == [target]
    assert target.state is ConfigEntryState.LOADED
    assert target.data[CONF_TOKEN]["refresh_token"] == "synthetic-refresh-token"
    moved_entity = entity_registry.async_get(entity.entity_id)
    assert moved_entity is not None
    assert moved_entity.id == entity.id
    assert moved_entity.config_entry_id == target.entry_id
    device = device_registry.async_get(device_id)
    assert device is not None
    assert device.config_entry_id == target.entry_id


@pytest.mark.parametrize("duplicate_owner", ["account", "legacy"])
async def test_reconnect_device_conflict_preserves_all_entries(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    duplicate_owner: str,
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
    sibling_entity, sibling_device_id = create_customized_registry_records(
        hass, sibling, "XYZ789"
    )
    entity, device_id = create_customized_registry_records(hass, legacy, "ABC123")
    original_devices = {
        device_id: device_registry.async_get(device_id),
        sibling_device_id: device_registry.async_get(sibling_device_id),
    }
    owner = {"account": target, "legacy": sibling}[duplicate_owner]
    duplicate = device_registry.async_get_or_create(
        config_entry_id=owner.entry_id, identifiers={(DOMAIN, "ABC123")}
    )

    result = await authorize_account(
        hass,
        hass_client_no_auth,
        legacy,
        ("ABC123", "XYZ789", "EXISTING"),
        existing_account=target,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "migration_device_conflict"
    assert set(hass.config_entries.async_entries(DOMAIN)) == {target, sibling, legacy}
    assert target.data == data
    assert sibling.data == {CONF_SERIAL_NUMBER: "XYZ789"}
    assert legacy.data == {CONF_SERIAL_NUMBER: "ABC123"}
    assert entity_registry.async_get(entity.entity_id) == entity
    assert entity_registry.async_get(sibling_entity.entity_id) == sibling_entity
    assert {
        key: device_registry.async_get(key) for key in original_devices
    } == original_devices
    assert device_registry.async_get(duplicate.id) == duplicate


async def test_migrate_v1_entry(hass: HomeAssistant) -> None:
    """Strip credentials on setup and request reauthentication."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        unique_id="ABC123",
        data={
            CONF_SERIAL_NUMBER: "ABC123",
            CONF_USERNAME: "owner@example.com",
            CONF_PASSWORD: "obsolete-password",
        },
    )
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.version == 2
    assert entry.data == {CONF_SERIAL_NUMBER: "ABC123"}
    assert entry.unique_id == "ABC123"
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["step_id"] == "migration_confirm"
