"""Tests for midea switch.py."""

from collections.abc import Callable
from unittest.mock import patch

from midealocal.const import DeviceType
from midealocal.devices.a1 import DeviceAttributes as A1Attributes
from midealocal.devices.ac import DeviceAttributes as ACAttributes
from midealocal.devices.c3 import DeviceAttributes as C3Attributes
from midealocal.devices.cc import DeviceAttributes as CCAttributes
from midealocal.devices.cf import DeviceAttributes as CFAttributes
from midealocal.devices.da import DeviceAttributes as DAAttributes
from midealocal.devices.db import DeviceAttributes as DBAttributes
from midealocal.devices.dc import DeviceAttributes as DCAttributes
from midealocal.devices.e2 import DeviceAttributes as E2Attributes
from midealocal.devices.fc import DeviceAttributes as FCAttributes
from midealocal.exceptions import SocketException
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    mock_restore_cache_with_extra_data,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .conftest import DummyDevice, entity_entries
from .const import TEST_DEVICE_ID


async def _assert_service_call(
    hass: HomeAssistant,
    entity_id: str,
    service: str,
    expected_calls: list[tuple],
    device: DummyDevice,
) -> None:
    """Call a switch service and assert the fake device recorded the right call."""
    device.calls.clear()
    await hass.services.async_call(
        SWITCH_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert device.calls == expected_calls


def _set_attribute_calls(device: DummyDevice) -> list[tuple]:
    """Return the set_attribute calls the fake device recorded."""
    return [call for call in device.calls if call[0] == "set_attribute"]


@pytest.mark.parametrize(
    "device",
    [
        pytest.param(
            DummyDevice(
                DeviceType.AC,
                attributes={
                    ACAttributes.power: True,
                    ACAttributes.mode: 1,
                    ACAttributes.target_temperature: 22.0,
                    ACAttributes.indoor_temperature: 21.0,
                    ACAttributes.aux_heating: True,
                    ACAttributes.breezeless: False,
                    ACAttributes.dry: False,
                    ACAttributes.indirect_wind: False,
                    ACAttributes.natural_wind: False,
                    ACAttributes.prompt_tone: True,
                    ACAttributes.screen_display: True,
                    ACAttributes.screen_display_alternate: False,
                    ACAttributes.out_silent: False,
                    ACAttributes.smart_eye: False,
                    ACAttributes.anion: False,
                    ACAttributes.sound: True,
                    ACAttributes.self_clean: False,
                    ACAttributes.comfort_mode: False,
                    ACAttributes.eco_mode: False,
                    ACAttributes.boost_mode: False,
                    ACAttributes.sleep_mode: False,
                    ACAttributes.frost_protect: False,
                    ACAttributes.swing_vertical: True,
                    ACAttributes.swing_horizontal: True,
                },
            ),
            id="ac",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.C3,
                attributes={
                    C3Attributes.zone1_power: True,
                    C3Attributes.zone2_power: False,
                    C3Attributes.mode: 1,
                    C3Attributes.target_temperature: [22, 23],
                    C3Attributes.disinfect: False,
                    C3Attributes.dhw_power: True,
                    C3Attributes.eco_mode: False,
                    C3Attributes.fast_dhw: False,
                    C3Attributes.silent_mode: True,
                    C3Attributes.tbh: False,
                    C3Attributes.zone1_curve: False,
                    C3Attributes.zone2_curve: True,
                },
            ),
            id="c3",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.A1,
                attributes={
                    A1Attributes.anion: True,
                    A1Attributes.pump: False,
                },
                capabilities={"pump": True},
            ),
            id="a1",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.CC,
                attributes={
                    CCAttributes.power: True,
                    CCAttributes.mode: 1,
                    CCAttributes.eco_mode: False,
                    CCAttributes.sleep_mode: False,
                    CCAttributes.swing: False,
                    CCAttributes.aux_heating: True,
                    CCAttributes.night_light: False,
                },
            ),
            id="cc",
        ),
        pytest.param(
            DummyDevice(DeviceType.CF, attributes={CFAttributes.aux_heating: True}),
            id="cf",
        ),
        pytest.param(
            DummyDevice(DeviceType.C2, attributes={"child_lock": True}),
            id="c2",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.DA,
                attributes={DAAttributes.power: False, DAAttributes.start: False},
            ),
            id="da",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.DB,
                attributes={DBAttributes.power: False, DBAttributes.start: False},
            ),
            id="db",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.DC,
                attributes={
                    DCAttributes.power: False,
                    DCAttributes.start: False,
                    DCAttributes.ai_switch: False,
                },
            ),
            id="dc",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.E2,
                attributes={
                    E2Attributes.power: True,
                    E2Attributes.heating: True,
                    E2Attributes.protection: False,
                    E2Attributes.whole_tank_heating: False,
                    E2Attributes.variable_heating: False,
                    E2Attributes.sterilization: False,
                    E2Attributes.memory: False,
                    E2Attributes.eplus: False,
                },
            ),
            id="e2",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.FC,
                attributes={
                    FCAttributes.power: True,
                    FCAttributes.mode: "auto",
                    FCAttributes.child_lock: False,
                },
            ),
            id="fc",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_switch_state_snapshot(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    device: DummyDevice,
) -> None:
    """Test async_setup_entry creates the right switch entities per device type."""
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

        await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.parametrize(
    ("device", "attribute", "expected_state"),
    [
        pytest.param(
            DummyDevice(
                DeviceType.AC,
                attributes={
                    ACAttributes.power: True,
                    ACAttributes.mode: 1,
                    ACAttributes.target_temperature: 22.0,
                    ACAttributes.indoor_temperature: 21.0,
                    ACAttributes.aux_heating: False,
                },
            ),
            ACAttributes.aux_heating,
            STATE_OFF,
            id="ac",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.FC,
                attributes={FCAttributes.power: False, FCAttributes.mode: "auto"},
            ),
            FCAttributes.power,
            STATE_OFF,
            id="fc_off",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.FC,
                attributes={FCAttributes.power: True, FCAttributes.mode: "auto"},
            ),
            FCAttributes.power,
            STATE_ON,
            id="fc_on",
        ),
    ],
)
async def test_switch_services(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
    device: DummyDevice,
    attribute: str,
    expected_state: str,
) -> None:
    """Test switch services update only the selected device attribute."""
    original_attributes = device.attributes.copy()
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

    entity_entry = entity_entries(hass, config_entry)[f"{TEST_DEVICE_ID}_{attribute}"]
    assert (state := hass.states.get(entity_entry.entity_id)) is not None
    assert state.state == expected_state

    await _assert_service_call(
        hass,
        entity_entry.entity_id,
        SwitchService.TURN_ON,
        [("set_attribute", attribute, True)],
        device,
    )
    await hass.async_block_till_done()
    assert device.attributes == {**original_attributes, attribute: True}
    assert (state := hass.states.get(entity_entry.entity_id)) is not None
    assert state.state == STATE_ON

    await _assert_service_call(
        hass,
        entity_entry.entity_id,
        SwitchService.TURN_OFF,
        [("set_attribute", attribute, False)],
        device,
    )
    await hass.async_block_till_done()
    assert device.attributes == {**original_attributes, attribute: False}
    assert (state := hass.states.get(entity_entry.entity_id)) is not None
    assert state.state == STATE_OFF


