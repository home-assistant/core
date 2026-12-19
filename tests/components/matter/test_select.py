"""Test Matter select entities."""

from unittest.mock import MagicMock, call

from chip.clusters import Objects as clusters
from chip.clusters.ClusterObjects import ClusterAttributeDescriptor
from matter_server.client.models.node import MatterNode
from matter_server.common import custom_clusters
from matter_server.common.helpers.util import create_attribute_path_from_attribute
import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .common import (
    set_node_attribute,
    snapshot_matter_entities,
    trigger_subscription_callback,
)


@pytest.fixture
def platform() -> Platform:
    """Return the platform under test."""
    return Platform.SELECT


@pytest.mark.usefixtures("matter_devices")
async def test_selects(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test selects."""
    snapshot_matter_entities(hass, entity_registry, snapshot, Platform.SELECT)


@pytest.mark.parametrize("node_fixture", ["mock_dimmable_light"])
async def test_mode_select_entities(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test select entities are created for the ModeSelect cluster attributes."""
    state = hass.states.get("select.mock_dimmable_light_led_color")
    assert state
    assert state.state == "Aqua"
    assert state.attributes["options"] == [
        "Red",
        "Orange",
        "Lemon",
        "Lime",
        "Green",
        "Teal",
        "Cyan",
        "Aqua",
        "Blue",
        "Violet",
        "Magenta",
        "Pink",
        "White",
    ]
    # name should be derived from description attribute
    assert state.attributes["friendly_name"] == "Mock Dimmable Light LED Color"
    set_node_attribute(matter_node, 6, 80, 3, 1)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("select.mock_dimmable_light_led_color")
    assert state.state == "Orange"
    # test select option
    await hass.services.async_call(
        "select",
        "select_option",
        {
            "entity_id": "select.mock_dimmable_light_led_color",
            "option": "Lime",
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=6,
        command=clusters.ModeSelect.Commands.ChangeToMode(newMode=3),
    )


@pytest.mark.parametrize("node_fixture", ["mock_dimmable_light"])
async def test_attribute_select_entities(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test select entities are created for attribute based discovery schema(s)."""
    entity_id = "select.mock_dimmable_light_power_on_behavior"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "previous"
    assert state.attributes["options"] == ["on", "off", "toggle", "previous"]
    assert state.attributes["friendly_name"] == "Mock Dimmable Light Power-on behavior"
    set_node_attribute(matter_node, 1, 6, 16387, 1)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state.state == "on"
    await hass.services.async_call(
        "select",
        "select_option",
        {
            "entity_id": entity_id,
            "option": "off",
        },
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.OnOff.Attributes.StartUpOnOff,
        ),
        value=0,
    )
    # test that an invalid value (e.g. 253) leads to an unknown state
    set_node_attribute(matter_node, 1, 6, 16387, 253)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state.state == "unknown"


@pytest.mark.parametrize("node_fixture", ["silabs_laundrywasher"])
async def test_list_select_entities(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test ListSelect entities from a laundrywasher fixture."""
    state = hass.states.get("select.laundrywasher_temperature_level")
    assert state
    assert state.state == "Colors"
    assert state.attributes["options"] == ["Cold", "Colors", "Whites"]
    # Change temperature_level
    set_node_attribute(matter_node, 1, 86, 4, 0)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("select.laundrywasher_temperature_level")
    assert state.state == "Cold"
    # test select option
    await hass.services.async_call(
        "select",
        "select_option",
        {
            "entity_id": "select.laundrywasher_temperature_level",
            "option": "Whites",
        },
        blocking=True,
    )
    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.TemperatureControl.Commands.SetTemperature(
            targetTemperatureLevel=2
        ),
    )
    # test that an invalid value (e.g. 253) leads to an unknown state
    set_node_attribute(matter_node, 1, 86, 4, 253)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("select.laundrywasher_temperature_level")
    assert state.state == "unknown"

    # SpinSpeedCurrent
    matter_client.write_attribute.reset_mock()
    state = hass.states.get("select.laundrywasher_spin_speed")
    assert state
    assert state.state == "Off"
    assert state.attributes["options"] == ["Off", "Low", "Medium", "High"]
    set_node_attribute(matter_node, 1, 83, 1, 3)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("select.laundrywasher_spin_speed")
    assert state.state == "High"
    # test select option
    await hass.services.async_call(
        "select",
        "select_option",
        {
            "entity_id": "select.laundrywasher_spin_speed",
            "option": "High",
        },
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.LaundryWasherControls.Attributes.SpinSpeedCurrent,
        ),
        value=3,
    )
    # test that an invalid value (e.g. 253) leads to an unknown state
    set_node_attribute(matter_node, 1, 83, 1, 253)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("select.laundrywasher_spin_speed")
    assert state.state == "unknown"


@pytest.mark.parametrize("node_fixture", ["silabs_laundrywasher"])
async def test_map_select_entities(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test MatterMapSelectEntity entities from a laundrywasher fixture."""
    # NumberOfRinses
    state = hass.states.get("select.laundrywasher_number_of_rinses")
    assert state
    assert state.state == "off"
    assert state.attributes["options"] == ["off", "normal"]
    set_node_attribute(matter_node, 1, 83, 2, 1)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("select.laundrywasher_number_of_rinses")
    assert state.state == "normal"


@pytest.mark.parametrize("node_fixture", ["mock_pump"])
async def test_pump(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test MatterAttributeSelectEntity entities from a pump fixture."""
    # OperationMode
    state = hass.states.get("select.mock_pump_mode")
    assert state
    assert state.state == "normal"
    assert state.attributes["options"] == ["normal", "minimum", "maximum", "local"]

    set_node_attribute(matter_node, 1, 512, 32, 3)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("select.mock_pump_mode")
    assert state.state == "local"


@pytest.mark.parametrize("node_fixture", ["aqara_camera_hub_g350"])
async def test_camera_night_vision(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the CameraAvStreamManagement night vision select."""
    entity_id = "select.aqara_camera_hub_g350_night_vision"
    # fixture reports NightVision as TriStateAutoEnum.kAuto
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "auto"
    assert state.attributes["options"] == ["off", "on", "auto"]

    attribute_path = create_attribute_path_from_attribute(
        endpoint_id=2,
        attribute=clusters.CameraAvStreamManagement.Attributes.NightVision,
    )
    set_node_attribute(matter_node, 2, 1361, 22, 0)
    await trigger_subscription_callback(
        hass,
        matter_client,
        data=0,
        node_id=matter_node.node_id,
        attribute_path=attribute_path,
    )
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "off"
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id, "option": "on"},
        blocking=True,
    )
    assert matter_client.write_attribute.call_args_list == [
        call(node_id=matter_node.node_id, attribute_path=attribute_path, value=1)
    ]

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id, "option": "auto"},
        blocking=True,
    )
    assert matter_client.write_attribute.call_args_list[1] == call(
        node_id=matter_node.node_id, attribute_path=attribute_path, value=2
    )
    assert matter_client.write_attribute.call_count == 2

    # an unrecognized raw value should not be reported as a known state
    set_node_attribute(matter_node, 2, 1361, 22, 253)
    await trigger_subscription_callback(
        hass,
        matter_client,
        data=253,
        node_id=matter_node.node_id,
        attribute_path=attribute_path,
    )
    state = hass.states.get(entity_id)
    assert state.state == "unknown"


@pytest.mark.parametrize("node_fixture", ["aqara_camera_hub_g350"])
@pytest.mark.parametrize(
    ("attributes", "night_vision_entity_expected"),
    [
        pytest.param({}, True, id="night-vision-feature-set"),
        pytest.param(
            {
                "2/1361/65532": 1055
                & ~int(clusters.CameraAvStreamManagement.Bitmaps.Feature.kNightVision)
            },
            False,
            id="night-vision-feature-unset",
        ),
    ],
)
async def test_camera_night_vision_discovery(
    hass: HomeAssistant,
    matter_node: MatterNode,
    night_vision_entity_expected: bool,
) -> None:
    """Test the night vision select is only discovered when its feature bit is set."""
    entity_id = "select.aqara_camera_hub_g350_night_vision"
    assert (hass.states.get(entity_id) is not None) == night_vision_entity_expected


@pytest.mark.parametrize("node_fixture", ["mock_microwave_oven"])
async def test_microwave_oven(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test ListSelect entity from a microwave oven fixture."""

    # SupportedWatts    from MicrowaveOvenControl cluster (1/96/6)
    # SelectedWattIndex from MicrowaveOvenControl cluster (1/96/7)
    matter_client.write_attribute.reset_mock()
    state = hass.states.get("select.mock_microwave_oven_power_level_w")
    assert state
    assert state.state == "1000"
    assert state.attributes["options"] == [
        "100",
        "200",
        "300",
        "400",
        "500",
        "600",
        "700",
        "800",
        "900",
        "1000",
    ]

    # test select option
    await hass.services.async_call(
        "select",
        "select_option",
        {
            "entity_id": "select.mock_microwave_oven_power_level_w",
            "option": "900",
        },
        blocking=True,
    )
    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.MicrowaveOvenControl.Commands.SetCookingParameters(
            wattSettingIndex=8
        ),
    )


@pytest.mark.parametrize("node_fixture", ["secuyou_smart_lock"])
async def test_door_lock_operating_mode_select(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test Door Lock Operating Mode select entity discovery and interaction.

    Verifies:
    - Options are filtered based on SupportedOperatingModes bitmap
    - Attribute updates reflect current option
    - Selecting an option writes correct enum value
    """
    entity_id = "select.secuyou_smart_lock_operating_mode"
    state = hass.states.get(entity_id)
    assert state, "Missing operating mode select entity"
    # According to the spec, bit=0 means supported and bit=1 means not supported.
    # The fixture bitmap clears bits 0, 2, and 3, so the supported modes are
    # Normal, Privacy, and NoRemoteLockUnlock; the other bits are set (not
    # supported).
    assert set(state.attributes["options"]) == {
        "normal",
        "privacy",
        "no_remote_lock_unlock",
    }
    # Verify that the initial state is part of the allowed options
    assert state.state in state.attributes["options"]

    # Dynamically obtain ids instead of hardcoding
    door_lock_cluster_id = clusters.DoorLock.Attributes.OperatingMode.cluster_id
    operating_mode_attr_id = clusters.DoorLock.Attributes.OperatingMode.attribute_id

    # Change OperatingMode attribute on the node to a supported mode ('privacy')
    set_node_attribute(
        matter_node,
        1,
        door_lock_cluster_id,
        operating_mode_attr_id,
        clusters.DoorLock.Enums.OperatingModeEnum.kPrivacy,
    )
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state.state == "privacy"

    # Select another supported option (NoRemoteLockUnlock) via service
    # to validate mapping
    matter_client.write_attribute.reset_mock()
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id, "option": "no_remote_lock_unlock"},
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.DoorLock.Attributes.OperatingMode,
        ),
        value=clusters.DoorLock.Enums.OperatingModeEnum.kNoRemoteLockUnlock,
    )


@pytest.mark.parametrize("node_fixture", ["mock_chime"])
async def test_chime_select(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test select entity for the Chime cluster's SelectedChime attribute."""
    entity_id = "select.mock_chime_chime_sound"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "Classic Ding Dong"
    assert state.attributes["options"] == [
        "Classic Ding Dong",
        "Merry Melodies",
        "Digital Alert",
    ]

    set_node_attribute(matter_node, 1, 1366, 1, 2)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state.state == "Merry Melodies"

    matter_client.write_attribute.reset_mock()
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id, "option": "Classic Ding Dong"},
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.Chime.Attributes.SelectedChime,
        ),
        value=1,
    )


