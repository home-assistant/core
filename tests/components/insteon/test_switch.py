"""Tests for the Insteon switches."""

from asyncio import Event, sleep
from collections.abc import Generator
from pathlib import Path
from unittest.mock import AsyncMock, PropertyMock, patch

from pyinsteon.config import KEY_BEEP_ON, LED_DIMMING, LED_OFF
from pyinsteon.constants import ResponseStatus
from pyinsteon.device_types.device_base import Device
from pyinsteon.managers import scene_manager, scene_state_manager
from pyinsteon.managers.scene_state_manager import SceneStateManager
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_load_json_array_fixture,
    mock_restore_cache,
)

from homeassistant.components import insteon
from homeassistant.components.homeassistant import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.insteon import (
    DOMAIN,
    entity as insteon_entity,
    switch as insteon_switch,
    utils as insteon_utils,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STOP,
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
    EntityCategory,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from .conftest import (
    KEYPADLINC_ADDRESS,
    async_add_new_keypadlinc,
    publish_to_property_subscribers,
)
from .const import MOCK_USER_INPUT_PLM
from .mock_devices import MockDevices

EVENING = "switch.evening"
MOVIE = "switch.movie"
LED_SWITCH = "switch.device_33_33_33_33_33_33_led"


@pytest.fixture(autouse=True)
def switch_platform_only():
    """Only set up the switch platform."""
    with patch(
        "homeassistant.components.insteon.INSTEON_PLATFORMS", (Platform.SWITCH,)
    ):
        yield


@pytest.fixture
def devices():
    """Return mock Insteon devices."""
    return MockDevices()


SCENE_LIST = {
    20: {"name": "Evening", "controllers": []},
    21: {"name": "Movie", "controllers": [{"address": "33.33.33", "group": 3}]},
}


@pytest.fixture
def scenes() -> SceneStateManager:
    """Return scene states whose modem trigger sets the scene state."""

    async def trigger(scene_num: int, is_on: bool) -> None:
        manager.triggered.append((scene_num, is_on))
        manager.get(scene_num).set_state(is_on)

    manager = SceneStateManager(trigger)
    manager.triggered = []
    return manager


@pytest.fixture(autouse=True)
def patch_setup(devices: MockDevices, scenes: SceneStateManager) -> Generator[None]:
    """Patch the Insteon connection, devices and scene states."""

    async def load_scene_states(work_dir: str) -> SceneStateManager:
        scenes.update(SCENE_LIST)
        return scenes

    with (
        patch.object(insteon, "async_connect", return_value=True),
        patch.object(insteon, "async_close"),
        patch.object(insteon, "devices", devices),
        patch.object(insteon, "async_load_scene_states", load_scene_states),
        patch.object(insteon_utils, "devices", devices),
        patch.object(insteon_entity, "devices", devices),
        patch.object(insteon_switch, "devices", devices),
        patch.object(scene_state_manager, "devices", devices),
        patch.object(insteon_switch, "async_load_scene_states", load_scene_states),
    ):
        yield


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_INPUT_PLM)
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


@pytest.fixture(autouse=True)
async def stop_insteon(hass: HomeAssistant):
    """Stop Insteon after each test."""
    yield
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()