@pytest.mark.parametrize(
    "device_type",
    [
        pytest.param(DeviceType.A1, id="dehumidifier"),
        pytest.param(DeviceType.AC, id="air_conditioner"),
    ],
)
async def test_prompt_tone_switch_services(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
    device_type: DeviceType,
) -> None:
    """Test prompt tone can be disabled and enabled through switch services."""
    device = DummyDevice(device_type, attributes={"prompt_tone": True})
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

    entity_entry = entity_entries(hass, config_entry)[f"{TEST_DEVICE_ID}_prompt_tone"]
    assert entity_entry.entity_category is EntityCategory.CONFIG
    assert (state := hass.states.get(entity_entry.entity_id)) is not None
    assert state.state == STATE_ON

    await _assert_service_call(
        hass,
        entity_entry.entity_id,
        SwitchService.TURN_OFF,
        [("set_attribute", "prompt_tone", False)],
        device,
    )
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_entry.entity_id)) is not None
    assert state.state == STATE_OFF

    await _assert_service_call(
        hass,
        entity_entry.entity_id,
        SwitchService.TURN_ON,
        [("set_attribute", "prompt_tone", True)],
        device,
    )
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_entry.entity_id)) is not None
    assert state.state == STATE_ON


@pytest.mark.parametrize(
    ("device_type", "entity_id"),
    [
        pytest.param(
            DeviceType.A1, "switch.dehumidifier_prompt_tone", id="dehumidifier"
        ),
        pytest.param(
            DeviceType.AC, "switch.air_conditioner_prompt_tone", id="air_conditioner"
        ),
    ],
)
@pytest.mark.parametrize(
    ("last_state", "restored_is_on", "expected_state"),
    [
        pytest.param(STATE_OFF, False, STATE_OFF, id="off"),
        pytest.param(STATE_ON, True, STATE_ON, id="on"),
        pytest.param(STATE_UNAVAILABLE, False, STATE_OFF, id="off_while_unavailable"),
    ],
)
async def test_prompt_tone_restored(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
    device_type: DeviceType,
    entity_id: str,
    last_state: str,
    restored_is_on: bool,
    expected_state: str,
) -> None:
    """Test the prompt tone setting is restored, as the device never reports it."""
    mock_restore_cache_with_extra_data(
        hass, [(State(entity_id, last_state), {"is_on": restored_is_on})]
    )
    device = DummyDevice(device_type, attributes={"prompt_tone": True})
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

    assert _set_attribute_calls(device) == [
        ("set_attribute", "prompt_tone", restored_is_on)
    ]
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == expected_state