@pytest.mark.parametrize("node_fixture", ["wago_home_relay_16a"])
async def test_wago_switch_type_select(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test select entity for the WAGO custom cluster SwitchType attribute."""
    entity_id = "select.home_relay_16a_thread_switch_type"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "switch"
    assert state.attributes["options"] == ["switch", "button"]

    set_node_attribute(matter_node, 0, 355793920, 1, 0)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state.state == "button"

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id, "option": "switch"},
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=0,
            attribute=custom_clusters.WagoCluster.Attributes.SwitchType,
        ),
        value=1,
    )


@pytest.mark.parametrize("node_fixture", ["wago_home_relay_16a"])
async def test_wago_connection_mode_select(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test select entity for the WAGO custom cluster DirectlyConnected attribute."""
    entity_id = "select.home_relay_16a_thread_connection_mode"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "directly_connected"
    assert state.attributes["options"] == ["directly_connected", "matter_only"]

    set_node_attribute(matter_node, 0, 355793920, 0, False)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state.state == "matter_only"

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id, "option": "matter_only"},
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=0,
            attribute=custom_clusters.WagoCluster.Attributes.DirectlyConnected,
        ),
        value=False,
    )

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id, "option": "directly_connected"},
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 2
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=0,
            attribute=custom_clusters.WagoCluster.Attributes.DirectlyConnected,
        ),
        value=True,
    )