async def test_scene_entities(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test each scene has a switch that is not part of a device."""
    await _setup(hass)

    for entity_id, scene_num, name in ((EVENING, 20, "Evening"), (MOVIE, 21, "Movie")):
        entry = entity_registry.async_get(entity_id)
        assert entry.unique_id == f"aaaaaa_scene_{scene_num}"
        assert (entry.device_id, entry.original_name) == (None, name)

    evening = hass.states.get(EVENING)
    assert evening.state == STATE_UNKNOWN
    assert evening.attributes[EntityStateAttribute.ASSUMED_STATE] is True
    assert evening.attributes[EntityStateAttribute.FRIENDLY_NAME] == "Evening"


async def test_scenes_discovered_after_device_config(
    hass: HomeAssistant,
    devices: MockDevices,
    scenes: SceneStateManager,
    entity_registry: er.EntityRegistry,
    tmp_path: Path,
) -> None:
    """Create scene switches after uncached device databases have been read."""
    hass.config.config_dir = str(tmp_path)
    (tmp_path / "insteon_scenes.json").write_text('{"20": "Evening"}')
    aldb_data = await async_load_json_array_fixture(hass, "insteon/scene_data.json")
    await devices.async_load()
    read_started = Event()
    finish_read = Event()

    async def read_device_config() -> None:
        read_started.set()
        await finish_read.wait()
        for device in aldb_data:
            devices.fill_aldb(device["address"], device["aldb"])

    devices.modem.async_read_config.side_effect = read_device_config
    with (
        patch.object(scene_manager, "devices", devices),
        patch.object(scene_manager, "scene_states", scenes),
        patch.object(scene_manager, "_scene_names", {}),
        patch.object(scene_manager.controller_manager, "_scenes", {}),
        patch.object(
            insteon_switch,
            "async_load_scene_states",
            scene_manager.async_load_scene_states,
        ),
        patch.object(
            insteon, "async_load_scene_states", scene_manager.async_load_scene_states
        ),
    ):
        config_entry = await _setup(hass)
        await read_started.wait()
        assert scenes.get(20) is None
        assert hass.states.get(EVENING) is None

        finish_read.set()
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(EVENING).state == STATE_UNKNOWN
        scene_entry = entity_registry.async_get(EVENING)
        assert scene_entry.unique_id == "aaaaaa_scene_20"

        await insteon.async_get_device_config(hass, config_entry)
        await hass.async_block_till_done()
        assert entity_registry.async_get(EVENING) is scene_entry
        assert [
            entry.entity_id
            for entry in entity_registry.entities.values()
            if entry.unique_id.startswith("aaaaaa_scene_")
        ] == [EVENING]


async def test_scene_entities_leave_the_modem(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test scene switches that were part of the modem device are detached."""
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_INPUT_PLM)
    config_entry.add_to_hass(hass)
    modem = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={(DOMAIN, "AA.AA.AA")}
    )
    entity_registry.async_get_or_create(
        SWITCH_DOMAIN,
        DOMAIN,
        "aaaaaa_scene_20",
        config_entry=config_entry,
        device_id=modem.id,
        suggested_object_id="evening",
    )
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(EVENING).device_id is None


async def test_scene_turn_on_off(
    hass: HomeAssistant, scenes: SceneStateManager
) -> None:
    """Test turning a scene on and off triggers it through the modem."""
    await _setup(hass)

    for service, state in (
        (SwitchService.TURN_ON, STATE_ON),
        (SwitchService.TURN_OFF, STATE_OFF),
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN, service, {TargetKey.ENTITY_ID: EVENING}, blocking=True
        )
        assert hass.states.get(EVENING).state == state
    assert scenes.triggered == [(20, True), (20, False)]


async def test_scene_follows_changes(
    hass: HomeAssistant, scenes: SceneStateManager
) -> None:
    """Test the entity follows scene states and names."""
    await _setup(hass)

    scenes.get(20).set_state(True)
    await hass.async_block_till_done()
    assert hass.states.get(EVENING).state == STATE_ON

    scenes.get(20).update("Late evening", [])
    await hass.async_block_till_done()
    assert (
        hass.states.get(EVENING).attributes[EntityStateAttribute.FRIENDLY_NAME]
        == "Late evening"
    )


async def test_scene_follows_keypad_button(
    hass: HomeAssistant, devices: MockDevices
) -> None:
    """Test a keypad-controlled scene follows its button."""
    await _setup(hass)
    assert EntityStateAttribute.ASSUMED_STATE not in hass.states.get(MOVIE).attributes

    devices["33.33.33"].groups[3].value = True
    await hass.async_block_till_done()
    assert hass.states.get(MOVIE).state == STATE_ON

    devices["33.33.33"].groups[3].value = False
    await hass.async_block_till_done()
    assert hass.states.get(MOVIE).state == STATE_OFF


async def test_scene_restores_state(
    hass: HomeAssistant, scenes: SceneStateManager
) -> None:
    """Test a scene without a known state restores its last state."""
    mock_restore_cache(hass, (State(EVENING, STATE_ON),))
    await _setup(hass)

    assert hass.states.get(EVENING).state == STATE_ON
    assert scenes.get(20).is_on is True