@pytest.mark.parametrize(
    "extra_data",
    [
        pytest.param(None, id="first_setup"),
        pytest.param({}, id="no_setting"),
        pytest.param({"is_on": None}, id="unknown_setting"),
    ],
)
async def test_prompt_tone_not_restored(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
    extra_data: dict[str, bool | None] | None,
) -> None:
    """Test the library default is kept without a usable stored setting."""
    entity_id = "switch.air_conditioner_prompt_tone"
    if extra_data is not None:
        mock_restore_cache_with_extra_data(
            hass, [(State(entity_id, STATE_OFF), extra_data)]
        )
    device = DummyDevice(DeviceType.AC, attributes={"prompt_tone": True})
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

    assert _set_attribute_calls(device) == []
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == STATE_ON


async def test_prompt_tone_restored_after_reload(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
) -> None:
    """Test a prompt tone turned off stays off when the entry is reloaded."""
    entity_id = "switch.air_conditioner_prompt_tone"
    device = DummyDevice(DeviceType.AC, attributes={"prompt_tone": True})
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)
        await _assert_service_call(
            hass,
            entity_id,
            SwitchService.TURN_OFF,
            [("set_attribute", "prompt_tone", False)],
            device,
        )

        # midea-local creates a new device with the prompt tone on.
        new_device = DummyDevice(DeviceType.AC, attributes={"prompt_tone": True})
        with patch(
            "homeassistant.components.midea.device_selector", return_value=new_device
        ):
            assert await hass.config_entries.async_reload(config_entry.entry_id)
            await hass.async_block_till_done()

    assert _set_attribute_calls(new_device) == [("set_attribute", "prompt_tone", False)]
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == STATE_OFF


async def test_reported_switch_not_restored(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
) -> None:
    """Test switches the device reports are not overwritten from stored state."""
    entity_id = "switch.air_conditioner_auxiliary_heating"
    mock_restore_cache_with_extra_data(
        hass, [(State(entity_id, STATE_OFF), {"is_on": False})]
    )
    device = DummyDevice(DeviceType.AC, attributes={ACAttributes.aux_heating: True})
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

    assert _set_attribute_calls(device) == []
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == STATE_ON


@pytest.mark.parametrize(
    ("device_type", "attributes"),
    [
        pytest.param(DeviceType.A1, {}, id="a1_missing_attribute"),
        pytest.param(DeviceType.CC, {"prompt_tone": True}, id="unsupported_type"),
    ],
)
async def test_prompt_tone_switch_not_created(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
    device_type: DeviceType,
    attributes: dict[str, bool],
) -> None:
    """Test prompt tone requires a supported device type and its attribute."""
    device = DummyDevice(device_type, attributes=attributes)
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

    assert f"{TEST_DEVICE_ID}_prompt_tone" not in entity_entries(hass, config_entry)


