"""Tests for the Imou init."""

from unittest.mock import AsyncMock, MagicMock

from freezegun.api import FrozenDateTimeFactory
from pyimouapi.const import PARAM_STATE, PARAM_STATUS
from pyimouapi.exceptions import ImouException, InvalidAppIdOrSecretException
from pyimouapi.ha_device import DeviceStatus, ImouHaDevice
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.imou import async_remove_config_entry_device
from homeassistant.components.imou.button import PARAM_MUTE, PARAM_PTZ_UP
from homeassistant.components.imou.const import DOMAIN
from homeassistant.components.imou.coordinator import SCAN_INTERVAL
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import create_offline_device, create_online_device, default_mock_devices

EXPECTED_TRANSLATION_KEYS = {
    "mute": PARAM_MUTE,
    "camera_sd": "camera_sd",
    "camera_hd": "camera_hd",
    "status": PARAM_STATUS,
}


@pytest.mark.usefixtures("init_integration")
async def test_setup_and_unload_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test loading and unloading the config entry."""
    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    ("exception", "expected_state", "translation_key"),
    [
        (
            InvalidAppIdOrSecretException("bad credentials"),
            ConfigEntryState.SETUP_ERROR,
            "invalid_auth",
        ),
        (
            ImouException("cloud failure"),
            ConfigEntryState.SETUP_RETRY,
            "fetch_devices_failed",
        ),
        (
            ImouException("OP1013:monthly quota exceeded"),
            ConfigEntryState.SETUP_RETRY,
            "quota_exceeded",
        ),
        (TimeoutError("timeout"), ConfigEntryState.SETUP_RETRY, "update_timeout"),
    ],
)
@pytest.mark.usefixtures("mock_imou_openapi_client", "mock_imou_ha_device_manager")
async def test_setup_entry_exceptions(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: AsyncMock,
    exception: Exception,
    expected_state: ConfigEntryState,
    translation_key: str,
) -> None:
    """Test the coordinator errors while listing devices during setup."""
    mock_imou_ha_device_manager.async_get_devices.side_effect = exception
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is expected_state
    assert mock_config_entry.error_reason_translation_domain == DOMAIN
    assert mock_config_entry.error_reason_translation_key == translation_key


@pytest.mark.usefixtures("init_integration")
async def test_device_registry_identifiers(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Device registry uses channel-aware identifiers from the default mock devices."""
    devices = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert len(devices) == 1
    assert (DOMAIN, "d1") in devices[0].identifiers


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "dev-1",
                "Cam",
                channel_id="ch9",
                button_keys=(PARAM_MUTE,),
            ),
            create_online_device(
                "dev-1",
                "Cam",
                channel_id="ch10",
                button_keys=(PARAM_MUTE,),
            ),
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_multiple_channels_create_separate_devices(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Each channel gets its own device and button entities in the registries."""
    devices = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    devices_by_key = {next(iter(device.identifiers))[1]: device for device in devices}
    assert set(devices_by_key) == {"dev-1", "dev-1_ch9", "dev-1_ch10"}
    parent = devices_by_key["dev-1"]
    assert parent.name == "Cam"
    assert parent.via_device_id is None
    assert devices_by_key["dev-1_ch9"].via_device_id == parent.id
    assert devices_by_key["dev-1_ch10"].via_device_id == parent.id

    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert len(entries) == 8
    assert {entry.unique_id for entry in entries} == {
        "dev-1_ch9$mute",
        "dev-1_ch10$mute",
        "dev-1_ch9$camera_sd",
        "dev-1_ch9$camera_hd",
        "dev-1_ch10$camera_sd",
        "dev-1_ch10$camera_hd",
        "dev-1_ch9$status",
        "dev-1_ch10$status",
    }
    for entry in entries:
        device_key, entity_type = entry.unique_id.split("$", 1)
        assert entry.device_id == devices_by_key[device_key].id
        assert entry.translation_key == EXPECTED_TRANSLATION_KEYS[entity_type]


@pytest.mark.parametrize(
    "unique_id",
    [
        "dev-1_ch9$mute",
        "dev-1_ch10$mute",
        "dev-1_ch9$camera_sd",
        "dev-1_ch10$camera_sd",
        "dev-1_ch9$status",
        "dev-1_ch10$status",
    ],
)
@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "dev-1",
                "Cam",
                channel_id="ch9",
                button_keys=(PARAM_MUTE,),
            ),
            create_online_device(
                "dev-1",
                "Cam",
                channel_id="ch10",
                button_keys=(PARAM_MUTE,),
            ),
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_multiple_channels_enabled_entities_have_state(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    unique_id: str,
) -> None:
    """Enabled entities on multi-channel devices report a live state."""
    entry = next(
        registry_entry
        for registry_entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
        if registry_entry.unique_id == unique_id
    )
    state = hass.states.get(entry.entity_id)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE


@pytest.mark.parametrize("imou_mock_devices", [[]], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_coordinator_adds_entities_after_initial_empty_device_list(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Devices added after an empty first refresh still get entities via callbacks."""
    assert (
        len(
            er.async_entries_for_config_entry(
                entity_registry, mock_config_entry.entry_id
            )
        )
        == 0
    )

    mock_imou_ha_device_manager.async_get_devices.return_value = default_mock_devices()
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert len(entries) == 4
    assert {entry.unique_id for entry in entries} == {
        "d1$status",
        "d1$mute",
        "d1$ptz_up",
        "d1$restart_device",
    }


@pytest.mark.usefixtures("init_integration")
async def test_coordinator_adds_entities_for_new_device(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """A device added to the Imou account is discovered on the next coordinator refresh."""
    assert (
        len(
            er.async_entries_for_config_entry(
                entity_registry, mock_config_entry.entry_id
            )
        )
        == 4
    )

    mock_imou_ha_device_manager.async_get_devices.return_value = [
        *default_mock_devices(),
        create_online_device("d2", "Device 2", button_keys=(PARAM_PTZ_UP,)),
    ]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert len(entries) == 6
    assert "d2$ptz_up" in {entry.unique_id for entry in entries}
    ptz_entry = next(entry for entry in entries if entry.unique_id == "d2$ptz_up")
    assert hass.states.get(ptz_entry.entity_id).state != STATE_UNAVAILABLE

    devices = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert len(devices) == 2
    device_keys = {next(iter(device.identifiers))[1] for device in devices}
    assert device_keys == {"d1", "d2"}


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device("d1", "Device 1", button_keys=(PARAM_MUTE,)),
            create_online_device("d2", "Device 2", button_keys=(PARAM_PTZ_UP,)),
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_coordinator_removes_device_updates_registries(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """A removed device is dropped from the device and entity registries."""
    assert (
        len(
            dr.async_entries_for_config_entry(
                device_registry, mock_config_entry.entry_id
            )
        )
        == 2
    )
    entries_before = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert {entry.unique_id for entry in entries_before} == {
        "d1$mute",
        "d1$status",
        "d2$ptz_up",
        "d2$status",
    }

    mock_imou_ha_device_manager.async_get_devices.return_value = default_mock_devices()
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    devices = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert len(devices) == 1
    assert (DOMAIN, "d1") in devices[0].identifiers

    entries_after = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert {entry.unique_id for entry in entries_after} == {"d1$mute", "d1$status"}
    mute_entry = next(entry for entry in entries_after if entry.unique_id == "d1$mute")
    assert hass.states.get(mute_entry.entity_id).state != STATE_UNAVAILABLE


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "d1",
                "Device 1",
                button_keys=(PARAM_MUTE,),
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_offline_device_marked_unavailable_after_refresh(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """An offline device reported on refresh marks button entities unavailable."""
    mute_entry = next(
        entry
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
        if entry.unique_id == "d1$mute"
    )
    assert hass.states.get(mute_entry.entity_id).state != STATE_UNAVAILABLE

    async def set_devices_offline(devices: list[ImouHaDevice]) -> None:
        for device in devices:
            device._sensors[PARAM_STATUS] = {PARAM_STATE: DeviceStatus.OFFLINE.value}

    mock_imou_ha_device_manager.async_update_devices_status.side_effect = (
        set_devices_offline
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(mute_entry.entity_id).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("init_integration")
async def test_coordinator_update_fails_when_all_devices_fail(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """When every device status update fails, the coordinator update fails."""
    mute_entry = next(
        entry
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
        if entry.unique_id == "d1$mute"
    )
    assert hass.states.get(mute_entry.entity_id).state != STATE_UNAVAILABLE

    mock_imou_ha_device_manager.async_update_devices_status.side_effect = ImouException(
        "cloud failure"
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.runtime_data.last_update_success is False
    assert hass.states.get(mute_entry.entity_id).state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    "side_effect",
    [TimeoutError("timeout"), ImouException("cloud failure")],
)
@pytest.mark.usefixtures("init_integration")
async def test_coordinator_poll_list_devices_keeps_entry_loaded(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
    side_effect: Exception,
) -> None:
    """A later device-list failure leaves the entry loaded and entities unavailable."""
    mock_imou_ha_device_manager.async_get_devices.side_effect = side_effect
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("button.device_1_mute").state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("init_integration")
async def test_coordinator_poll_status_refresh_timeout_translation(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
) -> None:
    """A later status-refresh timeout leaves the entry loaded and entities unavailable."""
    mock_imou_ha_device_manager.async_update_devices_status.side_effect = TimeoutError(
        "timeout"
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("button.device_1_mute").state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("init_integration")
async def test_coordinator_status_refresh_invalid_auth(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
) -> None:
    """Invalid credentials during status refresh start reauthentication."""
    mock_imou_ha_device_manager.async_update_devices_status.side_effect = (
        InvalidAppIdOrSecretException("bad credentials")
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert any(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_offline_device(
                "d1",
                "Device 1",
                button_keys=(PARAM_MUTE,),
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_offline_device_unavailable_at_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """An offline device marks button entities unavailable via the state machine."""
    mute_entry = next(
        entry
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
        if entry.unique_id == "d1$mute"
    )
    assert hass.states.get(mute_entry.entity_id).state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device("d1", "Device 1", button_keys=(PARAM_MUTE,)),
            create_online_device("d2", "Device 2", button_keys=(PARAM_PTZ_UP,)),
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_remove_config_entry_device_rejects_active_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Devices still on the account cannot be removed manually."""
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "d1"), mock_config_entry.entry_id
    )
    assert device is not None
    assert not await async_remove_config_entry_device(hass, mock_config_entry, device)


@pytest.mark.parametrize(
    "imou_mock_devices",
    [[create_online_device("d1", "Device 1", button_keys=(PARAM_MUTE,))]],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_remove_config_entry_device_allows_stale_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Devices no longer on the account can be removed manually."""
    stale_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "ghost")},
        name="Removed gateway",
        manufacturer="Imou",
        model="Test",
    )
    assert await async_remove_config_entry_device(hass, mock_config_entry, stale_device)


@pytest.mark.parametrize(
    "imou_mock_devices",
    [[create_online_device("dev-1", "Single lens", channel_id="0")]],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_single_channel_device_has_no_parent_row(
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A single-channel camera stays one flat device with no parent row."""
    devices = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert len(devices) == 1
    assert (DOMAIN, "dev-1_0") in devices[0].identifiers
    assert devices[0].via_device_id is None


@pytest.mark.parametrize(
    ("gateway_channel_id", "expected_gateway_key"),
    [(None, "gw-1"), ("0", "gw-1_0")],
)
@pytest.mark.usefixtures("mock_imou_openapi_client", "mock_imou_ha_device_manager")
async def test_accessory_linked_to_gateway(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
    device_registry: dr.DeviceRegistry,
    gateway_channel_id: str | None,
    expected_gateway_key: str,
) -> None:
    """An accessory paired to a gateway links to that gateway even if listed first."""
    mock_imou_ha_device_manager.async_get_devices.return_value = [
        create_online_device("acc-1", "Door contact", parent_device_id="gw-1"),
        create_online_device("gw-1", "Hub", channel_id=gateway_channel_id),
    ]
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    gateway = device_registry.async_get_device_by_identifier(
        (DOMAIN, expected_gateway_key), mock_config_entry.entry_id
    )
    accessory = device_registry.async_get_device_by_identifier(
        (DOMAIN, "acc-1"), mock_config_entry.entry_id
    )
    assert gateway is not None
    assert accessory is not None
    assert accessory.via_device_id == gateway.id


@pytest.mark.parametrize(
    "imou_mock_devices",
    [[create_online_device("acc-1", "Door contact", parent_device_id="gw-missing")]],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_accessory_without_gateway_stays_flat(
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """An accessory whose gateway is absent stays unlinked without error."""
    accessory = device_registry.async_get_device_by_identifier(
        (DOMAIN, "acc-1"), mock_config_entry.entry_id
    )
    assert accessory is not None
    assert accessory.via_device_id is None


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "dev-1", "Dual cam", channel_id="0", channel_name="Fixed lens"
            ),
            create_online_device(
                "dev-1", "Dual cam", channel_id="1", channel_name="PTZ lens"
            ),
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_multi_channel_parent_device_cannot_be_removed_while_active(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """The parent row of an active multi-channel device cannot be manually deleted."""
    parent = device_registry.async_get_device_by_identifier(
        (DOMAIN, "dev-1"), mock_config_entry.entry_id
    )
    assert parent is not None
    assert not await async_remove_config_entry_device(hass, mock_config_entry, parent)


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "dev-1", "Dual cam", channel_id="0", channel_name="Fixed lens"
            ),
            create_online_device(
                "dev-1", "Dual cam", channel_id="1", channel_name="PTZ lens"
            ),
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_removing_multi_channel_device_cleans_up_parent_row(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Removing a multi-channel device from the account also drops its parent row."""
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "dev-1"), mock_config_entry.entry_id
        )
        is not None
    )

    mock_imou_ha_device_manager.async_get_devices.return_value = []
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        dr.async_entries_for_config_entry(device_registry, mock_config_entry.entry_id)
        == []
    )


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "dev-1", "Dual cam", channel_id="0", channel_name="Fixed lens"
            ),
            create_online_device(
                "dev-1", "Dual cam", channel_id="1", channel_name="PTZ lens"
            ),
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_dropping_to_single_channel_removes_parent_and_unlinks(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """When only one channel remains, the synthetic parent row is removed."""
    mock_imou_ha_device_manager.async_get_devices.return_value = [
        create_online_device(
            "dev-1", "Dual cam", channel_id="0", channel_name="Fixed lens"
        )
    ]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "dev-1"), mock_config_entry.entry_id
        )
        is None
    )
    remaining = device_registry.async_get_device_by_identifier(
        (DOMAIN, "dev-1_0"), mock_config_entry.entry_id
    )
    assert remaining is not None
    assert remaining.via_device_id is None


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "dev-1", "Dual cam", channel_id="0", channel_name="Fixed lens"
            ),
            create_online_device("acc-1", "Door contact", parent_device_id="gw-1"),
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_later_poll_links_newly_discovered_parents(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A second channel or a newly added gateway links existing rows on refresh."""
    mock_imou_ha_device_manager.async_get_devices.return_value = [
        create_online_device(
            "dev-1", "Dual cam", channel_id="0", channel_name="Fixed lens"
        ),
        create_online_device(
            "dev-1", "Dual cam", channel_id="1", channel_name="PTZ lens"
        ),
        create_online_device("acc-1", "Door contact", parent_device_id="gw-1"),
        create_online_device("gw-1", "Hub"),
    ]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    parent = device_registry.async_get_device_by_identifier(
        (DOMAIN, "dev-1"), mock_config_entry.entry_id
    )
    ch0 = device_registry.async_get_device_by_identifier(
        (DOMAIN, "dev-1_0"), mock_config_entry.entry_id
    )
    ch1 = device_registry.async_get_device_by_identifier(
        (DOMAIN, "dev-1_1"), mock_config_entry.entry_id
    )
    gateway = device_registry.async_get_device_by_identifier(
        (DOMAIN, "gw-1"), mock_config_entry.entry_id
    )
    accessory = device_registry.async_get_device_by_identifier(
        (DOMAIN, "acc-1"), mock_config_entry.entry_id
    )
    assert parent is not None
    assert ch0 is not None
    assert ch1 is not None
    assert gateway is not None
    assert accessory is not None
    assert ch0.via_device_id == parent.id
    assert ch1.via_device_id == parent.id
    assert accessory.via_device_id == gateway.id


@pytest.mark.parametrize("include_gateway", [True, False])
@pytest.mark.usefixtures("mock_imou_openapi_client", "mock_imou_ha_device_manager")
async def test_multi_channel_accessory_groups_under_synthetic_parent(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
    device_registry: dr.DeviceRegistry,
    include_gateway: bool,
) -> None:
    """Multi-channel accessories group under their own synthetic parent."""
    devices = [
        create_online_device(
            "acc-1",
            "Multi accessory",
            channel_id="0",
            channel_name="Channel 0",
            parent_device_id="gw-1",
        ),
        create_online_device(
            "acc-1",
            "Multi accessory",
            channel_id="1",
            channel_name="Channel 1",
            parent_device_id="gw-1",
        ),
    ]
    if include_gateway:
        devices.append(create_online_device("gw-1", "Hub"))

    mock_imou_ha_device_manager.async_get_devices.return_value = devices
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    parent = device_registry.async_get_device_by_identifier(
        (DOMAIN, "acc-1"), mock_config_entry.entry_id
    )
    ch0 = device_registry.async_get_device_by_identifier(
        (DOMAIN, "acc-1_0"), mock_config_entry.entry_id
    )
    ch1 = device_registry.async_get_device_by_identifier(
        (DOMAIN, "acc-1_1"), mock_config_entry.entry_id
    )
    assert parent is not None
    assert ch0 is not None
    assert ch1 is not None
    assert ch0.via_device_id == parent.id
    assert ch1.via_device_id == parent.id
    if include_gateway:
        gateway = device_registry.async_get_device_by_identifier(
            (DOMAIN, "gw-1"), mock_config_entry.entry_id
        )
        assert gateway is not None
        assert parent.via_device_id == gateway.id
    else:
        assert parent.via_device_id is None


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "dev-1", "Dual cam", channel_id="0", channel_name="Fixed lens"
            ),
            create_online_device(
                "dev-1", "Dual cam", channel_id="1", channel_name="PTZ lens"
            ),
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_reload_removes_stale_synthetic_parent_after_losing_channel(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Reloading after a camera loses a channel drops its persisted synthetic parent."""
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "dev-1"), mock_config_entry.entry_id
        )
        is not None
    )

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_imou_ha_device_manager.async_get_devices.return_value = [
        create_online_device(
            "dev-1", "Dual cam", channel_id="0", channel_name="Fixed lens"
        )
    ]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "dev-1"), mock_config_entry.entry_id
        )
        is None
    )
    remaining = device_registry.async_get_device_by_identifier(
        (DOMAIN, "dev-1_0"), mock_config_entry.entry_id
    )
    assert remaining is not None
    assert remaining.via_device_id is None


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device("gw-1", "Hub 1"),
            create_online_device("gw-2", "Hub 2"),
            create_online_device(
                "acc-1",
                "Door contact",
                parent_device_id="gw-1",
                parent_product_id="prod-gw-1",
            ),
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_re_pairing_accessory_between_gateways_updates_via_device(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Re-pairing an accessory to another gateway refreshes parent ids and identity."""
    gw1 = device_registry.async_get_device_by_identifier(
        (DOMAIN, "gw-1"), mock_config_entry.entry_id
    )
    gw2 = device_registry.async_get_device_by_identifier(
        (DOMAIN, "gw-2"), mock_config_entry.entry_id
    )
    acc_before = device_registry.async_get_device_by_identifier(
        (DOMAIN, "acc-1"), mock_config_entry.entry_id
    )
    assert gw1 is not None
    assert gw2 is not None
    assert acc_before is not None
    assert acc_before.via_device_id == gw1.id

    retained_device = mock_config_entry.runtime_data.get_device("acc-1")
    assert retained_device is not None
    assert retained_device.parent_product_id == "prod-gw-1"

    mock_imou_ha_device_manager.async_get_devices.return_value = [
        create_online_device("gw-1", "Hub 1"),
        create_online_device("gw-2", "Hub 2"),
        create_online_device(
            "acc-1",
            "Front door contact",
            parent_device_id="gw-2",
            parent_product_id="prod-gw-2",
        ),
    ]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    acc_after = device_registry.async_get_device_by_identifier(
        (DOMAIN, "acc-1"), mock_config_entry.entry_id
    )
    assert acc_after is not None
    assert acc_after.via_device_id == gw2.id
    assert acc_after.name == "Front door contact"
    # Existing ImouHaDevice instance is retained while parent/identity metadata sync.
    assert mock_config_entry.runtime_data.get_device("acc-1") is retained_device
    assert retained_device.parent_device_id == "gw-2"
    assert retained_device.parent_product_id == "prod-gw-2"

    # Unpairing from any gateway clears via_device_id and parent_product_id.
    mock_imou_ha_device_manager.async_get_devices.return_value = [
        create_online_device("gw-1", "Hub 1"),
        create_online_device("gw-2", "Hub 2"),
        create_online_device("acc-1", "Front door contact"),
    ]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    acc_unlinked = device_registry.async_get_device_by_identifier(
        (DOMAIN, "acc-1"), mock_config_entry.entry_id
    )
    assert acc_unlinked is not None
    assert acc_unlinked.via_device_id is None
    assert retained_device.parent_product_id == ""


@pytest.mark.usefixtures("mock_imou_openapi_client", "mock_imou_ha_device_manager")
async def test_multi_channel_accessory_under_parented_gateway(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A multi-channel accessory links to a gateway that itself has a parent."""
    mock_imou_ha_device_manager.async_get_devices.return_value = [
        create_online_device(
            "acc-1",
            "Multi accessory",
            channel_id="0",
            channel_name="Channel 0",
            parent_device_id="sub-gw",
        ),
        create_online_device(
            "acc-1",
            "Multi accessory",
            channel_id="1",
            channel_name="Channel 1",
            parent_device_id="sub-gw",
        ),
        create_online_device(
            "sub-gw", "Sub hub", channel_id="0", parent_device_id="root-gw"
        ),
        create_online_device("root-gw", "Root hub"),
    ]
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    root_gw = device_registry.async_get_device_by_identifier(
        (DOMAIN, "root-gw"), mock_config_entry.entry_id
    )
    sub_gw = device_registry.async_get_device_by_identifier(
        (DOMAIN, "sub-gw_0"), mock_config_entry.entry_id
    )
    acc_parent = device_registry.async_get_device_by_identifier(
        (DOMAIN, "acc-1"), mock_config_entry.entry_id
    )
    acc_ch0 = device_registry.async_get_device_by_identifier(
        (DOMAIN, "acc-1_0"), mock_config_entry.entry_id
    )
    acc_ch1 = device_registry.async_get_device_by_identifier(
        (DOMAIN, "acc-1_1"), mock_config_entry.entry_id
    )
    assert root_gw is not None
    assert sub_gw is not None
    assert acc_parent is not None
    assert acc_ch0 is not None
    assert acc_ch1 is not None
    assert sub_gw.via_device_id == root_gw.id
    assert acc_parent.via_device_id == sub_gw.id
    assert acc_ch0.via_device_id == acc_parent.id
    assert acc_ch1.via_device_id == acc_parent.id


@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "dev-1", "Dual cam", channel_id="0", channel_name="Fixed lens"
            ),
            create_online_device(
                "dev-1", "Dual cam", channel_id="1", channel_name="PTZ lens"
            ),
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_reload_removes_stale_synthetic_parent_when_all_channels_removed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Reloading after all channels disappear removes the parent even with a helper."""
    parent = device_registry.async_get_device_by_identifier(
        (DOMAIN, "dev-1"), mock_config_entry.entry_id
    )
    assert parent is not None
    # A helper entity from another integration attached to the parent must not
    # block pruning the stale synthetic parent on reload.
    helper = entity_registry.async_get_or_create(
        "sensor", "template", "helper_on_parent", device_id=parent.id
    )

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_imou_ha_device_manager.async_get_devices.return_value = []
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "dev-1"), mock_config_entry.entry_id
        )
        is None
    )
    helper_after = entity_registry.async_get(helper.entity_id)
    assert helper_after is not None
    assert helper_after.device_id is None
