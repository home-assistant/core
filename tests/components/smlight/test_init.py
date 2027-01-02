"Test SMLIGHT SLZB device integration initialization."

import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import MagicMock, call

from aiohttp import ClientResponseError, RequestInfo
from freezegun.api import FrozenDateTimeFactory
from pysmlight import Firmware, Info
from pysmlight.exceptions import SmlightAuthError, SmlightConnectionError, SmlightError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.homeassistant import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.smlight.const import (
    DOMAIN,
    SCAN_FIRMWARE_INTERVAL,
    SCAN_INTERVAL,
)
from homeassistant.components.update import UpdateEntityStateAttribute
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_USERNAME,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.issue_registry import IssueRegistry
from homeassistant.setup import async_setup_component

from .conftest import setup_integration

pytestmark = [
    pytest.mark.usefixtures(
        "mock_smlight_client",
    )
]


async def test_async_setup_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
) -> None:
    """Test async_setup_entry."""
    entry = await setup_integration(hass, mock_config_entry)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.unique_id == "aa:bb:cc:dd:ee:ff"
    mock_smlight_client.check_auth_needed.assert_not_awaited()
    assert (
        mock_smlight_client.authenticate.await_args_list
        == [
            call(
                mock_config_entry.data[CONF_USERNAME],
                mock_config_entry.data[CONF_PASSWORD],
            ),
        ]
        * 2
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    "successful_authentications",
    [pytest.param(0, id="data"), pytest.param(1, id="firmware")],
)
async def test_async_setup_auth_failed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    successful_authentications: int,
) -> None:
    """Test rejected credentials from either coordinator trigger reauthentication."""
    mock_smlight_client.authenticate.side_effect = [
        *([True] * successful_authentications),
        SmlightAuthError,
    ]
    entry = await setup_integration(hass, mock_config_entry)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert (
        mock_smlight_client.authenticate.await_count == successful_authentications + 1
    )
    mock_smlight_client.check_auth_needed.assert_not_awaited()
    assert len(list(entry.async_get_active_flows(hass, {"reauth"}))) == 1


async def test_async_setup_info_auth_failed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
) -> None:
    """Test initial device information rejecting authentication triggers reauth."""
    mock_smlight_client.get_info.side_effect = SmlightAuthError

    entry = await setup_integration(hass, mock_config_entry)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    mock_smlight_client.authenticate.assert_awaited_once_with(
        mock_config_entry.data[CONF_USERNAME],
        mock_config_entry.data[CONF_PASSWORD],
    )
    assert len(list(entry.async_get_active_flows(hass, {"reauth"}))) == 1


async def test_async_setup_without_credentials(
    hass: HomeAssistant,
    mock_config_entry_host: MockConfigEntry,
    mock_smlight_client: MagicMock,
) -> None:
    """Test an open device still loads without credentials."""
    entry = await setup_integration(hass, mock_config_entry_host)

    assert entry.state is ConfigEntryState.LOADED
    assert mock_smlight_client.check_auth_needed.await_count == 2
    mock_smlight_client.authenticate.assert_not_awaited()


@pytest.mark.parametrize(
    "successful_authentications",
    [pytest.param(0, id="data"), pytest.param(1, id="firmware")],
)
async def test_async_setup_authentication_connection_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    successful_authentications: int,
) -> None:
    """Test HTTP framing errors during authentication recover on automatic retry."""
    mock_smlight_client.authenticate.side_effect = [
        *([True] * successful_authentications),
        ClientResponseError(
            request_info=MagicMock(spec=RequestInfo),
            history=(),
            status=400,
            message="Data after `Connection: close`",
        ),
    ]

    entry = await setup_integration(hass, mock_config_entry)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert (
        mock_smlight_client.authenticate.await_count == successful_authentications + 1
    )
    assert not any(entry.async_get_active_flows(hass, {"reauth"}))
    mock_smlight_client.check_auth_needed.assert_not_awaited()
    mock_smlight_client.authenticate.side_effect = None

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert (
        mock_smlight_client.authenticate.await_count == successful_authentications + 3
    )
    mock_smlight_client.check_auth_needed.assert_not_awaited()


async def test_async_setup_missing_credentials(
    hass: HomeAssistant,
    mock_config_entry_host: MockConfigEntry,
    mock_smlight_client: MagicMock,
) -> None:
    """Test we trigger reauth when credentials are missing."""
    mock_smlight_client.check_auth_needed.return_value = True

    await setup_integration(hass, mock_config_entry_host)

    progress = [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["handler"] == DOMAIN and flow["context"].get("source") == "reauth"
    ]
    assert len(progress) == 1
    assert progress[0]["step_id"] == "reauth_confirm"
    assert progress[0]["context"]["unique_id"] == "aa:bb:cc:dd:ee:ff"