async def test_dc_ai_switch_services(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
) -> None:
    """Test DC ai_switch service calls reach the device."""
    device = DummyDevice(
        DeviceType.DC,
        attributes={DCAttributes.ai_switch: False},
    )
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

    entity_entry = entity_entries(hass, config_entry)[f"{TEST_DEVICE_ID}_ai_switch"]

    assert (state := hass.states.get(entity_entry.entity_id)) is not None
    assert state.state == "off"

    await _assert_service_call(
        hass,
        entity_entry.entity_id,
        SwitchService.TURN_ON,
        [("set_attribute", DCAttributes.ai_switch, True)],
        device,
    )
    await _assert_service_call(
        hass,
        entity_entry.entity_id,
        SwitchService.TURN_OFF,
        [("set_attribute", DCAttributes.ai_switch, False)],
        device,
    )


CHILD_LOCK_DEVICE_TYPES = [
    DeviceType.X34,
    DeviceType.A1,
    DeviceType.C2,
    DeviceType.CE,
    DeviceType.E1,
    DeviceType.ED,
    DeviceType.FA,
    DeviceType.FB,
    DeviceType.FC,
]


@pytest.mark.parametrize("device_type", CHILD_LOCK_DEVICE_TYPES)
async def test_child_lock_switch_created_and_services(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
    device_type: DeviceType,
) -> None:
    """Test the child lock switch is created and its services reach the device."""
    device = DummyDevice(device_type, attributes={"child_lock": True})
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

    entity_entry = entity_entries(hass, config_entry)[f"{TEST_DEVICE_ID}_child_lock"]
    assert (state := hass.states.get(entity_entry.entity_id)) is not None
    assert state.state == "on"

    await _assert_service_call(
        hass,
        entity_entry.entity_id,
        SwitchService.TURN_OFF,
        [("set_attribute", "child_lock", False)],
        device,
    )
    await _assert_service_call(
        hass,
        entity_entry.entity_id,
        SwitchService.TURN_ON,
        [("set_attribute", "child_lock", True)],
        device,
    )


@pytest.mark.parametrize(
    ("device_type", "switch"),
    [
        (DeviceType.DA, "power"),
        (DeviceType.DA, "start"),
        (DeviceType.DB, "power"),
        (DeviceType.DB, "start"),
        (DeviceType.DC, "power"),
        (DeviceType.DC, "start"),
    ],
)
async def test_washing_machine_switch_services(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
    device_type: DeviceType,
    switch: str,
) -> None:
    """Test the washing machine start switch service calls reach the device."""

    device = DummyDevice(
        device_type,
        attributes={"power": False, "start": False},
    )
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

    entity_entry = entity_entries(hass, config_entry)[f"{TEST_DEVICE_ID}_{switch}"]

    assert (state := hass.states.get(entity_entry.entity_id)) is not None
    assert state.state == STATE_OFF

    await _assert_service_call(
        hass,
        entity_entry.entity_id,
        SwitchService.TURN_ON,
        [("set_attribute", switch, True)],
        device,
    )
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_entry.entity_id)) is not None
    assert state.state == STATE_ON

    await _assert_service_call(
        hass,
        entity_entry.entity_id,
        SwitchService.TURN_OFF,
        [("set_attribute", switch, False)],
        device,
    )
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_entry.entity_id)) is not None
    assert state.state == STATE_OFF


async def test_air_purifier_power_switch_requires_attribute(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
) -> None:
    """Test a purifier without a power attribute gets no power switch."""
    device = DummyDevice(DeviceType.FC, attributes={FCAttributes.mode: "auto"})
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

    assert f"{TEST_DEVICE_ID}_power" not in entity_entries(hass, config_entry)


async def test_a1_pump_services(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
) -> None:
    """Test the A1 dehumidifier pump switch."""
    device = DummyDevice(
        DeviceType.A1,
        attributes={A1Attributes.pump: False},
        capabilities={"pump": True},
    )
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

    entity_entry = entity_entries(hass, config_entry)[f"{TEST_DEVICE_ID}_pump"]

    assert (state := hass.states.get(entity_entry.entity_id)) is not None
    assert state.state == STATE_OFF

    await _assert_service_call(
        hass,
        entity_entry.entity_id,
        SwitchService.TURN_ON,
        [("set_attribute", A1Attributes.pump, True)],
        device,
    )
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_entry.entity_id)) is not None
    assert state.state == STATE_ON

    await _assert_service_call(
        hass,
        entity_entry.entity_id,
        SwitchService.TURN_OFF,
        [("set_attribute", A1Attributes.pump, False)],
        device,
    )
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_entry.entity_id)) is not None
    assert state.state == STATE_OFF


