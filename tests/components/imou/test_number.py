"""Tests for Imou number platform."""

from datetime import timedelta
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
from pyimouapi.const import PARAM_STATE, PARAM_STATUS
from pyimouapi.exceptions import ImouException, InvalidAppIdOrSecretException
from pyimouapi.ha_device import DeviceStatus, ImouHaDevice
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.imou.const import PARAM_COUNT_DOWN_SWITCH
from homeassistant.components.imou.coordinator import SCAN_INTERVAL
from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .const import UNKNOWN_TEXT_KEY, create_online_device, number_mock_devices


async def _apply_set_text_value(
    device: ImouHaDevice, text_type: str, text_value: str
) -> None:
    """Simulate the vendor API updating text state after a command."""
    device.texts[text_type][PARAM_STATE] = text_value


@pytest.mark.parametrize("platforms", [[Platform.NUMBER]], indirect=True)
@pytest.mark.parametrize("imou_mock_devices", [number_mock_devices], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_number_entities_snapshot(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Snapshot number entities created from the mock device list."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize("platforms", [[Platform.NUMBER]], indirect=True)
@pytest.mark.parametrize(
    "imou_mock_devices",
    [
        [
            create_online_device(
                "d1",
                "Device 1",
                button_keys=(),
                texts={
                    UNKNOWN_TEXT_KEY: {PARAM_STATE: "1"},
                    PARAM_COUNT_DOWN_SWITCH: {PARAM_STATE: "10"},
                },
            )
        ]
    ],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_setup_ignores_unknown_text_types(
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Unknown text keys from the API are not turned into entities."""
    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    number_entries = [entry for entry in entries if entry.domain == NUMBER_DOMAIN]
    assert len(number_entries) == 1
    assert number_entries[0].translation_key == PARAM_COUNT_DOWN_SWITCH


@pytest.mark.parametrize("platforms", [[Platform.NUMBER]], indirect=True)
@pytest.mark.parametrize("imou_mock_devices", [number_mock_devices], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_set_value_via_service(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
) -> None:
    """Setting the countdown calls the vendor library through the coordinator."""
    mock_imou_ha_device_manager.async_set_text_value.side_effect = _apply_set_text_value
    entity_id = entity_registry.async_get_entity_id(
        NUMBER_DOMAIN, "imou", f"d1${PARAM_COUNT_DOWN_SWITCH}"
    )
    assert entity_id is not None

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: 30},
        blocking=True,
    )

    mock_imou_ha_device_manager.async_set_text_value.assert_awaited_once()
    assert hass.states.get(entity_id).state == "30.0"


@pytest.mark.parametrize("platforms", [[Platform.NUMBER]], indirect=True)
@pytest.mark.parametrize("imou_mock_devices", [number_mock_devices], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_set_value_service_propagates_api_error(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
) -> None:
    """A refused set_value raises a translated HomeAssistantError."""
    mock_imou_ha_device_manager.async_set_text_value.side_effect = ImouException(
        "rejected"
    )
    entity_id = entity_registry.async_get_entity_id(
        NUMBER_DOMAIN, "imou", f"d1${PARAM_COUNT_DOWN_SWITCH}"
    )
    assert entity_id is not None

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: 5},
            blocking=True,
        )

    assert err.value.translation_key == "set_text_value_failed"


@pytest.mark.parametrize("platforms", [[Platform.NUMBER]], indirect=True)
@pytest.mark.parametrize("imou_mock_devices", [number_mock_devices], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_set_value_invalid_auth_starts_reauth(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
) -> None:
    """Invalid credentials while setting a value start reauthentication."""
    mock_imou_ha_device_manager.async_set_text_value.side_effect = (
        InvalidAppIdOrSecretException("bad")
    )
    entity_id = entity_registry.async_get_entity_id(
        NUMBER_DOMAIN, "imou", f"d1${PARAM_COUNT_DOWN_SWITCH}"
    )
    assert entity_id is not None

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: 5},
            blocking=True,
        )

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert any(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


@pytest.mark.parametrize("platforms", [[Platform.NUMBER]], indirect=True)
@pytest.mark.parametrize("imou_mock_devices", [number_mock_devices], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_countdown_unavailable_when_device_offline(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Countdown becomes unavailable when the plug goes offline."""
    entity_id = entity_registry.async_get_entity_id(
        NUMBER_DOMAIN, "imou", f"d1${PARAM_COUNT_DOWN_SWITCH}"
    )
    assert entity_id is not None

    async def set_devices_offline(devices: list[ImouHaDevice]) -> set[str]:
        for device in devices:
            device._sensors[PARAM_STATUS] = {PARAM_STATE: DeviceStatus.OFFLINE.value}
        return set()

    mock_imou_ha_device_manager.async_update_devices_status.side_effect = (
        set_devices_offline
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE


@pytest.mark.parametrize("platforms", [[Platform.NUMBER]], indirect=True)
@pytest.mark.parametrize("imou_mock_devices", [number_mock_devices], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_countdown_ticks_down_locally(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Remaining minutes decrease on this Home Assistant between cloud polls."""
    mock_imou_ha_device_manager.async_set_text_value.side_effect = _apply_set_text_value
    entity_id = entity_registry.async_get_entity_id(
        NUMBER_DOMAIN, "imou", f"d1${PARAM_COUNT_DOWN_SWITCH}"
    )
    assert entity_id is not None

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: 3},
        blocking=True,
    )
    assert hass.states.get(entity_id).state == "3.0"

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "2.0"

    # Keep cloud at 0 so a status poll cannot revive the timer after it expires.
    mock_config_entry.runtime_data.devices_by_key["d1"].texts[PARAM_COUNT_DOWN_SWITCH][
        PARAM_STATE
    ] = "0"
    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == "0.0"


@pytest.mark.parametrize("platforms", [[Platform.NUMBER]], indirect=True)
@pytest.mark.parametrize("imou_mock_devices", [number_mock_devices], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_countdown_cancel_via_service(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
) -> None:
    """Setting 0 clears the local countdown."""
    mock_imou_ha_device_manager.async_set_text_value.side_effect = _apply_set_text_value
    entity_id = entity_registry.async_get_entity_id(
        NUMBER_DOMAIN, "imou", f"d1${PARAM_COUNT_DOWN_SWITCH}"
    )
    assert entity_id is not None

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: 10},
        blocking=True,
    )
    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: 0},
        blocking=True,
    )
    assert hass.states.get(entity_id).state == "0.0"


@pytest.mark.parametrize("platforms", [[Platform.NUMBER]], indirect=True)
@pytest.mark.parametrize("imou_mock_devices", [number_mock_devices], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_write_during_poll_keeps_local_countdown(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A write during an in-flight status poll must not be overwritten by stale data."""
    mock_imou_ha_device_manager.async_set_text_value.side_effect = _apply_set_text_value
    entity_id = entity_registry.async_get_entity_id(
        NUMBER_DOMAIN, "imou", f"d1${PARAM_COUNT_DOWN_SWITCH}"
    )
    assert entity_id is not None
    device = mock_config_entry.runtime_data.devices_by_key["d1"]

    async def write_then_return_stale(devices: list[ImouHaDevice]) -> set[str]:
        # Poll already captured write revisions; set_value bumps the revision.
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: 30},
            blocking=True,
        )
        device.texts[PARAM_COUNT_DOWN_SWITCH][PARAM_STATE] = "0"
        return set()

    mock_imou_ha_device_manager.async_update_devices_status.side_effect = (
        write_then_return_stale
    )

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == "30.0"


@pytest.mark.parametrize("platforms", [[Platform.NUMBER]], indirect=True)
@pytest.mark.parametrize("imou_mock_devices", [number_mock_devices], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_unload_clears_countdown_timers(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
) -> None:
    """Unloading the entry cancels local countdown timers."""
    mock_imou_ha_device_manager.async_set_text_value.side_effect = _apply_set_text_value
    entity_id = hass.states.async_all("number")[0].entity_id
    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: 20},
        blocking=True,
    )
    tracker = mock_config_entry.runtime_data.countdown
    assert tracker.tracks("d1")

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert not tracker.tracks("d1")


@pytest.mark.parametrize("platforms", [[Platform.NUMBER]], indirect=True)
@pytest.mark.parametrize("imou_mock_devices", [number_mock_devices], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_countdown_cleared_when_device_leaves_account(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A plug that leaves the account does not keep a local countdown running."""
    mock_imou_ha_device_manager.async_set_text_value.side_effect = _apply_set_text_value
    entity_id = entity_registry.async_get_entity_id(
        NUMBER_DOMAIN, "imou", f"d1${PARAM_COUNT_DOWN_SWITCH}"
    )
    assert entity_id is not None
    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: 20},
        blocking=True,
    )
    mock_imou_ha_device_manager.async_get_devices.return_value = []

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    tracker = mock_config_entry.runtime_data.countdown
    assert hass.states.get(entity_id) is None
    assert not tracker.tracks("d1")

    freezer.tick(timedelta(minutes=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert not tracker.tracks("d1")


@pytest.mark.parametrize("platforms", [[Platform.NUMBER]], indirect=True)
@pytest.mark.parametrize("imou_mock_devices", [number_mock_devices], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_countdown_reset_between_ticks_follows_new_minute(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Replacing a countdown mid-minute publishes the next drop on the new clock."""
    mock_imou_ha_device_manager.async_set_text_value.side_effect = _apply_set_text_value
    entity_id = entity_registry.async_get_entity_id(
        NUMBER_DOMAIN, "imou", f"d1${PARAM_COUNT_DOWN_SWITCH}"
    )
    assert entity_id is not None

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: 3},
        blocking=True,
    )
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: 3},
        blocking=True,
    )
    assert hass.states.get(entity_id).state == "3.0"

    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "2.0"