async def test_async_setup_no_internet(
    hass: HomeAssistant,
    mock_config_entry_host: MockConfigEntry,
    mock_smlight_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test we still load integration when no internet is available."""
    side_effect = mock_smlight_client.get_firmware_version.side_effect
    mock_smlight_client.get_firmware_version.side_effect = SmlightConnectionError

    await setup_integration(hass, mock_config_entry_host)

    entity = hass.states.get("update.mock_title_core_firmware")
    assert entity is not None
    assert entity.state == STATE_UNKNOWN

    freezer.tick(SCAN_FIRMWARE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity = hass.states.get("update.mock_title_core_firmware")
    assert entity is not None
    assert entity.state == STATE_UNKNOWN

    mock_smlight_client.get_firmware_version.side_effect = side_effect

    freezer.tick(SCAN_FIRMWARE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity = hass.states.get("update.mock_title_core_firmware")
    assert entity is not None
    assert entity.state == STATE_ON
    assert entity.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "v2.3.6"


async def test_slow_firmware_catalog_does_not_block_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
) -> None:
    """Test local entities load while the firmware catalog is pending."""
    catalog_ready = asyncio.Event()
    get_firmware = mock_smlight_client.get_firmware_version.side_effect

    async def slow_catalog(*args: object, **kwargs: object) -> list[Firmware]:
        await catalog_ready.wait()
        return get_firmware(*args, **kwargs)

    mock_smlight_client.get_firmware_version.side_effect = slow_catalog
    entry = await setup_integration(hass, mock_config_entry, wait_for_background=False)

    assert entry.state is ConfigEntryState.LOADED
    state = hass.states.get("sensor.mock_title_core_chip_temp")
    assert state is not None
    assert state.state != STATE_UNAVAILABLE
    state = hass.states.get("update.mock_title_core_firmware")
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "v2.3.6"

    catalog_ready.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("update.mock_title_core_firmware")
    assert state is not None
    assert state.state == STATE_ON


async def test_unload_cancels_firmware_catalog(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
) -> None:
    """Test unloading cancels a pending background firmware refresh."""
    catalog_started = asyncio.Event()
    catalog_cancelled = asyncio.Event()

    async def pending_catalog(*args: object, **kwargs: object) -> list[Firmware]:
        catalog_started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            catalog_cancelled.set()
            raise
        return []

    mock_smlight_client.get_firmware_version.side_effect = pending_catalog
    entry = await setup_integration(hass, mock_config_entry, wait_for_background=False)
    await catalog_started.wait()

    assert entry.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED
    assert catalog_cancelled.is_set()
    mock_smlight_client.get_firmware_version.assert_awaited_once()


@pytest.mark.parametrize("error", [SmlightConnectionError, SmlightAuthError])
async def test_update_failed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    error: SmlightError,
) -> None:
    """Test update failed due to error."""

    await setup_integration(hass, mock_config_entry)
    entity = hass.states.get("sensor.mock_title_core_chip_temp")
    assert entity.state is not STATE_UNAVAILABLE

    mock_smlight_client.get_info.side_effect = error

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    entity = hass.states.get("sensor.mock_title_core_chip_temp")
    assert entity is not None
    assert entity.state == STATE_UNAVAILABLE


async def test_device_info(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test device registry information."""
    entry = await setup_integration(hass, mock_config_entry)

    device_entry = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, entry.unique_id), entry.entry_id
    )
    assert device_entry is not None
    assert device_entry == snapshot


async def test_device_legacy_firmware(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    issue_registry: IssueRegistry,
) -> None:
    """Test device setup for old firmware version that dont support required API."""
    LEGACY_VERSION = "v0.9.9"
    mock_smlight_client.get_sensors.side_effect = SmlightError
    mock_smlight_client.get_info.side_effect = None
    mock_smlight_client.get_info.return_value = Info(
        legacy_api=2, sw_version=LEGACY_VERSION, MAC="AA:BB:CC:DD:EE:FF"
    )
    entry = await setup_integration(hass, mock_config_entry)

    assert entry.unique_id == "aa:bb:cc:dd:ee:ff"

    device_entry = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, entry.unique_id), entry.entry_id
    )
    assert LEGACY_VERSION in device_entry.sw_version

    issue = issue_registry.async_get_issue(
        domain=DOMAIN, issue_id=f"unsupported_firmware_{entry.entry_id}"
    )
    assert issue is not None
    assert issue.domain == DOMAIN
    assert issue.translation_key == "unsupported_firmware"
    assert issue.config_entry_id == entry.entry_id
    assert issue.translation_placeholders == {"name": entry.title}


