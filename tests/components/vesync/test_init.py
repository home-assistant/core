"""Tests for the init module."""

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, Mock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pyvesync import VeSync
from pyvesync.base_devices.fan_base import VeSyncFanBase
from pyvesync.utils.errors import (
    VeSyncAPIResponseError,
    VeSyncAPIStatusCodeError,
    VeSyncLoginError,
    VeSyncRateLimitError,
    VeSyncServerError,
    VeSyncTokenError,
)

from homeassistant.components.vesync import async_remove_config_entry_device
from homeassistant.components.vesync.const import (
    DOMAIN,
    UPDATE_INTERVAL_DEVICES,
    VS_DISCOVERY,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send


@pytest.mark.parametrize(
    ("exception", "expected_state"),
    [
        (VeSyncLoginError("Mock login failed"), ConfigEntryState.SETUP_ERROR),
        (VeSyncAPIResponseError("Mock login failed"), ConfigEntryState.SETUP_RETRY),
        (VeSyncServerError("Mock login failed"), ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_async_setup_entry_login_errors(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    exception: Exception,
    expected_state: ConfigEntryState,
) -> None:
    """Test setup handles different login errors appropriately."""
    manager.login = AsyncMock(side_effect=exception)

    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert manager.login.call_count == 1
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert config_entry.state is expected_state


@pytest.mark.parametrize("method", ["update", "check_firmware"])
@pytest.mark.parametrize(
    "exception",
    [
        VeSyncAPIResponseError("Mock error"),
        VeSyncAPIStatusCodeError("503"),
        VeSyncRateLimitError(),
        VeSyncServerError("Mock error"),
        VeSyncTokenError("Re-authentication failed"),
    ],
)
async def test_async_setup_entry_errors_after_login(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    method: str,
    exception: Exception,
) -> None:
    """Test setup is retried when a request after the login fails."""
    setattr(manager, method, AsyncMock(side_effect=exception))

    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_async_setup_entry__no_devices(
    hass: HomeAssistant, config_entry: ConfigEntry, manager: VeSync
) -> None:
    """Test setup connects to vesync and creates empty config when no devices."""
    with patch.object(hass.config_entries, "async_forward_entry_setups") as setups_mock:
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        # Assert platforms loaded
        await hass.async_block_till_done()
        assert setups_mock.call_count == 1
        assert setups_mock.call_args.args[0] == config_entry
        assert setups_mock.call_args.args[1] == [
            Platform.BINARY_SENSOR,
            Platform.BUTTON,
            Platform.FAN,
            Platform.HUMIDIFIER,
            Platform.LIGHT,
            Platform.NUMBER,
            Platform.SELECT,
            Platform.SENSOR,
            Platform.SWITCH,
            Platform.UPDATE,
        ]

    assert manager.login.call_count == 1


async def test_async_setup_entry__loads_fans(
    hass: HomeAssistant, config_entry: ConfigEntry, manager: VeSync, fan
) -> None:
    """Test setup connects to vesync and loads fan."""
    manager._dev_list["fans"].append(fan)

    with patch.object(hass.config_entries, "async_forward_entry_setups") as setups_mock:
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        # Assert platforms loaded
        await hass.async_block_till_done()
        assert setups_mock.call_count == 1
        assert setups_mock.call_args.args[0] == config_entry
        assert setups_mock.call_args.args[1] == [
            Platform.BINARY_SENSOR,
            Platform.BUTTON,
            Platform.FAN,
            Platform.HUMIDIFIER,
            Platform.LIGHT,
            Platform.NUMBER,
            Platform.SELECT,
            Platform.SENSOR,
            Platform.SWITCH,
            Platform.UPDATE,
        ]
    assert manager.login.call_count == 1


async def test_migrate_config_entry(
    hass: HomeAssistant,
    switch_old_id_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test migration of config entry. Only migrates switches to a new unique_id."""
    switch: er.RegistryEntry = entity_registry.async_get_or_create(
        domain="switch",
        platform="vesync",
        unique_id="switch",
        config_entry=switch_old_id_config_entry,
        suggested_object_id="switch",
    )

    humidifier: er.RegistryEntry = entity_registry.async_get_or_create(
        domain="humidifier",
        platform="vesync",
        unique_id="humidifier",
        config_entry=switch_old_id_config_entry,
        suggested_object_id="humidifier",
    )

    assert switch.unique_id == "switch"
    assert switch_old_id_config_entry.minor_version == 1
    assert humidifier.unique_id == "humidifier"

    await hass.config_entries.async_setup(switch_old_id_config_entry.entry_id)
    await hass.async_block_till_done()

    assert switch_old_id_config_entry.minor_version == 3

    migrated_switch = entity_registry.async_get(switch.entity_id)
    assert migrated_switch is not None
    assert migrated_switch.entity_id.startswith("switch")
    assert migrated_switch.unique_id == "switch-device_status"
    # Confirm humidifier was not impacted
    migrated_humidifier = entity_registry.async_get(humidifier.entity_id)
    assert migrated_humidifier is not None
    assert migrated_humidifier.unique_id == "humidifier"

    # Assert that entity exists in the switch domain
    switch_entities = [
        e for e in entity_registry.entities.values() if e.domain == "switch"
    ]
    assert len(switch_entities) == 3

    humidifier_entities = [
        e for e in entity_registry.entities.values() if e.domain == "humidifier"
    ]
    assert len(humidifier_entities) == 2
    assert switch_old_id_config_entry.version == 1
    assert switch_old_id_config_entry.unique_id == "TESTACCOUNTID"


async def test_async_remove_config_entry_device_positive(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry: ConfigEntry,
    manager: VeSync,
    fan,
) -> None:
    """Test removing a config entry from a device when no match is found."""

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    manager._dev_list["fans"].append(fan)

    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, "test_device")},
    )

    result = await async_remove_config_entry_device(hass, config_entry, device_entry)

    assert result is True


async def test_async_remove_config_entry_device_negative(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry: ConfigEntry,
    manager: VeSync,
    fan,
) -> None:
    """Test removing a config entry from a device when a match is found."""

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    manager._dev_list["fans"].append(fan)

    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, "fan")},
    )

    # Call the remove method
    result = await async_remove_config_entry_device(hass, config_entry, device_entry)

    # Assert it returns False (device matched)
    assert result is False


def _fan_entity(entity_registry: er.EntityRegistry, fan: Mock) -> str | None:
    return entity_registry.async_get_entity_id(Platform.FAN, DOMAIN, fan.cid)


async def test_new_device_added_automatically(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    fan: Mock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a device added to an account without devices shows up by itself."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    manager.get_devices = AsyncMock(
        side_effect=lambda: manager._dev_list["fans"].append(fan)
    )

    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_DEVICES - 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert manager.get_devices.call_count == 0

    freezer.tick(timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert manager.get_devices.call_count == 1
    assert _fan_entity(entity_registry, fan)


async def test_device_list_error_is_tried_again(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    fan: Mock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failed device list request does no harm and is tried again."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    manager.get_devices = AsyncMock(side_effect=VeSyncServerError("down"))
    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_DEVICES))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert config_entry.state is ConfigEntryState.LOADED
    assert not hass.config_entries.flow.async_progress()

    manager.get_devices = AsyncMock(
        side_effect=lambda: manager._dev_list["fans"].append(fan)
    )
    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_DEVICES))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _fan_entity(entity_registry, fan)


async def test_device_list_login_error_starts_reauth(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test rejected credentials while fetching the device list start a reauth."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    manager.get_devices = AsyncMock(side_effect=VeSyncLoginError("rejected"))
    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_DEVICES))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


async def test_device_list_not_fetched_after_unload(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the device list is no longer fetched once the entry is unloaded."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    manager.get_devices = AsyncMock()

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_DEVICES))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert manager.get_devices.call_count == 0


async def test_new_devices_only_go_to_their_config_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    fan: Mock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test devices found for another VeSync account are not added to this one."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    async_dispatcher_send(hass, VS_DISCOVERY.format("another_entry_id"), [fan])
    await hass.async_block_till_done()
    assert _fan_entity(entity_registry, fan) is None

    async_dispatcher_send(hass, VS_DISCOVERY.format(config_entry.entry_id), [fan])
    await hass.async_block_till_done()
    assert _fan_entity(entity_registry, fan)


async def test_device_list_not_fetched_with_polling_disabled(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the device list is not fetched when polling is disabled for the entry."""
    hass.config_entries.async_update_entry(config_entry, pref_disable_polling=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    manager.get_devices = AsyncMock()

    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_DEVICES))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert manager.get_devices.call_count == 0


async def test_pending_device_list_request_cancelled_on_unload(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    fan: Mock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a device list request still running at unload adds no devices."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_get_devices() -> None:
        started.set()
        await release.wait()
        manager._dev_list["fans"].append(fan)

    manager.get_devices = AsyncMock(side_effect=slow_get_devices)
    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_DEVICES))
    async_fire_time_changed(hass)
    await started.wait()

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert fan not in manager._dev_list["fans"]
    assert _fan_entity(entity_registry, fan) is None


async def test_overlapping_device_checks_add_a_device_once(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    fan: Mock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the action running during the hourly check doesn't add a device twice."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_get_devices() -> None:
        if fan not in manager._dev_list["fans"]:
            started.set()
            await release.wait()
            manager._dev_list["fans"].append(fan)

    manager.get_devices = AsyncMock(side_effect=slow_get_devices)

    # The hourly check starts and waits for the device list
    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_DEVICES))
    async_fire_time_changed(hass)
    await started.wait()

    # The action is called while that request is still running
    action = hass.async_create_task(
        hass.services.async_call(DOMAIN, "update_devices", {}, blocking=True)
    )
    await asyncio.sleep(0)
    release.set()
    await action
    await hass.async_block_till_done(wait_background_tasks=True)

    assert manager.get_devices.call_count == 2
    assert _fan_entity(entity_registry, fan)
    assert "does not generate unique IDs" not in caplog.text


async def test_login_error_of_a_new_device_starts_reauth(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    fan: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test rejected credentials win over another new device's error."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    other_fan = Mock(
        VeSyncFanBase,
        cid="other-fan",
        device_type="fan",
        device_name="Other Fan",
        product_type="fan",
        modes=[],
        current_firm_version="1.0.0",
        update=AsyncMock(side_effect=VeSyncLoginError("rejected")),
    )
    fan.update = AsyncMock(side_effect=VeSyncServerError("offline"))
    manager.get_devices = AsyncMock(
        side_effect=lambda: manager._dev_list["fans"].extend([fan, other_fan])
    )
    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_DEVICES))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