async def test_scenes_added_and_removed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    scenes: SceneStateManager,
) -> None:
    """Test entities are added for new scenes and removed for deleted scenes."""
    await _setup(hass)

    scenes.update({22: {"name": "Party", "controllers": []}})
    await hass.async_block_till_done()
    assert hass.states.get("switch.party").state == STATE_UNKNOWN

    scenes.update({22: {"name": "Party", "controllers": []}}, deleted=20)
    await hass.async_block_till_done()
    assert entity_registry.async_get(EVENING) is None
    assert hass.states.get(EVENING) is None


@pytest.fixture
def platforms() -> list[Platform]:
    """Set up the switch platform for the property_devices fixture."""
    return [Platform.SWITCH]


def _read_sets(device: Device, name: str, value: bool) -> None:
    """Let a read of the operating flags find a value on the device.

    pyinsteon gives the value it reads to the flag, which drops a change of the
    flag that is not written yet.
    """

    async def read_op_flags(group: int | None = None) -> ResponseStatus:
        with publish_to_property_subscribers():
            device.operating_flags[name].set_value(value)
        return ResponseStatus.SUCCESS

    device.async_read_op_flags = AsyncMock(side_effect=read_op_flags)


async def test_led_switch_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    property_devices: MockDevices,
) -> None:
    """Test the LED switch is a disabled config entity."""
    entry = entity_registry.async_get(LED_SWITCH)

    assert entry
    assert entry.unique_id == f"333333_{LED_OFF}"
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert entry.entity_category is EntityCategory.CONFIG
    assert hass.states.get(LED_SWITCH) is None


