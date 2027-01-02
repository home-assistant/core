"""Tests for TP-Link Omada integration init."""

from asyncio import Event
from collections.abc import AsyncGenerator
from datetime import timedelta
from functools import partial
from typing import NoReturn
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_array_fixture,
    mock_restore_cache,
)
from tplink_omada_client.clients import OmadaWiredClient, OmadaWirelessClient
from tplink_omada_client.exceptions import (
    ConnectionFailed,
    LoginFailed,
    OmadaClientException,
    UnsupportedControllerVersion,
)

from homeassistant.components.tplink_omada.const import (
    CONF_ENABLE_DEVICE_TRACKERS,
    DOMAIN,
)
from homeassistant.components.tplink_omada.coordinator import (
    POLL_KNOWN_CLIENTS,
    OmadaCoordinator,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_HOME, STATE_UNAVAILABLE
from homeassistant.core import CoreState, HomeAssistant, State
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

MOCK_ENTRY_DATA = {
    "host": "https://fake.omada.host",
    "verify_ssl": True,
    "site": "SiteId",
    "username": "test-username",
    "password": "test-password",
}


@pytest.mark.parametrize(
    ("side_effect", "entry_state", "translation_key"),
    [
        (
            UnsupportedControllerVersion("4.0.0"),
            ConfigEntryState.SETUP_ERROR,
            "unsupported_controller",
        ),
        (
            LoginFailed(401, "invalid credentials"),
            ConfigEntryState.SETUP_ERROR,
            "auth_failed",
        ),
        (
            ConnectionFailed(),
            ConfigEntryState.SETUP_RETRY,
            "cannot_connect",
        ),
        (
            OmadaClientException(),
            ConfigEntryState.SETUP_RETRY,
            "unexpected_error",
        ),
    ],
)
async def test_setup_entry_login_failed_raises_configentryauthfailed(
    hass: HomeAssistant,
    mock_omada_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    side_effect: OmadaClientException,
    entry_state: ConfigEntryState,
    translation_key: str,
) -> None:
    """Test setup entry with login failed raises ConfigEntryAuthFailed."""
    mock_omada_client.login.side_effect = side_effect

    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is entry_state
    assert mock_config_entry.error_reason_translation_key == translation_key
    assert mock_config_entry.error_reason_translation_placeholders is None


async def test_coordinator_update_failure_is_translated(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_omada_site_client: MagicMock,
) -> None:
    """Test coordinator API failures raise a translated UpdateFailed."""
    coordinator = OmadaCoordinator(
        hass, mock_config_entry, mock_omada_site_client, "test"
    )
    with (
        patch.object(
            OmadaCoordinator,
            "poll_update",
            side_effect=OmadaClientException("boom"),
        ),
        pytest.raises(UpdateFailed) as err,
    ):
        await coordinator._async_update_data()

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "api_error"


async def test_missing_devices_removed_at_startup(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_omada_client: MagicMock,
) -> None:
    """Test missing devices are removed at startup."""
    mock_config_entry = MockConfigEntry(
        title="Test Omada Controller",
        domain=DOMAIN,
        data=dict(MOCK_ENTRY_DATA),
        unique_id="12345_SiteId",
        version=2,
    )
    mock_config_entry.add_to_hass(hass)

    device_entry = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "AA:BB:CC:DD:EE:FF")},
        manufacturer="TPLink",
        name="Old Device",
        model="Some old model",
    )

    assert device_registry.async_get(device_entry.id) == device_entry

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert device_registry.async_get(device_entry.id) is None


