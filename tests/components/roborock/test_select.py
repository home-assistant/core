"""Test Roborock Select platform."""

import copy
from typing import Any
from unittest.mock import AsyncMock, Mock, call, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from roborock import CleanTypeMapping, RoborockCommand
from roborock.data import (
    CleanPathPreferenceMapping,
    RoborockDockDustCollectionModeCode,
    SCWindMapping,
    WaterLevelMapping,
    ZeoProgram,
)
from roborock.data.b01_q7.b01_q7_code_mappings import CleanRepeatMapping
from roborock.data.b01_q10.b01_q10_code_mappings import B01_Q10_DP, YXCleanType
from roborock.exceptions import RoborockException
from roborock.roborock_message import RoborockZeoProtocol

from homeassistant.components.roborock import DOMAIN
from homeassistant.components.roborock.select import (
    A01_SELECT_DESCRIPTIONS,
    RoborockSelectEntityA01,
)
from homeassistant.components.select import (
    SelectEntityCapabilityAttribute,
    SelectService,
)
from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .conftest import FakeDevice


@pytest.fixture
def platforms() -> list[Platform]:
    """Fixture to set platforms used in the test."""
    return [Platform.SELECT]


@pytest.mark.parametrize(
    ("entity_id", "value", "expected_command", "expected_params"),
    [
        (
            "select.roborock_s7_maxv_mop_mode",
            "deep",
            RoborockCommand.SET_MOP_MODE,
            [301],
        ),
        (
            "select.roborock_s7_maxv_mop_intensity",
            "mild",
            RoborockCommand.SET_WATER_BOX_CUSTOM_MODE,
            [201],
        ),
        (
            "select.roborock_s7_maxv_dock_empty_mode",
            "light",
            RoborockCommand.SET_DUST_COLLECTION_MODE,
            {"mode": 1},
        ),
        (
            "select.roborock_s7_maxv_dock_empty_mode",
            "smart",
            RoborockCommand.SET_DUST_COLLECTION_MODE,
            {"mode": RoborockDockDustCollectionModeCode.as_dict()["smart"]},
        ),
    ],
)
async def test_update_success(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    entity_id: str,
    value: str,
    expected_command: RoborockCommand,
    expected_params: Any,
    fake_vacuum: FakeDevice,
) -> None:
    """Test allowed changing values for select entities."""
    # Ensure that the entity exist, as these test can pass even if there is no entity.
    assert hass.states.get(entity_id) is not None
    await hass.services.async_call(
        "select",
        SelectService.SELECT_OPTION,
        service_data={"option": value},
        blocking=True,
        target={"entity_id": entity_id},
    )
    assert fake_vacuum.v1_properties
    assert fake_vacuum.v1_properties.command.send.call_count == 1
    assert fake_vacuum.v1_properties.command.send.call_args == (
        call(expected_command, params=expected_params)
    )


@pytest.mark.parametrize(
    ("entity_id", "value"),
    [
        ("select.roborock_s7_maxv_selected_map", "Downstairs"),
    ],
)
@patch("homeassistant.components.roborock.select.MAP_SLEEP", 0)
async def test_update_success_selected_map(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    entity_id: str,
    value: str,
    fake_vacuum: FakeDevice,
) -> None:
    """Test allowed changing values for select entities."""
    # Ensure that the entity exist, as these test can pass even if there is no entity.
    assert hass.states.get(entity_id) is not None
    await hass.services.async_call(
        "select",
        SelectService.SELECT_OPTION,
        service_data={"option": value},
        blocking=True,
        target={"entity_id": entity_id},
    )
    assert fake_vacuum.v1_properties
    assert fake_vacuum.v1_properties.maps.set_current_map.call_count == 1
    assert fake_vacuum.v1_properties.maps.set_current_map.call_args == [(1,)]


async def test_update_failure(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    fake_vacuum: FakeDevice,
) -> None:
    """Test that changing a value will raise a homeassistanterror when it fails."""
    assert fake_vacuum.v1_properties
    fake_vacuum.v1_properties.command.send.side_effect = RoborockException

    with pytest.raises(HomeAssistantError, match="Error while calling SET_MOP_MOD"):
        await hass.services.async_call(
            "select",
            SelectService.SELECT_OPTION,
            service_data={"option": "deep"},
            blocking=True,
            target={"entity_id": "select.roborock_s7_maxv_mop_mode"},
        )