@pytest.mark.usefixtures("property_devices")
async def test_led_switch_only_for_devices_with_led(
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the modem and devices without the LED flag get no LED switch."""
    led_switches = {
        entry.unique_id
        for entry in entity_registry.entities.values()
        if entry.domain == SWITCH_DOMAIN and entry.unique_id.endswith(f"_{LED_OFF}")
    }

    assert led_switches == {f"111111_{LED_OFF}", f"333333_{LED_OFF}"}


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_switch_added_with_new_device(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    property_devices: MockDevices,
) -> None:
    """Test a device added after the start gets an LED switch."""
    await async_add_new_keypadlinc(hass, property_devices)

    entity_id = entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, DOMAIN, f"666666_{LED_OFF}"
    )
    assert entity_id
    # The LED off flag has not been read from the new device.
    assert hass.states.get(entity_id).state == STATE_UNKNOWN


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "property_devices")
async def test_led_switch_state(hass: HomeAssistant) -> None:
    """Test the LED switch is on when the led_off flag is not set."""
    state = hass.states.get(LED_SWITCH)

    assert state
    assert state.state == STATE_ON
    assert state.attributes["insteon_address"] == KEYPADLINC_ADDRESS
    assert state.attributes["insteon_property"] == LED_OFF


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_switch_turn_off_and_on(
    hass: HomeAssistant, property_devices: MockDevices
) -> None:
    """Test turning the LED switch off sets led_off and turning it on clears it."""
    device = property_devices[KEYPADLINC_ADDRESS]
    flag = device.operating_flags[LED_OFF]

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: LED_SWITCH},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert flag.value is True
    assert hass.states.get(LED_SWITCH).state == STATE_OFF
    device.async_write_config.assert_awaited_once()
    property_devices.async_save.assert_awaited_once()

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: LED_SWITCH},
        blocking=True,
    )

    assert flag.value is False
    assert hass.states.get(LED_SWITCH).state == STATE_ON
    assert device.async_write_config.await_count == 2


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_switch_unchanged_reads_before_writing(
    hass: HomeAssistant, property_devices: MockDevices
) -> None:
    """Test turning on an LED that is on reads the flag and writes nothing."""
    device = property_devices[KEYPADLINC_ADDRESS]

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: LED_SWITCH},
        blocking=True,
    )

    device.async_read_op_flags.assert_awaited_once_with(group=0)
    device.async_write_config.assert_not_awaited()
    assert hass.states.get(LED_SWITCH).state == STATE_ON


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_switch_writes_when_known_value_is_stale(
    hass: HomeAssistant, property_devices: MockDevices
) -> None:
    """Test turning on an LED that is off on the device, but known as on."""
    device = property_devices[KEYPADLINC_ADDRESS]
    flag = device.operating_flags[LED_OFF]
    _read_sets(device, LED_OFF, True)

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: LED_SWITCH},
        blocking=True,
    )

    device.async_read_op_flags.assert_awaited_once_with(group=0)
    device.async_write_config.assert_awaited_once()
    assert flag.value is False
    assert hass.states.get(LED_SWITCH).state == STATE_ON


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_switch_read_failure_before_writing(
    hass: HomeAssistant, property_devices: MockDevices
) -> None:
    """Test a failed read of an LED that is known as on raises."""
    device = property_devices[KEYPADLINC_ADDRESS]
    device.async_read_op_flags = AsyncMock(return_value=ResponseStatus.FAILURE)

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: LED_SWITCH},
            blocking=True,
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "read_failed"
    device.async_write_config.assert_not_awaited()
    property_devices.async_save.assert_not_awaited()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_switch_write_failure(
    hass: HomeAssistant, property_devices: MockDevices
) -> None:
    """Test a rejected write raises and leaves the state unchanged."""
    device = property_devices[KEYPADLINC_ADDRESS]
    device.async_write_config = AsyncMock(return_value=ResponseStatus.FAILURE)

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: LED_SWITCH},
            blocking=True,
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "write_failed"
    assert device.operating_flags[LED_OFF].is_dirty is False
    assert hass.states.get(LED_SWITCH).state == STATE_ON
    property_devices.async_save.assert_not_awaited()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_switch_overlapping_requests(
    hass: HomeAssistant, property_devices: MockDevices
) -> None:
    """Test a request made during a write is carried out after that write."""
    device = property_devices[KEYPADLINC_ADDRESS]
    flag = device.operating_flags[LED_OFF]
    write_started = Event()
    finish_write = Event()

    async def write_config() -> ResponseStatus:
        # The device gets the value the flag has when the write starts.
        new_value = flag.new_value
        write_started.set()
        await finish_write.wait()
        with publish_to_property_subscribers():
            flag.set_value(new_value)
        return ResponseStatus.SUCCESS

    device.async_write_config = AsyncMock(side_effect=write_config)

    turn_off = hass.async_create_task(
        hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: LED_SWITCH},
            blocking=True,
        )
    )
    await write_started.wait()
    turn_on = hass.async_create_task(
        hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: LED_SWITCH},
            blocking=True,
        )
    )
    # Give the second request time to run while the first write is not finished.
    for _ in range(10):
        await sleep(0)
    second_request_waits = not turn_on.done()

    finish_write.set()
    await turn_off
    await turn_on
    await hass.async_block_till_done()

    assert second_request_waits
    assert flag.value is False
    assert hass.states.get(LED_SWITCH).state == STATE_ON
    assert device.async_write_config.await_count == 2


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_switch_keeps_pending_panel_changes(
    hass: HomeAssistant, property_devices: MockDevices
) -> None:
    """Test a change made in the Insteon panel is not written with the LED."""
    device = property_devices[KEYPADLINC_ADDRESS]
    led_dimming = device.properties[LED_DIMMING]
    current_value = led_dimming.value
    led_dimming.new_value = current_value + 10

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: LED_SWITCH},
        blocking=True,
    )

    assert device.operating_flags[LED_OFF].value is True
    assert led_dimming.value == current_value
    assert led_dimming.new_value == current_value + 10
    device.async_write_config.assert_awaited_once()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_switch_follows_device(
    hass: HomeAssistant, property_devices: MockDevices
) -> None:
    """Test a value read from the device updates the LED switch."""
    with publish_to_property_subscribers():
        property_devices[KEYPADLINC_ADDRESS].operating_flags[LED_OFF].set_value(True)
    await hass.async_block_till_done()

    assert hass.states.get(LED_SWITCH).state == STATE_OFF


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_switch_update_reads_flag(
    hass: HomeAssistant, property_devices: MockDevices
) -> None:
    """Test updating the entity reads only the operating flags with the LED flag."""
    assert await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    device = property_devices[KEYPADLINC_ADDRESS]
    device.async_read_config.reset_mock()
    _read_sets(device, LED_OFF, True)

    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: LED_SWITCH},
        blocking=True,
    )

    device.async_read_op_flags.assert_awaited_once_with(group=0)
    device.async_read_config.assert_not_awaited()
    assert hass.states.get(LED_SWITCH).state == STATE_OFF
    property_devices.async_save.assert_awaited_once()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_switch_update_failure(
    hass: HomeAssistant,
    property_devices: MockDevices,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failed read is reported and leaves the state unchanged."""
    assert await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    device = property_devices[KEYPADLINC_ADDRESS]
    device.async_read_op_flags = AsyncMock(return_value=ResponseStatus.FAILURE)

    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: LED_SWITCH},
        blocking=True,
    )

    assert f"Update for {LED_SWITCH} fails" in caplog.text
    assert "did not answer the read of led_off" in caplog.text
    assert hass.states.get(LED_SWITCH).state == STATE_ON
    property_devices.async_save.assert_not_awaited()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_switch_update_keeps_pending_panel_changes(
    hass: HomeAssistant, property_devices: MockDevices
) -> None:
    """Test a change made in the Insteon panel is still there after a read."""
    assert await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    device = property_devices[KEYPADLINC_ADDRESS]
    key_beep = device.operating_flags[KEY_BEEP_ON]
    current_value = key_beep.value
    key_beep.new_value = not current_value
    _read_sets(device, KEY_BEEP_ON, current_value)

    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: LED_SWITCH},
        blocking=True,
    )

    device.async_read_op_flags.assert_awaited_once_with(group=0)
    assert key_beep.value is current_value
    assert key_beep.new_value is (not current_value)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_led_switch_update_battery_device(
    hass: HomeAssistant, property_devices: MockDevices
) -> None:
    """Test a battery device is asked for all of its operating flags."""
    assert await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    device = property_devices[KEYPADLINC_ADDRESS]
    device.async_read_op_flags = AsyncMock(return_value=ResponseStatus.RUN_ON_WAKE)

    with patch.object(
        type(device), "is_battery", new_callable=PropertyMock, return_value=True
    ):
        await hass.services.async_call(
            HOMEASSISTANT_DOMAIN,
            HomeAssistantService.UPDATE_ENTITY,
            {TargetKey.ENTITY_ID: LED_SWITCH},
            blocking=True,
        )

    device.async_read_op_flags.assert_awaited_once_with()
    assert hass.states.get(LED_SWITCH).state == STATE_ON