async def test_legacy_firmware_issue_per_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    issue_registry: IssueRegistry,
) -> None:
    """Test each entry gets its own legacy firmware issue, removed with the entry."""
    mock_smlight_client.get_info.side_effect = None
    mock_smlight_client.get_info.return_value = Info(
        legacy_api=2, sw_version="v0.9.9", MAC="AA:BB:CC:DD:EE:FF"
    )
    other_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Other SLZB",
        data=mock_config_entry.data,
        unique_id="aa:bb:cc:dd:ee:00",
    )
    await setup_integration(hass, mock_config_entry)
    mock_smlight_client.get_info.return_value = Info(
        legacy_api=2, sw_version="v0.9.9", MAC="AA:BB:CC:DD:EE:00"
    )
    await setup_integration(hass, other_entry)

    for entry in (mock_config_entry, other_entry):
        issue = issue_registry.async_get_issue(
            DOMAIN, f"unsupported_firmware_{entry.entry_id}"
        )
        assert issue is not None
        assert issue.config_entry_id == entry.entry_id
        assert issue.translation_placeholders == {"name": entry.title}

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert {
        issue_id for domain, issue_id in issue_registry.issues if domain == DOMAIN
    } == {f"unsupported_firmware_{other_entry.entry_id}"}


async def test_legacy_firmware_issue_deleted_after_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    issue_registry: IssueRegistry,
) -> None:
    """Test the legacy firmware issue is deleted once the firmware is updated."""
    default_get_info = mock_smlight_client.get_info.side_effect
    mock_smlight_client.get_info.side_effect = None
    mock_smlight_client.get_info.return_value = Info(
        legacy_api=2, sw_version="v0.9.9", MAC="AA:BB:CC:DD:EE:FF"
    )
    await setup_integration(hass, mock_config_entry)
    issue_id = f"unsupported_firmware_{mock_config_entry.entry_id}"
    assert (DOMAIN, issue_id) in issue_registry.issues

    mock_smlight_client.get_info.side_effect = default_get_info
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert (DOMAIN, issue_id) not in issue_registry.issues


async def test_async_execute_command_auth_failed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ultima_client: MagicMock,
) -> None:
    """Test action handles authentication error."""
    mock_ultima_client.actions.ambilight.side_effect = SmlightAuthError

    await setup_integration(hass, mock_config_entry)

    entity_id = "light.mock_title_ambilight"

    with pytest.raises(ConfigEntryAuthFailed):
        await hass.services.async_call(
            "light",
            "turn_on",
            {"entity_id": entity_id},
            blocking=True,
        )

    progress = [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["handler"] == DOMAIN and flow["context"].get("source") == "reauth"
    ]
    assert len(progress) == 1
    assert progress[0]["step_id"] == "reauth_confirm"
    assert progress[0]["context"]["unique_id"] == "aa:bb:cc:dd:ee:ff"


async def test_setup_retry_other_device_at_host(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    issue_registry: IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test another device at the configured host is not added to the entry."""
    get_info = mock_smlight_client.get_info.side_effect
    mock_smlight_client.get_info.side_effect = lambda: replace(
        get_info(), MAC="AA:BB:CC:11:22:33", legacy_api=2
    )

    entry = await setup_integration(hass, mock_config_entry)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_key == "unexpected_device"
    assert not dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert not issue_registry.issues

    mock_smlight_client.get_info.side_effect = get_info
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert [device.connections for device in devices] == [
        {(dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:ff")}
    ]


@pytest.mark.parametrize(
    "polled_entity_id",
    [
        pytest.param("sensor.mock_title_core_chip_temp", id="data"),
        pytest.param("update.mock_title_core_firmware", id="firmware"),
    ],
)
async def test_other_device_at_host_after_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    polled_entity_id: str,
) -> None:
    """Test the entry is unloaded while another device answers at the host."""
    assert await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    entry = await setup_integration(hass, mock_config_entry)
    entity_ids = ("sensor.mock_title_core_chip_temp", "update.mock_title_core_firmware")
    for entity_id in entity_ids:
        assert (state := hass.states.get(entity_id))
        assert state.state != STATE_UNAVAILABLE

    get_info = mock_smlight_client.get_info.side_effect
    mock_smlight_client.get_info.side_effect = lambda: replace(
        get_info(), MAC="AA:BB:CC:11:22:33"
    )
    get_sensors = mock_smlight_client.get_sensors.side_effect
    mock_smlight_client.get_sensors.side_effect = SmlightAuthError
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: polled_entity_id},
        blocking=True,
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_key == "unexpected_device"
    for entity_id in entity_ids:
        assert (state := hass.states.get(entity_id))
        assert state.state == STATE_UNAVAILABLE

    mock_smlight_client.get_info.side_effect = get_info
    mock_smlight_client.get_sensors.side_effect = get_sensors
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    for entity_id in entity_ids:
        assert (state := hass.states.get(entity_id))
        assert state.state != STATE_UNAVAILABLE