@pytest.mark.parametrize("node_fixture", ["wago_home_blind_control"])
async def test_wago_travel_time_mode_select(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test select entity for the WAGO WindowCovering ManualMode attribute."""
    entity_id = "select.home_blind_wi_fi_travel_time_mode"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "manual"
    assert state.attributes["options"] == ["automatic", "manual"]

    set_node_attribute(matter_node, 1, 258, 355729412, False)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state.state == "automatic"

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id, "option": "automatic"},
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.WindowCovering.Attributes.WagoManualMode,
        ),
        value=False,
    )

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id, "option": "manual"},
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 2
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.WindowCovering.Attributes.WagoManualMode,
        ),
        value=True,
    )


@pytest.mark.parametrize("node_fixture", ["wago_home_blind_control"])
async def test_wago_blind_type_select(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test select entity for the WAGO WindowCovering BlindType attribute."""
    entity_id = "select.home_blind_wi_fi_blind_type"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "roller_shutter"
    assert state.attributes["options"] == ["roller_shutter", "venetian_blind"]

    set_node_attribute(matter_node, 1, 258, 355729413, 1)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state.state == "venetian_blind"

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id, "option": "venetian_blind"},
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.WindowCovering.Attributes.WagoBlindType,
        ),
        value=1,
    )

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id, "option": "roller_shutter"},
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 2
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.WindowCovering.Attributes.WagoBlindType,
        ),
        value=0,
    )