async def test_switch_command_failure_raises_home_assistant_error(
    hass: HomeAssistant, devices: MockDevices
) -> None:
    """Test failed Insteon switch commands raise HomeAssistantError."""
    await _setup(hass)
    io_linc = devices["44.44.44"]

    with (
        patch.object(
            io_linc, "async_on", AsyncMock(return_value=ResponseStatus.SUCCESS)
        ) as mock_on,
        patch.object(
            io_linc,
            "async_off",
            AsyncMock(return_value=ResponseStatus.DEVICE_UNRESPONSIVE),
        ) as mock_off,
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.device_44_44_44_44_44_44_relay"},
            blocking=True,
        )
        mock_on.assert_awaited_once_with(group=1)

        with pytest.raises(HomeAssistantError) as err:
            await hass.services.async_call(
                SWITCH_DOMAIN,
                SwitchService.TURN_OFF,
                {TargetKey.ENTITY_ID: "switch.device_44_44_44_44_44_44_relay"},
                blocking=True,
            )
        assert err.value.translation_domain == DOMAIN
        assert err.value.translation_key == "command_failed"
        mock_off.assert_awaited_once_with(group=1)

    with patch.object(
        io_linc, "async_on", AsyncMock(return_value=ResponseStatus.RUN_ON_WAKE)
    ) as mock_wake:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.device_44_44_44_44_44_44_relay"},
            blocking=True,
        )
        mock_wake.assert_awaited_once_with(group=1)