async def test_automatic_missing_client_cleanup(
    hass: HomeAssistant,
    mock_omada_clients_only_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test missing client trackers are removed during initial startup cleanup.

    The known-clients coordinator sweeps the registry on its first refresh,
    which runs before the device tracker platform adds entities.
    """

    mock_config_entry = MockConfigEntry(
        title="Test Omada Controller",
        domain=DOMAIN,
        data=dict(MOCK_ENTRY_DATA),
        unique_id="12345",
    )
    mock_config_entry.add_to_hass(hass)

    tracker = entity_registry.async_get_or_create(
        domain="device_tracker",
        platform=DOMAIN,
        unique_id="scanner_SiteId_11-11-11-11-11-11",
        config_entry=mock_config_entry,
        disabled_by=er.RegistryEntryDisabler.INTEGRATION,
    )

    assert entity_registry.async_get(tracker.entity_id)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entity_registry.async_get(tracker.entity_id) is None


async def test_cleanup_removes_unknown_integration_disabled_tracker(
    hass: HomeAssistant,
    mock_omada_clients_only_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an unknown tracker disabled by the integration is removed."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    unknown_client = entity_registry.async_get_or_create(
        domain="device_tracker",
        platform=DOMAIN,
        unique_id="scanner_Default_99-99-99-99-99-99",
        config_entry=mock_config_entry,
        disabled_by=er.RegistryEntryDisabler.INTEGRATION,
    )

    site_client = mock_omada_clients_only_client.get_site_client.return_value
    site_client.get_known_clients.side_effect = partial(
        _get_known_clients_without, hass, ""
    )
    await _async_poll_known_clients(hass, freezer)

    assert entity_registry.async_get(unknown_client.entity_id) is None


@pytest.mark.parametrize(
    ("domain", "unique_id", "disabled_by"),
    [
        pytest.param(
            "device_tracker",
            "scanner_Default_66-66-66-66-66-66",
            None,
            id="enabled-unknown-tracker",
        ),
        pytest.param(
            "device_tracker",
            "scanner_Default_77-77-77-77-77-77",
            er.RegistryEntryDisabler.USER,
            id="user-disabled-tracker",
        ),
        pytest.param("sensor", "some_sensor", None, id="other-domain"),
        pytest.param(
            "device_tracker",
            "tracker_00-11-22-33-44-55",
            er.RegistryEntryDisabler.INTEGRATION,
            id="unowned-tracker",
        ),
    ],
)
async def test_cleanup_keeps_entries_it_does_not_own(
    hass: HomeAssistant,
    mock_omada_clients_only_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    domain: str,
    unique_id: str,
    disabled_by: er.RegistryEntryDisabler | None,
) -> None:
    """Test the cleanup leaves entries it does not own alone."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity = entity_registry.async_get_or_create(
        domain=domain,
        platform=DOMAIN,
        unique_id=unique_id,
        config_entry=mock_config_entry,
        disabled_by=disabled_by,
    )

    site_client = mock_omada_clients_only_client.get_site_client.return_value
    site_client.get_known_clients.side_effect = partial(
        _get_known_clients_without, hass, ""
    )
    await _async_poll_known_clients(hass, freezer)

    assert entity_registry.async_get(entity.entity_id) is not None


async def _get_known_clients_without(
    hass: HomeAssistant, excluded_mac: str
) -> AsyncGenerator[OmadaWirelessClient]:
    """Yield wireless clients from the known-clients fixture, skipping one MAC."""
    known_clients_data = await async_load_json_array_fixture(
        hass, "known-clients.json", DOMAIN
    )
    for client in known_clients_data:
        if client["mac"] != excluded_mac and client["wireless"]:
            yield OmadaWirelessClient(client)


async def _get_no_known_clients() -> AsyncGenerator[OmadaWirelessClient]:
    """Yield no known clients."""
    for client in ():
        yield client


async def _get_wired_known_clients(
    hass: HomeAssistant,
) -> AsyncGenerator[OmadaWiredClient]:
    """Yield only wired clients from the known-clients fixture."""
    known_clients_data = await async_load_json_array_fixture(
        hass, "known-clients.json", DOMAIN
    )
    for client in known_clients_data:
        if not client["wireless"]:
            yield OmadaWiredClient(client)