@pytest.mark.parametrize("node_fixture", ["aqara_led_strip_t2"])
async def test_aqara_led_strip_t2(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test select entities on Aqara LED Strip T2."""
    state = hass.states.get("select.aqara_led_strip_t2_music_sync_effect")
    assert state
    assert state.state == "pulse"

    await hass.services.async_call(
        "select",
        "select_option",
        {
            "entity_id": "select.aqara_led_strip_t2_music_sync_effect",
            "option": "flash",
        },
        blocking=True,
    )

    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=custom_clusters.AqaraLightingCluster.Attributes.MusicSyncEffect,
        ),
        value=custom_clusters.AqaraLightingCluster.Enums.MusicSyncEffectIDEnum.kBlink,
    )

    set_node_attribute(matter_node, 1, 291503119, 21, 4)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("select.aqara_led_strip_t2_music_sync_effect")
    assert state
    assert state.state == "flash"


@pytest.mark.parametrize("node_fixture", ["aqara_presence_fp400"])
@pytest.mark.parametrize(
    (
        "entity_id",
        "initial_option",
        "target_option",
        "attribute",
        "attribute_id",
        "expected_value",
    ),
    [
        pytest.param(
            "select.aqara_spatial_multi_sensor_fp400_mounting_location",
            "wall",
            "ceiling",
            custom_clusters.AqaraAmbientSensingConfigurationCluster.Attributes.InstallModeSelection,
            0,
            2,
            id="mounting_location",
        ),
        pytest.param(
            "select.aqara_spatial_multi_sensor_fp400_wall_mounting_position",
            "wall",
            "left_corner",
            custom_clusters.AqaraAmbientSensingConfigurationCluster.Attributes.SideInstallSelection,
            2,
            2,
            id="wall_mounting_position",
        ),
        pytest.param(
            "select.aqara_spatial_multi_sensor_fp400_invert_coordinates",
            "auto",
            "enabled",
            custom_clusters.AqaraAmbientSensingConfigurationCluster.Attributes.CoordinateReverseSetting,
            45,
            1,
            id="invert_coordinates",
        ),
        pytest.param(
            "select.aqara_spatial_multi_sensor_fp400_direction_detection",
            "omnidirectional",
            "left_right",
            custom_clusters.AqaraAmbientSensingConfigurationCluster.Attributes.DetectionDirectionSetting,
            46,
            1,
            id="direction_detection",
        ),
        pytest.param(
            "select.aqara_spatial_multi_sensor_fp400_approach_distance",
            "far",
            "near",
            custom_clusters.AqaraAmbientSensingConfigurationCluster.Attributes.ProximityDistanceLevelSetting,
            47,
            2,
            id="approach_distance",
        ),
    ],
)
async def test_aqara_presence_fp400_selects(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    initial_option: str,
    target_option: str,
    attribute: type[ClusterAttributeDescriptor],
    attribute_id: int,
    expected_value: int,
) -> None:
    """Test select entities on Aqara Spatial Multi-Sensor FP400."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == initial_option

    await hass.services.async_call(
        "select",
        "select_option",
        {
            "entity_id": entity_id,
            "option": target_option,
        },
        blocking=True,
    )

    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=attribute,
        ),
        value=expected_value,
    )

    set_node_attribute(matter_node, 1, 291503114, attribute_id, expected_value)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == target_option