async def test_none_map_select(
    hass: HomeAssistant,
    mock_roborock_entry: MockConfigEntry,
    fake_vacuum: FakeDevice,
) -> None:
    """Test that the select entity correctly handles not having a current map."""
    # Set map status to None so that current map is never set
    fake_vacuum.v1_properties.home.current_map_data = None
    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)
    select_entity = hass.states.get("select.roborock_s7_maxv_selected_map")
    assert select_entity
    assert select_entity.state == STATE_UNKNOWN


async def test_selected_map_name(
    hass: HomeAssistant,
    mock_roborock_entry: MockConfigEntry,
) -> None:
    """Test that the selected map is set to the correct map name."""
    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)
    select_entity = hass.states.get("select.roborock_s7_maxv_selected_map")
    assert select_entity.state == "Upstairs"


async def test_selected_map_without_name(
    hass: HomeAssistant,
    mock_roborock_entry: MockConfigEntry,
    fake_vacuum: FakeDevice,
) -> None:
    """Test that maps without a name are given a placeholder name."""
    assert fake_vacuum.v1_properties
    assert fake_vacuum.v1_properties.home.home_map_info
    fake_vacuum.v1_properties.home.home_map_info[0].name = ""
    fake_vacuum.v1_properties.home.refresh = AsyncMock()

    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)

    select_entity = hass.states.get("select.roborock_s7_maxv_selected_map")
    assert select_entity
    assert select_entity.state == "Map 0"


@pytest.mark.usefixtures("setup_entry")
async def test_mop_intensity_select_state(
    hass: HomeAssistant,
) -> None:
    """Test the V1 mop intensity select state and options."""
    state = hass.states.get("select.roborock_s7_maxv_mop_intensity")
    assert state is not None
    assert state.state == "intense"
    assert state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == [
        "off",
        "low",
        "mild",
        "medium",
        "standard",
        "high",
        "intense",
        "min",
        "max",
        "custom",
        "custom_water_flow",
        "extreme",
        "smart_mode",
        "smart_water",
        "slight",
        "low",
        "gentle",
        "medium",
        "moderate",
        "high",
        "extreme",
    ]


async def test_cleaning_mode_select_current_option(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    fake_vacuum: FakeDevice,
) -> None:
    """Test the V1 cleaning mode select entity current option."""
    entity_id = "select.roborock_s7_maxv_cleaning_mode"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "vac_and_mop"
    options = state.attributes.get("options")
    assert options is not None
    assert set(options) == {"vacuum", "vac_and_mop", "mop", "custom", "smart_mode"}


async def test_cleaning_mode_select_update_success(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    fake_vacuum: FakeDevice,
) -> None:
    """Test setting the V1 cleaning mode select option."""
    entity_id = "select.roborock_s7_maxv_cleaning_mode"
    assert hass.states.get(entity_id) is not None

    await hass.services.async_call(
        "select",
        SelectService.SELECT_OPTION,
        service_data={"option": "vacuum"},
        blocking=True,
        target={"entity_id": entity_id},
    )

    assert fake_vacuum.v1_properties
    fake_vacuum.v1_properties.status.set_cleaning_mode.assert_called_once_with("vacuum")


async def test_cleaning_mode_select_update_failure(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    fake_vacuum: FakeDevice,
) -> None:
    """Test failure when setting the V1 cleaning mode."""
    assert fake_vacuum.v1_properties
    fake_vacuum.v1_properties.status.set_cleaning_mode.side_effect = RoborockException
    entity_id = "select.roborock_s7_maxv_cleaning_mode"
    assert hass.states.get(entity_id) is not None

    with pytest.raises(HomeAssistantError, match="cleaning_mode"):
        await hass.services.async_call(
            "select",
            SelectService.SELECT_OPTION,
            service_data={"option": "vacuum"},
            blocking=True,
            target={"entity_id": entity_id},
        )