async def _async_poll_known_clients(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Advance to the next known clients poll and let it complete."""
    freezer.tick(timedelta(seconds=POLL_KNOWN_CLIENTS + 1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_client_cleanup_removes_trackers_for_unknown_clients(
    hass: HomeAssistant,
    mock_omada_clients_only_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a client removed from the controller is cleaned up on the next poll."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Client present in the known-clients.json fixture at startup
    removed_mac = "2C-71-FF-ED-34-83"
    tracker = entity_registry.async_get_or_create(
        domain="device_tracker",
        platform=DOMAIN,
        unique_id=f"scanner_Default_{removed_mac}",
        config_entry=mock_config_entry,
    )
    assert tracker.device_id is not None
    device_id = tracker.device_id

    # Remove the client from the controller's known-clients list
    site_client = mock_omada_clients_only_client.get_site_client.return_value
    site_client.get_known_clients.side_effect = partial(
        _get_known_clients_without, hass, removed_mac
    )
    await _async_poll_known_clients(hass, freezer)

    assert entity_registry.async_get(tracker.entity_id) is None
    assert device_registry.async_get(device_id) is None


async def test_cleanup_keeps_shared_device(
    hass: HomeAssistant,
    mock_omada_clients_only_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a stale tracker is removed without deleting a shared device."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    removed_mac = "2C-71-FF-ED-34-83"
    tracker_entity_id = entity_registry.async_get_entity_id(
        "device_tracker", DOMAIN, f"scanner_Default_{removed_mac}"
    )
    assert tracker_entity_id is not None
    tracker = entity_registry.async_get(tracker_entity_id)
    assert tracker is not None
    assert tracker.device_id is not None
    device_id = tracker.device_id

    shared_entity = entity_registry.async_get_or_create(
        domain="sensor",
        platform=DOMAIN,
        unique_id="shared_device_sensor",
        config_entry=mock_config_entry,
        device_id=device_id,
    )

    site_client = mock_omada_clients_only_client.get_site_client.return_value
    site_client.get_known_clients.side_effect = partial(
        _get_known_clients_without, hass, removed_mac
    )
    await _async_poll_known_clients(hass, freezer)

    assert entity_registry.async_get(tracker.entity_id) is None
    assert entity_registry.async_get(shared_entity.entity_id) is not None
    assert device_registry.async_get(device_id) is not None


async def test_cleanup_preserves_trackers_when_known_clients_fetch_fails(
    hass: HomeAssistant,
    mock_omada_clients_only_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test cleanup keeps trackers when the known clients fetch fails."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    stale_tracker = entity_registry.async_get_or_create(
        domain="device_tracker",
        platform=DOMAIN,
        unique_id="scanner_Default_99-99-99-99-99-99",
        config_entry=mock_config_entry,
        disabled_by=er.RegistryEntryDisabler.INTEGRATION,
    )

    site_client = mock_omada_clients_only_client.get_site_client.return_value
    site_client.get_known_clients.side_effect = OmadaClientException("boom")
    await _async_poll_known_clients(hass, freezer)
    site_client.get_known_clients.assert_called()
    assert "Error fetching Omada API Data - KnownClientsList data" in caplog.text
    assert entity_registry.async_get(stale_tracker.entity_id) is not None

    # A successful fetch lets the next poll remove the stale tracker
    site_client.get_known_clients.side_effect = partial(
        _get_known_clients_without, hass, ""
    )
    await _async_poll_known_clients(hass, freezer)
    assert entity_registry.async_get(stale_tracker.entity_id) is None


async def test_cleanup_recreates_tracker_when_client_reappears(
    hass: HomeAssistant,
    mock_omada_clients_only_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a tracker removed by cleanup is recreated when the client returns."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    removed_mac = "2C-71-FF-ED-34-83"
    tracker_unique_id = f"scanner_Default_{removed_mac}"
    site_client = mock_omada_clients_only_client.get_site_client.return_value

    # Remove the client from the controller's known-clients list and clean up
    site_client.get_known_clients.side_effect = partial(
        _get_known_clients_without, hass, removed_mac
    )
    await _async_poll_known_clients(hass, freezer)
    assert (
        entity_registry.async_get_entity_id("device_tracker", DOMAIN, tracker_unique_id)
        is None
    )

    # Client returns to the controller — the next poll recreates the tracker
    site_client.get_known_clients.side_effect = partial(
        _get_known_clients_without, hass, ""
    )
    await _async_poll_known_clients(hass, freezer)
    assert (
        entity_registry.async_get_entity_id("device_tracker", DOMAIN, tracker_unique_id)
        is not None
    )


async def test_startup_cleanup_runs_before_trackers_are_registered(
    hass: HomeAssistant,
    mock_omada_clients_only_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a stale tracker does not keep the entity ID of a same-named client."""
    mock_config_entry.add_to_hass(hass)

    stale_tracker = entity_registry.async_get_or_create(
        domain="device_tracker",
        platform=DOMAIN,
        unique_id="scanner_Default_11-11-11-11-11-11",
        config_entry=mock_config_entry,
        disabled_by=er.RegistryEntryDisabler.INTEGRATION,
        suggested_object_id="banana",
    )
    assert stale_tracker.entity_id == "device_tracker.banana"

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        entity_registry.async_get_entity_id(
            "device_tracker", DOMAIN, "scanner_Default_2C-71-FF-ED-34-83"
        )
        == "device_tracker.banana"
    )