@pytest.mark.parametrize(
    "get_devices_error", [None, VeSyncLoginError("rejected")], ids=["found", "login"]
)
async def test_device_check_finishing_while_unloading_does_nothing(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    manager: VeSync,
    fan: Mock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    get_devices_error: Exception | None,
) -> None:
    """Test a device check that finishes during unload adds nothing and asks nothing."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_get_devices() -> None:
        started.set()
        await release.wait()
        if get_devices_error:
            raise get_devices_error
        manager._dev_list["fans"].append(fan)

    manager.get_devices = AsyncMock(side_effect=slow_get_devices)
    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_DEVICES))
    async_fire_time_changed(hass)
    await started.wait()

    # The platforms are being unloaded while the request is still running
    config_entry.mock_state(hass, ConfigEntryState.UNLOAD_IN_PROGRESS)
    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _fan_entity(entity_registry, fan) is None
    assert not hass.config_entries.flow.async_progress()


async def test_removed_device_is_deleted(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    fan: Mock,
    outlet: Mock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a device removed from the account is removed from Home Assistant."""
    manager._dev_list["fans"].append(fan)
    manager._dev_list["outlets"].append(outlet)
    # A device that stays in the account
    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={(DOMAIN, outlet.cid)}
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, fan.cid), config_entry.entry_id
    )

    manager.get_devices = AsyncMock(
        side_effect=lambda: manager._dev_list["fans"].remove(fan)
    )
    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_DEVICES))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, fan.cid), config_entry.entry_id
        )
        is None
    )
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, outlet.cid), config_entry.entry_id
    )