@pytest.mark.parametrize(
    ("dust_collection_mode", "expected_state"),
    [
        (None, "unknown"),
        (RoborockDockDustCollectionModeCode.smart, "smart"),
        (RoborockDockDustCollectionModeCode.light, "light"),
    ],
)
async def test_dust_collection_mode_none(
    hass: HomeAssistant,
    mock_roborock_entry: MockConfigEntry,
    fake_vacuum: FakeDevice,
    dust_collection_mode: RoborockDockDustCollectionModeCode | None,
    expected_state: str,
) -> None:
    """Test that the dust collection mode entity correctly handles mode values."""
    assert fake_vacuum.v1_properties
    assert fake_vacuum.v1_properties.dust_collection_mode
    fake_vacuum.v1_properties.dust_collection_mode.mode = dust_collection_mode

    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)

    select_entity = hass.states.get("select.roborock_s7_maxv_dock_empty_mode")
    assert select_entity
    assert select_entity.state == expected_state


@pytest.fixture
def q7_device(fake_devices: list[FakeDevice]) -> FakeDevice:
    """Get the fake Q7 vacuum device."""
    # The Q7 is the fourth device in the list (index 3) based on HOME_DATA
    return fake_devices[3]


async def test_q7_suction_power(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    q7_device: FakeDevice,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the Q7 suction power selector uses the vacuum fan speed."""
    entity_id = "select.roborock_q7_suction_power"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert state.attributes["options"] == [
        "quiet",
        "balanced",
        "turbo",
        "max",
        "max_plus",
    ]
    registry_entry = entity_registry.async_get(entity_id)
    assert registry_entry is not None
    assert registry_entry.entity_category == "config"

    await hass.services.async_call(
        "select",
        SERVICE_SELECT_OPTION,
        service_data={"option": "turbo"},
        blocking=True,
        target={"entity_id": entity_id},
    )
    assert q7_device.b01_q7_properties
    q7_device.b01_q7_properties.set_fan_speed.assert_awaited_once_with(
        SCWindMapping.STRONG
    )


async def test_q7_suction_power_failure(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    q7_device: FakeDevice,
) -> None:
    """Test device errors are reported when changing suction power."""
    assert q7_device.b01_q7_properties
    q7_device.b01_q7_properties.set_fan_speed.side_effect = RoborockException
    with pytest.raises(HomeAssistantError, match="Error while calling suction_power"):
        await hass.services.async_call(
            "select",
            SERVICE_SELECT_OPTION,
            service_data={"option": "turbo"},
            blocking=True,
            target={"entity_id": "select.roborock_q7_suction_power"},
        )


async def test_update_success_q7_water_level(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    q7_device: FakeDevice,
) -> None:
    """Test allowed changing values for Q7 water flow select entity."""
    entity_id = "select.roborock_q7_water_flow"
    assert hass.states.get(entity_id) is not None

    # Test setting value
    await hass.services.async_call(
        "select",
        SelectService.SELECT_OPTION,
        service_data={"option": "high"},
        blocking=True,
        target={"entity_id": entity_id},
    )

    assert q7_device.b01_q7_properties
    assert q7_device.b01_q7_properties.set_water_level.call_count == 1
    q7_device.b01_q7_properties.set_water_level.assert_called_with(
        WaterLevelMapping.HIGH
    )


async def test_update_failure_q7_water_level(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    q7_device: FakeDevice,
) -> None:
    """Test failure when setting Q7 water flow."""
    assert q7_device.b01_q7_properties
    q7_device.b01_q7_properties.set_water_level.side_effect = RoborockException
    entity_id = "select.roborock_q7_water_flow"
    assert hass.states.get(entity_id) is not None

    with pytest.raises(HomeAssistantError, match="Error while calling water_flow"):
        await hass.services.async_call(
            "select",
            SelectService.SELECT_OPTION,
            service_data={"option": "high"},
            blocking=True,
            target={"entity_id": entity_id},
        )


async def test_update_failure_q7_cleaning_mode(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    q7_device: FakeDevice,
) -> None:
    """Test failure when setting Q7 cleaning mode."""
    assert q7_device.b01_q7_properties
    q7_device.b01_q7_properties.set_mode.side_effect = RoborockException

    with pytest.raises(HomeAssistantError, match="Error while calling cleaning_mode"):
        await hass.services.async_call(
            "select",
            SelectService.SELECT_OPTION,
            service_data={"option": "vacuum"},
            blocking=True,
            target={"entity_id": "select.roborock_q7_cleaning_mode"},
        )


async def test_q7_cleaning_route_state(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
) -> None:
    """Test Q7 cleaning route select state and options."""
    entity_id = "select.roborock_q7_cleaning_route"
    state = hass.states.get(entity_id)

    assert state is not None
    assert state.state == "balanced"
    assert state.attributes["options"] == ["balanced", "deep"]


async def test_update_failure_q7_cleaning_route(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    q7_device: FakeDevice,
) -> None:
    """Test failure when setting Q7 cleaning route."""
    assert q7_device.b01_q7_properties
    q7_device.b01_q7_properties.set_clean_path_preference.side_effect = (
        RoborockException
    )

    with pytest.raises(HomeAssistantError, match="Error while calling cleaning_route"):
        await hass.services.async_call(
            "select",
            SelectService.SELECT_OPTION,
            service_data={"option": "deep"},
            blocking=True,
            target={"entity_id": "select.roborock_q7_cleaning_route"},
        )


async def test_update_success_q7_cleaning_route(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    q7_device: FakeDevice,
) -> None:
    """Test allowed changing values for Q7 cleaning route select entity."""
    entity_id = "select.roborock_q7_cleaning_route"
    assert hass.states.get(entity_id) is not None

    await hass.services.async_call(
        "select",
        SelectService.SELECT_OPTION,
        service_data={"option": "deep"},
        blocking=True,
        target={"entity_id": entity_id},
    )

    assert q7_device.b01_q7_properties
    assert q7_device.b01_q7_properties.set_clean_path_preference.call_count == 1
    q7_device.b01_q7_properties.set_clean_path_preference.assert_called_with(
        CleanPathPreferenceMapping.DEEP
    )


async def test_update_success_q7_cleaning_mode(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    q7_device: FakeDevice,
) -> None:
    """Test allowed changing values for Q7 cleaning mode select entity."""
    entity_id = "select.roborock_q7_cleaning_mode"
    assert hass.states.get(entity_id) is not None

    # Test setting value
    await hass.services.async_call(
        "select",
        SelectService.SELECT_OPTION,
        service_data={"option": "vacuum"},
        blocking=True,
        target={"entity_id": entity_id},
    )

    assert q7_device.b01_q7_properties
    assert q7_device.b01_q7_properties.set_mode.call_count == 1

    q7_device.b01_q7_properties.set_mode.assert_called_with(CleanTypeMapping.VACUUM)


async def test_update_success_q7_cleaning_cycles(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    q7_device: FakeDevice,
) -> None:
    """Test allowed changing values for Q7 cleaning cycles select entity."""
    entity_id = "select.roborock_q7_cleaning_cycles"
    assert hass.states.get(entity_id) is not None

    await hass.services.async_call(
        "select",
        SelectService.SELECT_OPTION,
        service_data={"option": "two"},
        blocking=True,
        target={"entity_id": entity_id},
    )

    assert q7_device.b01_q7_properties
    assert q7_device.b01_q7_properties.set_repeat_state.call_count == 1
    q7_device.b01_q7_properties.set_repeat_state.assert_called_with(
        CleanRepeatMapping.TWO
    )


async def test_update_failure_q7_cleaning_cycles(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    q7_device: FakeDevice,
) -> None:
    """Test failure when setting Q7 cleaning cycles."""
    assert q7_device.b01_q7_properties
    q7_device.b01_q7_properties.set_repeat_state.side_effect = RoborockException
    entity_id = "select.roborock_q7_cleaning_cycles"
    assert hass.states.get(entity_id) is not None

    with pytest.raises(HomeAssistantError, match="Error while calling cleaning_cycles"):
        await hass.services.async_call(
            "select",
            SelectService.SELECT_OPTION,
            service_data={"option": "two"},
            blocking=True,
            target={"entity_id": entity_id},
        )


async def test_q7_cleaning_cycles_state(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
) -> None:
    """Test Q7 cleaning cycles select state and options."""
    entity_id = "select.roborock_q7_cleaning_cycles"
    state = hass.states.get(entity_id)

    assert state is not None
    assert state.state == "one"
    assert state.attributes["options"] == ["one", "two"]


@pytest.fixture
def zeo_device(fake_devices: list[FakeDevice]) -> FakeDevice:
    """Get the fake Zeo washing machine device."""
    return next(device for device in fake_devices if getattr(device, "zeo", None))


async def test_update_success_zeo_program(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    zeo_device: FakeDevice,
) -> None:
    """Test changing values for A01 Zeo select entities."""
    option = ZeoProgram.keys()[0]
    entity_id = entity_registry.async_get_entity_id(
        "select", DOMAIN, "program_zeo_duid"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id) is not None

    await hass.services.async_call(
        "select",
        SelectService.SELECT_OPTION,
        service_data={"option": option},
        blocking=True,
        target={"entity_id": entity_id},
    )

    assert zeo_device.zeo
    zeo_device.zeo.set_value.assert_awaited_once_with(
        RoborockZeoProtocol.PROGRAM,
        ZeoProgram.as_dict()[option],
    )


async def test_current_option_zeo_program() -> None:
    """Test current option retrieval for A01 Zeo select entities."""
    coordinator = Mock(
        duid_slug="zeo_duid",
        device_info=Mock(),
        data={RoborockZeoProtocol.PROGRAM: 1},
        api=AsyncMock(),
        async_request_refresh=AsyncMock(),
    )
    entity = RoborockSelectEntityA01(coordinator, A01_SELECT_DESCRIPTIONS[0])

    assert entity.current_option == "1"
    coordinator.data = {}
    assert entity.current_option is None
    coordinator.data = {RoborockZeoProtocol.PROGRAM: None}
    assert entity.current_option is None


async def test_update_failure_zeo_program(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    zeo_device: FakeDevice,
) -> None:
    """Test failure while setting an A01 Zeo select option."""
    assert zeo_device.zeo
    zeo_device.zeo.set_value.side_effect = RoborockException
    option = ZeoProgram.keys()[0]
    entity_id = entity_registry.async_get_entity_id(
        "select", DOMAIN, "program_zeo_duid"
    )
    assert entity_id is not None

    with pytest.raises(HomeAssistantError, match="Error while calling program"):
        await hass.services.async_call(
            "select",
            SelectService.SELECT_OPTION,
            service_data={"option": option},
            blocking=True,
            target={"entity_id": entity_id},
        )


async def test_update_failure_zeo_invalid_option() -> None:
    """Test invalid option handling in A01 select entity."""
    coordinator = Mock(
        duid_slug="zeo_duid",
        device_info=Mock(),
        data={},
        api=AsyncMock(),
        async_request_refresh=AsyncMock(),
    )
    entity = RoborockSelectEntityA01(coordinator, A01_SELECT_DESCRIPTIONS[0])

    with pytest.raises(ServiceValidationError):
        await entity.async_select_option("invalid_option")

    coordinator.api.set_value.assert_not_called()


async def test_q10_cleaning_mode_select_current_option(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    fake_q10_vacuum: FakeDevice,
) -> None:
    """Test Q10 cleaning mode select entity current option."""
    entity_id = "select.roborock_q10_s5_cleaning_mode"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    options = state.attributes.get("options")
    assert options is not None
    assert set(options) == {"vac_and_mop", "vacuum", "mop", "customized"}

    assert fake_q10_vacuum.b01_q10_properties
    fake_q10_vacuum.b01_q10_properties.status.update_from_dps(
        {B01_Q10_DP.CLEAN_MODE: YXCleanType.VAC_AND_MOP.code}
    )
    await hass.async_block_till_done()

    updated_state = hass.states.get(entity_id)
    assert updated_state is not None
    assert updated_state.state == "vac_and_mop"


async def test_q10_cleaning_mode_select_update_success(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    fake_q10_vacuum: FakeDevice,
) -> None:
    """Test setting Q10 cleaning mode select option."""
    entity_id = "select.roborock_q10_s5_cleaning_mode"
    assert hass.states.get(entity_id) is not None

    # Test setting value
    await hass.services.async_call(
        "select",
        SelectService.SELECT_OPTION,
        service_data={"option": "vac_and_mop"},
        blocking=True,
        target={"entity_id": entity_id},
    )

    assert fake_q10_vacuum.b01_q10_properties
    assert fake_q10_vacuum.b01_q10_properties.vacuum.set_clean_mode.call_count == 1
    fake_q10_vacuum.b01_q10_properties.vacuum.set_clean_mode.assert_called_once_with(
        YXCleanType.VAC_AND_MOP
    )


async def test_q10_cleaning_mode_select_update_failure(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    fake_q10_vacuum: FakeDevice,
) -> None:
    """Test failure when setting Q10 cleaning mode."""
    assert fake_q10_vacuum.b01_q10_properties
    fake_q10_vacuum.b01_q10_properties.vacuum.set_clean_mode.side_effect = (
        RoborockException
    )
    entity_id = "select.roborock_q10_s5_cleaning_mode"
    assert hass.states.get(entity_id) is not None

    with pytest.raises(HomeAssistantError, match="cleaning_mode"):
        await hass.services.async_call(
            "select",
            SelectService.SELECT_OPTION,
            service_data={"option": "vac_and_mop"},
            blocking=True,
            target={"entity_id": entity_id},
        )


async def test_q10_cleaning_mode_select_invalid_option(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    fake_q10_vacuum: FakeDevice,
) -> None:
    """Test invalid option raises ServiceValidationError."""
    entity_id = "select.roborock_q10_s5_cleaning_mode"
    assert hass.states.get(entity_id) is not None

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "select",
            SelectService.SELECT_OPTION,
            service_data={"option": "invalid_option"},
            blocking=True,
            target={"entity_id": entity_id},
        )

    assert fake_q10_vacuum.b01_q10_properties
    fake_q10_vacuum.b01_q10_properties.vacuum.set_clean_mode.assert_not_called()


@pytest.mark.parametrize("platforms", [[Platform.SELECT]])
async def test_zeo_request_protocols_filtered_by_schema(
    hass: HomeAssistant,
    mock_roborock_entry: MockConfigEntry,
    fake_devices: list[FakeDevice],
) -> None:
    """Test that Zeo request protocols are filtered by the device's supported schema IDs, ensuring correct entities are created."""
    # Find the first Zeo device
    zeo_device_1 = next(
        (device for device in fake_devices if device.zeo is not None),
        None,
    )
    assert zeo_device_1 is not None

    # Create a second Zeo device without softener in its schema
    zeo_device_2 = copy.deepcopy(zeo_device_1)
    zeo_device_2.device_info.duid = "zeo_duid_2"
    zeo_device_2._duid = "zeo_duid_2"
    zeo_device_2.device_info.name = "Zeo Two"
    zeo_device_2._name = "Zeo Two"
    zeo_device_2.device_info.sn = "zeo_sn_2"

    # Exclude softener parameters: 214 (SOFTENER_TYPE) and 227 (SOFTENER_EMPTY)
    zeo_device_2.product.schema = [
        schema
        for schema in zeo_device_2.product.schema
        if schema.id not in ("214", "227")
    ]

    # Add the second device to the list of fake devices
    fake_devices.append(zeo_device_2)

    # Now set up the integration
    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)
    await hass.async_block_till_done()

    # Verify that the first Zeo device has both detergent and softener entities
    assert hass.states.get("select.zeo_one_detergent_type") is not None
    assert hass.states.get("select.zeo_one_softener_type") is not None

    # Verify that the second Zeo device has detergent entities but NOT softener entities
    assert hass.states.get("select.zeo_two_detergent_type") is not None
    assert hass.states.get("select.zeo_two_softener_type") is None