async def test_poll_cleanup_runs_before_trackers_are_registered(
    hass: HomeAssistant,
    mock_omada_clients_only_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the poll frees an entity ID before adding a same-named client."""
    banana_mac = "2C-71-FF-ED-34-83"
    site_client = mock_omada_clients_only_client.get_site_client.return_value
    site_client.get_known_clients.side_effect = partial(
        _get_known_clients_without, hass, banana_mac
    )

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (
        entity_registry.async_get_entity_id(
            "device_tracker", DOMAIN, f"scanner_Default_{banana_mac}"
        )
        is None
    )

    stale_tracker = entity_registry.async_get_or_create(
        domain="device_tracker",
        platform=DOMAIN,
        unique_id="scanner_Default_11-11-11-11-11-11",
        config_entry=mock_config_entry,
        disabled_by=er.RegistryEntryDisabler.INTEGRATION,
        suggested_object_id="banana",
    )
    assert stale_tracker.entity_id == "device_tracker.banana"

    # The client becomes known again on the next poll
    site_client.get_known_clients.side_effect = partial(
        _get_known_clients_without, hass, ""
    )
    await _async_poll_known_clients(hass, freezer)

    assert (
        entity_registry.async_get_entity_id(
            "device_tracker", DOMAIN, f"scanner_Default_{banana_mac}"
        )
        == "device_tracker.banana"
    )


async def test_preserved_tracker_recreated_when_client_returns(
    hass: HomeAssistant,
    mock_omada_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a preserved tracker is instantiated when its client returns."""
    mock_config_entry.add_to_hass(hass)

    client_mac = "2C-71-FF-ED-34-83"
    tracker = entity_registry.async_get_or_create(
        domain="device_tracker",
        platform=DOMAIN,
        unique_id=f"scanner_Default_{client_mac}",
        config_entry=mock_config_entry,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(tracker.entity_id) is None

    # Client becomes known to the controller — the next poll instantiates the
    # preserved tracker
    site_client = mock_omada_client.get_site_client.return_value
    site_client.get_known_clients.side_effect = partial(
        _get_known_clients_without, hass, ""
    )
    await _async_poll_known_clients(hass, freezer)

    assert hass.states.get(tracker.entity_id) is not None


async def test_cleanup_keeps_trackers_on_empty_known_clients(
    hass: HomeAssistant,
    mock_omada_clients_only_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an empty known clients response is not treated as every client gone."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    removed_mac = "2C-71-FF-ED-34-83"
    tracker_entity_id = entity_registry.async_get_entity_id(
        "device_tracker", DOMAIN, f"scanner_Default_{removed_mac}"
    )
    assert tracker_entity_id is not None
    tracker = entity_registry.async_get(tracker_entity_id)
    assert tracker is not None

    site_client = mock_omada_clients_only_client.get_site_client.return_value
    site_client.get_known_clients.side_effect = None
    site_client.get_known_clients.return_value = _get_no_known_clients()

    # A successful but empty response is a controller glitch: keep the tracker.
    await _async_poll_known_clients(hass, freezer)

    assert entity_registry.async_get(tracker.entity_id) is not None


async def test_cleanup_runs_when_only_wired_clients_are_known(
    hass: HomeAssistant,
    mock_omada_clients_only_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a wired-only response still counts as a successful client poll."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    removed_mac = "2C-71-FF-ED-34-83"
    tracker_entity_id = entity_registry.async_get_entity_id(
        "device_tracker", DOMAIN, f"scanner_Default_{removed_mac}"
    )
    assert tracker_entity_id is not None
    tracker = entity_registry.async_get(tracker_entity_id)
    assert tracker is not None
    assert tracker.device_id is not None
    device_id = tracker.device_id

    site_client = mock_omada_clients_only_client.get_site_client.return_value
    site_client.get_known_clients.side_effect = partial(_get_wired_known_clients, hass)

    await _async_poll_known_clients(hass, freezer)

    assert entity_registry.async_get(tracker.entity_id) is None
    assert device_registry.async_get(device_id) is None


async def test_cleanup_keeps_tracker_for_known_client(
    hass: HomeAssistant,
    mock_omada_clients_only_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a tracker whose client is still known survives the sweep untouched."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    known_mac = "2C-71-FF-ED-34-83"
    tracker_entity_id = entity_registry.async_get_entity_id(
        "device_tracker", DOMAIN, f"scanner_Default_{known_mac}"
    )
    assert tracker_entity_id is not None
    tracker = entity_registry.async_get(tracker_entity_id)
    assert tracker is not None
    assert tracker.device_id is not None
    assert tracker.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    registry_id = tracker.id
    device_id = tracker.device_id
    device_modified_at = device_registry.async_get(device_id).modified_at

    # The mocked controller still reports this client, so the sweep keeps it.
    await _async_poll_known_clients(hass, freezer)

    kept_tracker = entity_registry.async_get(tracker_entity_id)
    assert kept_tracker is not None
    assert kept_tracker.id == registry_id
    assert kept_tracker.device_id == device_id
    kept_device = device_registry.async_get(device_id)
    assert kept_device is not None
    assert kept_device.modified_at == device_modified_at


async def test_repeat_poll_does_not_readd_known_trackers(
    hass: HomeAssistant,
    mock_omada_clients_only_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test unchanged known clients are not added to the platform again."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    known_mac = "2C-71-FF-ED-34-83"
    tracker_entity_id = entity_registry.async_get_entity_id(
        "device_tracker", DOMAIN, f"scanner_Default_{known_mac}"
    )
    assert tracker_entity_id is not None
    tracker = entity_registry.async_get(tracker_entity_id)
    assert tracker is not None
    registry_id = tracker.id

    # An enabled entity is instantiated, so a duplicate add is reported as an
    # error by the entity platform instead of being skipped silently.
    entity_registry.async_update_entity(tracker_entity_id, disabled_by=None)
    await hass.async_block_till_done()
    assert hass.states.get(tracker_entity_id) is not None

    caplog.clear()
    await _async_poll_known_clients(hass, freezer)
    await _async_poll_known_clients(hass, freezer)

    kept_tracker = entity_registry.async_get(tracker_entity_id)
    assert kept_tracker is not None
    assert kept_tracker.id == registry_id
    assert kept_tracker.disabled_by is None
    assert "does not generate unique IDs" not in caplog.text


async def test_cleanup_keeps_trackers_when_first_refresh_fails(
    hass: HomeAssistant,
    mock_omada_clients_only_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a failed known-clients first refresh removes nothing."""
    site_client = mock_omada_clients_only_client.get_site_client.return_value
    site_client.get_known_clients.side_effect = OmadaClientException("boom")

    mock_config_entry.add_to_hass(hass)
    stale_tracker = entity_registry.async_get_or_create(
        domain="device_tracker",
        platform=DOMAIN,
        unique_id="scanner_Default_99-99-99-99-99-99",
        config_entry=mock_config_entry,
        disabled_by=er.RegistryEntryDisabler.INTEGRATION,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    site_client.get_known_clients.assert_called_once()
    assert entity_registry.async_get(stale_tracker.entity_id) is not None


async def test_migrate_entry_v1_to_v2(
    hass: HomeAssistant,
    mock_omada_client: MagicMock,
) -> None:
    """Test migration of a version 1 config entry to version 2."""
    entry = MockConfigEntry(
        title="Test Omada Controller",
        domain=DOMAIN,
        data=dict(MOCK_ENTRY_DATA),
        unique_id="12345",
        version=1,
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.version == 2
    assert entry.unique_id == "12345_SiteId"
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("mock_omada_client")
async def test_disabled_device_trackers_skips_client_queries(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_omada_site_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Do not query clients when tracking is disabled."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_ENABLE_DEVICE_TRACKERS: False}
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    await hass.async_start()
    freezer.tick(timedelta(seconds=POLL_KNOWN_CLIENTS + 10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_omada_site_client.get_known_clients.assert_not_called()
    mock_omada_site_client.get_connected_clients.assert_not_called()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("switch.test_poe_switch_port_1_poe") is not None
    assert hass.states.get("update.test_poe_switch_firmware") is not None


@pytest.mark.usefixtures("mock_omada_client")
@pytest.mark.parametrize(
    "client_method",
    [
        pytest.param("get_known_clients", id="known-clients"),
        pytest.param("get_connected_clients", id="connected-clients"),
    ],
)
@pytest.mark.parametrize(
    "error",
    [
        pytest.param(TimeoutError, id="timeout"),
        pytest.param(OmadaClientException, id="api-error"),
    ],
)
async def test_client_fetch_failure_only_retries_trackers(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_omada_site_client: MagicMock,
    entity_registry: er.EntityRegistry,
    client_method: str,
    error: type[Exception],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Keep hardware loaded and retry trackers after a client fetch failure."""
    mock_config_entry.add_to_hass(hass)
    mock_omada_site_client.get_known_clients.side_effect = partial(
        _get_known_clients_without, hass, ""
    )
    tracker = entity_registry.async_get_or_create(
        "device_tracker",
        DOMAIN,
        "scanner_Default_2C-71-FF-ED-34-83",
        config_entry=mock_config_entry,
        disabled_by=None,
    )

    client_mock = getattr(mock_omada_site_client, client_method)
    original_side_effect = client_mock.side_effect
    client_failure = Event()

    def raise_client_error() -> NoReturn:
        client_failure.set()
        raise error

    client_mock.side_effect = raise_client_error
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await client_failure.wait()
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(tracker.entity_id) is None
    poe_switch = hass.states.get("switch.test_poe_switch_port_1_poe")
    assert poe_switch is not None
    assert poe_switch.state != STATE_UNAVAILABLE
    firmware = hass.states.get("update.test_poe_switch_firmware")
    assert firmware is not None
    assert firmware.state != STATE_UNAVAILABLE

    # Client setup retries without reloading the config entry.
    client_mock.side_effect = original_side_effect
    await hass.async_start()
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    recovered_tracker = hass.states.get(tracker.entity_id)
    assert recovered_tracker is not None
    assert recovered_tracker.state != STATE_UNAVAILABLE
    assert entity_registry.async_get(tracker.entity_id).id == tracker.id


@pytest.mark.usefixtures("mock_omada_client")
@pytest.mark.parametrize(
    "client_method", ["get_known_clients", "get_connected_clients"]
)
async def test_slow_client_fetch_does_not_delay_equipment(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_omada_site_client: MagicMock,
    entity_registry: er.EntityRegistry,
    client_method: str,
) -> None:
    """Load equipment before a pending client query finishes."""
    mock_config_entry.add_to_hass(hass)
    mock_omada_site_client.get_known_clients.side_effect = partial(
        _get_known_clients_without, hass, ""
    )
    fetch_started = Event()
    release_fetch = Event()
    client_mock = getattr(mock_omada_site_client, client_method)
    client_iterator = client_mock()
    client_mock.reset_mock()

    async def slow_clients() -> AsyncGenerator[OmadaWiredClient | OmadaWirelessClient]:
        fetch_started.set()
        await release_fetch.wait()
        async for client in client_iterator:
            yield client

    client_mock.side_effect = slow_clients
    tracker = entity_registry.async_get_or_create(
        "device_tracker",
        DOMAIN,
        "scanner_Default_2C-71-FF-ED-34-83",
        config_entry=mock_config_entry,
        disabled_by=None,
    )

    setup_task = hass.async_create_background_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id), "Entry setup"
    )
    await fetch_started.wait()
    await hass.async_block_till_done()

    assert not setup_task.done()
    poe_switch = hass.states.get("switch.test_poe_switch_port_1_poe")
    assert poe_switch is not None
    assert poe_switch.state != STATE_UNAVAILABLE
    firmware = hass.states.get("update.test_poe_switch_firmware")
    assert firmware is not None
    assert firmware.state != STATE_UNAVAILABLE
    assert hass.states.get(tracker.entity_id) is None

    release_fetch.set()
    assert await setup_task

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(tracker.entity_id) is not None
    assert entity_registry.async_get(tracker.entity_id).id == tracker.id


@pytest.mark.usefixtures("mock_omada_client")
@pytest.mark.parametrize(
    "client_method", ["get_known_clients", "get_connected_clients"]
)
async def test_unload_cancels_pending_client_fetch(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_omada_site_client: MagicMock,
    client_method: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Cancel a pending client setup retry when the entry is unloaded."""
    mock_config_entry.add_to_hass(hass)
    fetch_started = Event()
    fetch_cancelled = Event()
    release_fetch = Event()

    async def pending_clients() -> AsyncGenerator[
        OmadaWiredClient | OmadaWirelessClient
    ]:
        fetch_started.set()
        try:
            await release_fetch.wait()
        finally:
            fetch_cancelled.set()
        async for client in _get_known_clients_without(hass, ""):
            yield client

    client_mock = getattr(mock_omada_site_client, client_method)
    client_mock.side_effect = OmadaClientException

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    client_mock.side_effect = pending_clients
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await fetch_started.wait()
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert fetch_cancelled.is_set()
    mock_omada_site_client.get_known_clients.reset_mock()
    mock_omada_site_client.get_connected_clients.reset_mock()
    freezer.tick(timedelta(seconds=POLL_KNOWN_CLIENTS + 10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    mock_omada_site_client.get_known_clients.assert_not_called()
    mock_omada_site_client.get_connected_clients.assert_not_called()


@pytest.mark.usefixtures("mock_omada_client")
async def test_unload_cancels_client_setup_retry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_omada_site_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Do not retry failed client initialization after unload."""
    mock_config_entry.add_to_hass(hass)
    mock_omada_site_client.get_known_clients.side_effect = TimeoutError

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    mock_omada_site_client.get_known_clients.assert_called_once()

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    mock_omada_site_client.get_known_clients.reset_mock()
    freezer.tick(timedelta(seconds=POLL_KNOWN_CLIENTS + 10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    mock_omada_site_client.get_known_clients.assert_not_called()


@pytest.mark.usefixtures("mock_omada_client")
async def test_client_setup_retry_backs_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_omada_site_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Space out retries instead of repeatedly querying a failing client API."""
    mock_config_entry.add_to_hass(hass)
    mock_omada_site_client.get_known_clients.side_effect = TimeoutError

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_omada_site_client.get_known_clients.call_count == 1

    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_omada_site_client.get_known_clients.call_count == 2

    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_omada_site_client.get_known_clients.call_count == 2

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_omada_site_client.get_known_clients.call_count == 3


@pytest.mark.usefixtures("mock_omada_client")
async def test_connected_clients_retry_keeps_known_clients(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_omada_site_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Refresh the client history only on its interval while retrying."""
    mock_config_entry.add_to_hass(hass)
    mock_omada_site_client.get_known_clients.side_effect = partial(
        _get_known_clients_without, hass, ""
    )
    mock_omada_site_client.get_connected_clients.side_effect = OmadaClientException

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_omada_site_client.get_known_clients.call_count == 1
    assert mock_omada_site_client.get_connected_clients.call_count == 1

    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_omada_site_client.get_known_clients.call_count == 1
    assert mock_omada_site_client.get_connected_clients.call_count == 2

    freezer.tick(timedelta(seconds=POLL_KNOWN_CLIENTS + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_omada_site_client.get_known_clients.call_count == 2
    assert mock_omada_site_client.get_connected_clients.call_count == 3


@pytest.mark.usefixtures("mock_omada_clients_only_client")
async def test_person_stays_home_during_startup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Publish tracker states before person reads them at startup."""
    hass.set_state(CoreState.not_running)
    mock_restore_cache(hass, [State("person.test", STATE_HOME)])
    mock_config_entry.add_to_hass(hass)
    tracker = entity_registry.async_get_or_create(
        "device_tracker",
        DOMAIN,
        "scanner_Default_2C-71-FF-ED-34-83",
        config_entry=mock_config_entry,
        disabled_by=None,
    )
    assert await async_setup_component(
        hass,
        "person",
        {
            "person": {
                "id": "test",
                "name": "Test",
                "device_trackers": [tracker.entity_id],
            }
        },
    )
    person_states: list[str] = []
    async_track_state_change_event(
        hass,
        "person.test",
        lambda event: person_states.append(event.data["new_state"].state),
    )

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_start()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(tracker.entity_id).state == STATE_HOME
    assert hass.states.get("person.test").state == STATE_HOME
    assert set(person_states) == {STATE_HOME}


@pytest.mark.usefixtures("mock_omada_client")
@pytest.mark.parametrize(
    ("options", "client_error"),
    [
        pytest.param({CONF_ENABLE_DEVICE_TRACKERS: False}, None, id="disabled"),
        pytest.param({}, OmadaClientException, id="client-fetch-failed"),
        pytest.param({}, None, id="loaded"),
    ],
)
async def test_unload_only_loaded_platforms(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_omada_site_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
    options: dict[str, bool],
    client_error: type[Exception] | None,
) -> None:
    """Unload without a warning whether or not trackers were loaded."""
    assert await async_setup_component(hass, "device_tracker", {})
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, options=options)
    mock_omada_site_client.get_known_clients.side_effect = client_error

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert "Ignored unload request" not in caplog.text

    # A platform left loaded would make the next setup fail.
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert "has already been setup" not in caplog.text