@pytest.mark.parametrize(
    "error", [VeSyncServerError("down"), VeSyncLoginError("rejected")]
)
async def test_nothing_removed_when_device_list_fails(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    fan: Mock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    error: Exception,
) -> None:
    """Test a failed device list request keeps the devices."""
    manager._dev_list["fans"].append(fan)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    def fail() -> None:
        # Not empty, an empty list would keep the devices anyway
        manager._dev_list["fans"][:] = [
            Mock(VeSyncFanBase, cid="other-fan", sub_device_no=None)
        ]
        raise error

    manager.get_devices = AsyncMock(side_effect=fail)
    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_DEVICES))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, fan.cid), config_entry.entry_id
    )


async def test_device_removed_while_stopped_is_deleted_by_first_check(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    fan: Mock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test setup removes no devices, but the first check after it does."""
    manager._dev_list["fans"].append(fan)
    gone = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={(DOMAIN, "gone")}
    )
    kept = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={(DOMAIN, fan.cid)}
    )

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert device_registry.async_get(gone.id)

    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_DEVICES))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert device_registry.async_get(gone.id) is None
    assert device_registry.async_get(kept.id)


async def test_removed_device_is_deleted_when_new_device_fails(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    fan: Mock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new device that can't be updated doesn't keep a removed one."""
    manager._dev_list["fans"].append(fan)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    new_fan = Mock(
        VeSyncFanBase,
        cid="new-fan",
        device_type="fan",
        device_name="New Fan",
        product_type="fan",
        modes=[],
        current_firm_version="1.0.0",
        update=AsyncMock(side_effect=VeSyncServerError("offline")),
    )

    def swap_devices() -> None:
        manager._dev_list["fans"].remove(fan)
        manager._dev_list["fans"].append(new_fan)

    manager.get_devices = AsyncMock(side_effect=swap_devices)
    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_DEVICES))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, fan.cid), config_entry.entry_id
        )
        is None
    )
    assert _fan_entity(entity_registry, new_fan)