async def test_a1_anion_services(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
) -> None:
    """Test the A1 dehumidifier anion switch."""
    device = DummyDevice(
        DeviceType.A1,
        attributes={A1Attributes.anion: False},
    )
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)
    entity_entry = entity_entries(hass, config_entry)[f"{TEST_DEVICE_ID}_anion"]

    assert (state := hass.states.get(entity_entry.entity_id)) is not None
    assert state.state == STATE_OFF

    await _assert_service_call(
        hass,
        entity_entry.entity_id,
        SwitchService.TURN_ON,
        [("set_attribute", A1Attributes.anion, True)],
        device,
    )
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_entry.entity_id)) is not None
    assert state.state == STATE_ON

    await _assert_service_call(
        hass,
        entity_entry.entity_id,
        SwitchService.TURN_OFF,
        [("set_attribute", A1Attributes.anion, False)],
        device,
    )
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_entry.entity_id)) is not None
    assert state.state == STATE_OFF


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_a1_swing_services(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
) -> None:
    """Test the A1 dehumidifier swing switch."""
    device = DummyDevice(
        DeviceType.A1,
        attributes={A1Attributes.swing: False},
    )
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)
    entity_entry = entity_entries(hass, config_entry)[f"{TEST_DEVICE_ID}_swing"]

    assert (state := hass.states.get(entity_entry.entity_id)) is not None
    assert state.state == STATE_OFF

    await _assert_service_call(
        hass,
        entity_entry.entity_id,
        SwitchService.TURN_ON,
        [("set_attribute", A1Attributes.swing, True)],
        device,
    )
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_entry.entity_id)) is not None
    assert state.state == STATE_ON

    await _assert_service_call(
        hass,
        entity_entry.entity_id,
        SwitchService.TURN_OFF,
        [("set_attribute", A1Attributes.swing, False)],
        device,
    )
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_entry.entity_id)) is not None
    assert state.state == STATE_OFF