@pytest.mark.parametrize("node_fixture", ["zimi_smarter_switch_6_gang"])
@pytest.mark.parametrize(
    (
        "entity_id",
        "initial_option",
        "target_option",
        "endpoint_id",
        "attribute",
        "expected_value",
    ),
    [
        pytest.param(
            "select.smsw6_led_brightness_mode",
            "auto_adjust",
            "fixed",
            0,
            custom_clusters.ZimiSenoaCluster.Attributes.LEDMode,
            custom_clusters.ZimiSenoaCluster.Enums.LEDModeEnum.kFixed,
            id="led_brightness_mode",
        ),
        pytest.param(
            "select.smsw6_all_buttons_led_on_color",
            "2700_k",
            "red",
            0,
            custom_clusters.ZimiSenoaCluster.Attributes.OnColor,
            1,
            id="all_buttons_led_on_color",
        ),
        pytest.param(
            "select.smsw6_all_buttons_led_off_color",
            "blue",
            "no_color",
            0,
            custom_clusters.ZimiSenoaCluster.Attributes.OffColor,
            0,
            id="all_buttons_led_off_color",
        ),
        pytest.param(
            "select.smsw6_top_left_led_on_color",
            "device_default",
            "red",
            1,
            custom_clusters.ZimiSwitchCluster.Attributes.OnColor,
            1,
            id="led_on_color",
        ),
        pytest.param(
            "select.smsw6_top_left_led_off_color",
            "device_default",
            "no_color",
            1,
            custom_clusters.ZimiSwitchCluster.Attributes.OffColor,
            0,
            id="led_off_color",
        ),
        pytest.param(
            "select.smsw6_top_left_led_on_white_tone",
            "device_default",
            "30",
            1,
            custom_clusters.ZimiSwitchCluster.Attributes.OnSoftTone,
            30,
            id="led_on_white_tone",
        ),
        pytest.param(
            "select.smsw6_top_left_led_off_white_tone",
            "device_default",
            "100",
            1,
            custom_clusters.ZimiSwitchCluster.Attributes.OffSoftTone,
            100,
            id="led_off_white_tone",
        ),
    ],
)
async def test_zimi_selects(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    initial_option: str,
    target_option: str,
    endpoint_id: int,
    attribute: type[ClusterAttributeDescriptor],
    expected_value: int,
) -> None:
    """Test select entities on the Zimi Smarter Switch."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == initial_option

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id, "option": target_option},
        blocking=True,
    )

    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=endpoint_id,
            attribute=attribute,
        ),
        value=expected_value,
    )

    set_node_attribute(
        matter_node,
        endpoint_id,
        attribute.cluster_id,
        attribute.attribute_id,
        expected_value,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == target_option


@pytest.mark.parametrize("node_fixture", ["zimi_smarter_switch_6_gang"])
async def test_zimi_button_led_device_default(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test a Zimi button's own LED setting can be set back to the device default."""
    entity_id = "select.smsw6_top_left_led_on_color"
    set_node_attribute(matter_node, 1, 354614273, 32, 1)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "red"

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id, "option": "device_default"},
        blocking=True,
    )

    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=custom_clusters.ZimiSwitchCluster.Attributes.OnColor,
        ),
        value=None,
    )

    set_node_attribute(matter_node, 1, 354614273, 32, None)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "device_default"


@pytest.mark.parametrize("node_fixture", ["zimi_smarter_switch_6_gang"])
async def test_zimi_button_led_white_tone_nearest_step(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test a Zimi button's own LED white tone shows the nearest step."""
    set_node_attribute(matter_node, 1, 354614273, 33, 43)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("select.smsw6_top_left_led_on_white_tone")
    assert state
    assert state.state == "40"