async def test_update_devices_action_keeps_gone_device(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    fan: Mock,
    outlet: Mock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test only the hourly check removes a gone device, not the action."""
    manager._dev_list["fans"].append(fan)
    manager._dev_list["outlets"].append(outlet)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    manager._dev_list["fans"].remove(fan)
    await hass.services.async_call(DOMAIN, "update_devices", {}, blocking=True)
    await hass.async_block_till_done()

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, fan.cid), config_entry.entry_id
    )

    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_DEVICES))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, fan.cid), config_entry.entry_id
        )
        is None
    )


@pytest.mark.parametrize("reload", [False, True])
async def test_update_devices_action_while_entry_unloads(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    fan: Mock,
    reload: bool,
) -> None:
    """Test a device list that arrives after an unload or reload is ignored."""
    manager._dev_list["fans"].append(fan)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    async def unload_and_empty() -> None:
        manager.get_devices = AsyncMock()
        if reload:
            assert await hass.config_entries.async_reload(config_entry.entry_id)
        else:
            assert await hass.config_entries.async_unload(config_entry.entry_id)
        manager._dev_list["fans"].clear()

    manager.get_devices = AsyncMock(side_effect=unload_and_empty)
    with patch.object(hass.config_entries, "async_schedule_reload") as schedule_reload:
        await hass.services.async_call(DOMAIN, "update_devices", {}, blocking=True)

    schedule_reload.assert_not_called()


async def test_reload_while_a_new_device_updates(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    fan: Mock,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a new device is not added twice when the entry reloads meanwhile."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    async def reload_entry() -> None:
        fan.update = AsyncMock()
        assert await hass.config_entries.async_reload(config_entry.entry_id)

    fan.update = AsyncMock(side_effect=reload_entry)

    def add_fan() -> None:
        manager.get_devices = AsyncMock()
        manager._dev_list["fans"].append(fan)

    manager.get_devices = AsyncMock(side_effect=add_fan)
    await hass.services.async_call(DOMAIN, "update_devices", {}, blocking=True)
    await hass.async_block_till_done()

    assert _fan_entity(entity_registry, fan)
    assert "does not generate unique IDs" not in caplog.text


async def test_empty_device_list_removes_nothing(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    fan: Mock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an empty device list keeps the devices instead of removing all."""
    manager._dev_list["fans"].append(fan)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    manager.get_devices = AsyncMock(
        side_effect=lambda: manager._dev_list["fans"].remove(fan)
    )
    freezer.tick(timedelta(seconds=UPDATE_INTERVAL_DEVICES))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, fan.cid), config_entry.entry_id
    )


async def test_remove_device_with_empty_device_list(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    fan: Mock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a device is not removed by hand while the device list is empty."""
    manager._dev_list["fans"].append(fan)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, fan.cid), config_entry.entry_id
    )
    assert device_entry

    manager.get_devices = AsyncMock(side_effect=manager._dev_list["fans"].clear)
    with patch.object(hass.config_entries, "async_schedule_reload") as reload_mock:
        assert not await async_remove_config_entry_device(
            hass, config_entry, device_entry
        )
    reload_mock.assert_called_once_with(config_entry.entry_id)


@pytest.mark.parametrize("reload", [False, True])
async def test_remove_device_while_entry_unloads(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    manager: VeSync,
    fan: Mock,
    device_registry: dr.DeviceRegistry,
    reload: bool,
) -> None:
    """Test an empty device list after an unload or reload loads nothing again."""
    manager._dev_list["fans"].append(fan)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, fan.cid), config_entry.entry_id
    )
    assert device_entry

    async def unload_and_empty() -> None:
        manager.get_devices = AsyncMock()
        if reload:
            assert await hass.config_entries.async_reload(config_entry.entry_id)
        else:
            assert await hass.config_entries.async_unload(config_entry.entry_id)
        manager._dev_list["fans"].clear()

    manager.get_devices = AsyncMock(side_effect=unload_and_empty)
    with patch.object(hass.config_entries, "async_schedule_reload") as schedule_reload:
        assert not await async_remove_config_entry_device(
            hass, config_entry, device_entry
        )
    schedule_reload.assert_not_called()