async def test_a1_swing_disabled_by_default(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the A1 swing switch is disabled by default."""
    device = DummyDevice(
        DeviceType.A1,
        attributes={A1Attributes.swing: False},
    )
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

    entity_id = entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, "midea", f"{TEST_DEVICE_ID}_swing"
    )
    assert entity_id is not None
    assert (entry := entity_registry.async_get(entity_id)) is not None
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(entity_id) is None


async def test_a1_pump_not_created_without_capability(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
) -> None:
    """Test that unsupported A1 pump switches are not created."""
    device = DummyDevice(
        DeviceType.A1,
        attributes={A1Attributes.pump: False},
        capabilities={"pump": False},
    )
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

    assert f"{TEST_DEVICE_ID}_pump" not in entity_entries(hass, config_entry)


@pytest.mark.parametrize(
    "attribute",
    [
        pytest.param(E2Attributes.protection, id="protection"),
        pytest.param(E2Attributes.whole_tank_heating, id="whole_tank_heating"),
        pytest.param(E2Attributes.variable_heating, id="variable_heating"),
        pytest.param(E2Attributes.sterilization, id="sterilization"),
        pytest.param(E2Attributes.memory, id="memory"),
        pytest.param(E2Attributes.eplus, id="eplus"),
    ],
)
async def test_e2_switch_services(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
    attribute: str,
) -> None:
    """Test E2 switch services."""
    device = DummyDevice(
        DeviceType.E2,
        attributes={
            E2Attributes.power: True,
            E2Attributes.heating: False,
            E2Attributes.protection: False,
            E2Attributes.whole_tank_heating: False,
            E2Attributes.variable_heating: False,
            E2Attributes.sterilization: False,
            E2Attributes.eplus: False,
            E2Attributes.memory: False,
        },
    )

    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

    entity_entry = entity_entries(hass, config_entry)[f"{TEST_DEVICE_ID}_{attribute}"]
    assert (state := hass.states.get(entity_entry.entity_id))
    assert state.state == STATE_OFF

    device.attributes[attribute] = True
    device.notify_update({attribute: True})
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_entry.entity_id))
    assert state.state == STATE_ON

    await _assert_service_call(
        hass,
        entity_entry.entity_id,
        SwitchService.TURN_OFF,
        [("set_attribute", attribute, False)],
        device,
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_entry.entity_id))
    assert state.state == STATE_OFF

    await _assert_service_call(
        hass,
        entity_entry.entity_id,
        SwitchService.TURN_ON,
        [("set_attribute", attribute, True)],
        device,
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_entry.entity_id))
    assert state.state == STATE_ON


async def test_switch_unknown_when_attribute_becomes_non_bool(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
) -> None:
    """Test is_on gracefully reports unknown if a later update clears it."""
    device = DummyDevice(
        DeviceType.AC,
        attributes={
            ACAttributes.power: True,
            ACAttributes.mode: 1,
            ACAttributes.target_temperature: 22.0,
            ACAttributes.indoor_temperature: 21.0,
            ACAttributes.aux_heating: False,
        },
    )
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

    entity_entry = entity_entries(hass, config_entry)[f"{TEST_DEVICE_ID}_aux_heating"]
    assert (state := hass.states.get(entity_entry.entity_id))
    assert state.state == STATE_OFF

    device.attributes[ACAttributes.aux_heating] = True
    device.notify_update({ACAttributes.aux_heating: True})
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_entry.entity_id))
    assert state.state == STATE_ON

    device.attributes[ACAttributes.aux_heating] = None
    device.notify_update({ACAttributes.aux_heating: None})
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_entry.entity_id))
    assert state.state == STATE_UNKNOWN


async def test_switch_turn_on_raises_on_device_communication_error(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
) -> None:
    """Test a device communication failure surfaces as a HomeAssistantError."""
    device = DummyDevice(
        DeviceType.AC,
        attributes={
            ACAttributes.power: True,
            ACAttributes.mode: 1,
            ACAttributes.target_temperature: 22.0,
            ACAttributes.indoor_temperature: 21.0,
            ACAttributes.aux_heating: False,
        },
    )
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

    entity_entry = entity_entries(hass, config_entry)[f"{TEST_DEVICE_ID}_aux_heating"]

    with (
        patch.object(device, "set_attribute", side_effect=SocketException("offline")),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_entry.entity_id},
            blocking=True,
        )


async def test_fb_has_no_switch_entities(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
) -> None:
    """Test FB devices, which only expose the climate-owned power attribute, get no switches."""
    device = DummyDevice(DeviceType.FB, attributes={"power": True})
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

    assert entity_entries(hass, config_entry) == {}


async def test_switch_not_created_when_attribute_missing(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
) -> None:
    """Test a switch is not created when the device does not report the attribute."""
    device = DummyDevice(
        DeviceType.AC,
        attributes={
            ACAttributes.power: True,
            ACAttributes.mode: 1,
            ACAttributes.target_temperature: 22.0,
            ACAttributes.indoor_temperature: 21.0,
        },
    )
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

    assert f"{TEST_DEVICE_ID}_aux_heating" not in entity_entries(hass, config_entry)


async def test_switch_not_created_for_climate_owned_attribute(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
) -> None:
    """Test no switch is created for attributes already controlled by climate."""
    device = DummyDevice(
        DeviceType.AC,
        attributes={
            ACAttributes.power: True,
            ACAttributes.mode: 1,
            ACAttributes.target_temperature: 22.0,
            ACAttributes.indoor_temperature: 21.0,
            ACAttributes.comfort_mode: False,
            ACAttributes.eco_mode: False,
            ACAttributes.boost_mode: False,
            ACAttributes.sleep_mode: False,
            ACAttributes.frost_protect: False,
            ACAttributes.swing_vertical: True,
            ACAttributes.swing_horizontal: True,
        },
    )
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

    created = entity_entries(hass, config_entry)
    for key in (
        "power",
        "comfort_mode",
        "eco_mode",
        "boost_mode",
        "sleep_mode",
        "frost_protect",
        "swing_vertical",
        "swing_horizontal",
    ):
        assert f"{TEST_DEVICE_ID}_{key}" not in created


async def test_switch_not_created_for_other_device_type(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
) -> None:
    """Test a switch scoped to one device type is not created for another."""
    device = DummyDevice(
        DeviceType.CC,
        attributes={
            CCAttributes.power: True,
            CCAttributes.mode: 1,
            # C3-only attribute name reused here to prove the CC device type
            # is excluded from the description's `models` even when the
            # attribute happens to be present.
            "disinfect": True,
        },
    )
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry, device)

    assert f"{TEST_DEVICE_ID}_disinfect" not in entity_entries(hass, config_entry)
