"""Tests for the WLED light platform."""

from collections.abc import Generator
from copy import deepcopy
from typing import Any
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_object_fixture,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion
from wled import Device as WLEDDevice, WLEDConnectionError, WLEDError

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntityCapabilityAttribute,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.components.wled.const import (
    CONF_COLD_WHITE_KELVIN,
    CONF_KEEP_MAIN_LIGHT,
    CONF_WARM_WHITE_KELVIN,
    DOMAIN,
    SCAN_INTERVAL,
)
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    EntityCapabilityAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

pytestmark = pytest.mark.usefixtures("init_integration")

WHITE_KELVIN_RANGE_OPTIONS = {
    CONF_KEEP_MAIN_LIGHT: False,
    CONF_WARM_WHITE_KELVIN: 3000,
    CONF_COLD_WHITE_KELVIN: 6500,
}
WS2805_LED_CONFIG = {"ins": [{"start": 0, "len": 178, "type": 32}]}


@pytest.fixture(autouse=True)
def override_platforms() -> Generator[None]:
    """Override PLATFORMS."""
    with patch("homeassistant.components.wled.PLATFORMS", [Platform.LIGHT]):
        yield


@pytest.mark.parametrize(
    "device_fixture", ["cct", "rgb_single_segment", "rgb", "rgb_websocket", "rgbw"]
)
async def test_snapshots(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test snapshots of the platform."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_segment_with_sparse_ids(
    hass: HomeAssistant,
    mock_wled: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test segment lights still set up after a segment in the middle is deleted."""
    data = await async_load_json_object_fixture(hass, "rgb.json", DOMAIN)
    data["state"]["seg"][1]["id"] = 2
    mock_wled.update.return_value = WLEDDevice.from_dict(data)

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get("light.wled_rgb_light_segment_2"))
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.RGB
    ]


async def test_segment_change_state(
    hass: HomeAssistant,
    mock_wled: MagicMock,
) -> None:
    """Test the change of state of the WLED segments."""
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {
            TargetKey.ENTITY_ID: "light.wled_rgb_light",
            LightServiceArgument.TRANSITION: 5,
        },
        blocking=True,
    )
    assert mock_wled.segment.call_count == 1
    mock_wled.segment.assert_called_with(
        on=False,
        segment_id=0,
        transition=50,
    )

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            LightServiceArgument.BRIGHTNESS: 42,
            LightServiceArgument.EFFECT: "Chase",
            TargetKey.ENTITY_ID: "light.wled_rgb_light",
            LightServiceArgument.RGB_COLOR: [255, 0, 0],
            LightServiceArgument.TRANSITION: 5,
        },
        blocking=True,
    )
    assert mock_wled.segment.call_count == 2
    mock_wled.segment.assert_called_with(
        brightness=42,
        color_primary=(255, 0, 0),
        effect="Chase",
        on=True,
        segment_id=0,
        transition=50,
    )


async def test_main_change_state(
    hass: HomeAssistant,
    mock_wled: MagicMock,
) -> None:
    """Test the change of state of the WLED main light control."""
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {
            TargetKey.ENTITY_ID: "light.wled_rgb_light_main",
            LightServiceArgument.TRANSITION: 5,
        },
        blocking=True,
    )
    assert mock_wled.master.call_count == 1
    mock_wled.master.assert_called_with(
        on=False,
        transition=50,
    )

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            LightServiceArgument.BRIGHTNESS: 42,
            TargetKey.ENTITY_ID: "light.wled_rgb_light_main",
            LightServiceArgument.TRANSITION: 5,
        },
        blocking=True,
    )
    assert mock_wled.master.call_count == 2
    mock_wled.master.assert_called_with(
        brightness=42,
        on=True,
        transition=50,
    )

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {
            TargetKey.ENTITY_ID: "light.wled_rgb_light_main",
            LightServiceArgument.TRANSITION: 5,
        },
        blocking=True,
    )
    assert mock_wled.master.call_count == 3
    mock_wled.master.assert_called_with(
        on=False,
        transition=50,
    )

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            LightServiceArgument.BRIGHTNESS: 42,
            TargetKey.ENTITY_ID: "light.wled_rgb_light_main",
            LightServiceArgument.TRANSITION: 5,
        },
        blocking=True,
    )
    assert mock_wled.master.call_count == 4
    mock_wled.master.assert_called_with(
        brightness=42,
        on=True,
        transition=50,
    )


@pytest.mark.parametrize("device_fixture", ["rgb_single_segment"])
async def test_dynamically_handle_segments(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_wled: MagicMock,
) -> None:
    """Test if a new/deleted segment is dynamically added/removed."""
    assert (segment0 := hass.states.get("light.wled_rgb_light"))
    assert segment0.state == STATE_ON
    assert not hass.states.get("light.wled_rgb_light_main")
    assert not hass.states.get("light.wled_rgb_light_segment_1")

    return_value = mock_wled.update.return_value
    mock_wled.update.return_value = WLEDDevice.from_dict(
        await async_load_json_object_fixture(hass, "rgb.json", DOMAIN)
    )

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (main := hass.states.get("light.wled_rgb_light_main"))
    assert main.state == STATE_ON
    assert (segment0 := hass.states.get("light.wled_rgb_light"))
    assert segment0.state == STATE_ON
    assert (segment1 := hass.states.get("light.wled_rgb_light_segment_1"))
    assert segment1.state == STATE_ON

    # Test adding if segment shows up again, including the main entity
    mock_wled.update.return_value = return_value
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (main := hass.states.get("light.wled_rgb_light_main"))
    assert main.state == STATE_UNAVAILABLE
    assert (segment0 := hass.states.get("light.wled_rgb_light"))
    assert segment0.state == STATE_ON
    assert (segment1 := hass.states.get("light.wled_rgb_light_segment_1"))
    assert segment1.state == STATE_UNAVAILABLE


@pytest.mark.parametrize("device_fixture", ["rgb_single_segment"])
async def test_single_segment_behavior(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_wled: MagicMock,
) -> None:
    """Test the behavior of the integration with a single segment."""
    device = mock_wled.update.return_value

    assert not hass.states.get("light.wled_rgb_light_main")
    assert (state := hass.states.get("light.wled_rgb_light"))
    assert state.state == STATE_ON

    # Test segment brightness takes main into account
    device.state.brightness = 100
    device.state.segments[0].brightness = 255
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get("light.wled_rgb_light"))
    assert state.attributes.get(LightEntityStateAttribute.BRIGHTNESS) == 100

    # Test segment is off when main is off
    device.state.on = False
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    state = hass.states.get("light.wled_rgb_light")
    assert state
    assert state.state == STATE_OFF

    # Test main is turned off when turning off a single segment
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {
            TargetKey.ENTITY_ID: "light.wled_rgb_light",
            LightServiceArgument.TRANSITION: 5,
        },
        blocking=True,
    )
    assert mock_wled.master.call_count == 1
    mock_wled.master.assert_called_with(
        on=False,
        transition=50,
    )

    # Test main is turned on when turning on a single segment, and segment
    # brightness is set to 255.
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "light.wled_rgb_light",
            LightServiceArgument.TRANSITION: 5,
            LightServiceArgument.BRIGHTNESS: 42,
        },
        blocking=True,
    )
    assert mock_wled.segment.call_count == 1
    assert mock_wled.master.call_count == 2
    mock_wled.segment.assert_called_with(
        on=True, segment_id=0, brightness=255, transition=50
    )
    mock_wled.master.assert_called_with(on=True, transition=50, brightness=42)


@pytest.mark.parametrize(
    ("side_effect", "expected_state", "expected_translation_key"),
    [
        (WLEDError, STATE_ON, "invalid_response_wled_error"),
        (WLEDConnectionError, STATE_UNAVAILABLE, "connection_error"),
    ],
)
async def test_light_errors(
    hass: HomeAssistant,
    mock_wled: MagicMock,
    side_effect: Exception,
    expected_state: str,
    expected_translation_key: str,
) -> None:
    """Test error handling of the WLED lights."""
    mock_wled.segment.side_effect = side_effect

    with pytest.raises(HomeAssistantError) as ex:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_OFF,
            {TargetKey.ENTITY_ID: "light.wled_rgb_light"},
            blocking=True,
        )

    assert ex.value.translation_domain == DOMAIN
    assert ex.value.translation_key == expected_translation_key

    assert (state := hass.states.get("light.wled_rgb_light"))
    assert state.state == expected_state
    assert mock_wled.segment.call_count == 1
    mock_wled.segment.assert_called_with(on=False, segment_id=0, transition=None)


@pytest.mark.parametrize("device_fixture", ["rgbw"])
async def test_rgbw_light(hass: HomeAssistant, mock_wled: MagicMock) -> None:
    """Test RGBW support for WLED."""
    assert (state := hass.states.get("light.wled_rgbw_light"))
    assert state.state == STATE_ON
    assert state.attributes.get(
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ) == [ColorMode.RGBW]
    assert state.attributes.get(LightEntityStateAttribute.COLOR_MODE) == ColorMode.RGBW
    assert state.attributes.get(LightEntityStateAttribute.RGBW_COLOR) == (
        255,
        0,
        0,
        139,
    )

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "light.wled_rgbw_light",
            LightServiceArgument.RGBW_COLOR: (255, 255, 255, 255),
        },
        blocking=True,
    )
    assert mock_wled.segment.call_count == 1
    mock_wled.segment.assert_called_with(
        color_primary=(255, 255, 255, 255),
        on=True,
        segment_id=0,
    )


@pytest.mark.parametrize("device_fixture", ["rgb_single_segment"])
async def test_single_segment_with_keep_main_light(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_wled: MagicMock,
) -> None:
    """Test the behavior of the integration with a single segment."""
    assert not hass.states.get("light.wled_rgb_light_main")

    hass.config_entries.async_update_entry(
        init_integration, options={CONF_KEEP_MAIN_LIGHT: True}
    )
    await hass.config_entries.async_reload(init_integration.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get("light.wled_rgb_light_main"))
    assert state.state == STATE_ON


@pytest.mark.parametrize("device_fixture", ["cct"])
async def test_cct_light(hass: HomeAssistant, mock_wled: MagicMock) -> None:
    """Test CCT support for WLED."""
    assert (state := hass.states.get("light.wled_cct_light"))
    assert state.state == STATE_ON
    assert state.attributes.get(
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ) == [
        ColorMode.COLOR_TEMP,
        ColorMode.RGBW,
    ]
    assert (
        state.attributes.get(LightEntityStateAttribute.COLOR_MODE)
        == ColorMode.COLOR_TEMP
    )
    assert (
        state.attributes.get(LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN)
        == 2000
    )
    assert (
        state.attributes.get(LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN)
        == 6535
    )
    assert state.attributes.get(LightEntityStateAttribute.COLOR_TEMP_KELVIN) == 2942

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "light.wled_cct_light",
            LightServiceArgument.COLOR_TEMP_KELVIN: 4321,
        },
        blocking=True,
    )
    assert mock_wled.segment.call_count == 1
    mock_wled.segment.assert_called_with(
        cct=130,
        color_primary=(0, 0, 0, 255),
        on=True,
        segment_id=0,
    )


@pytest.mark.parametrize(
    ("kelvin", "cct"),
    [
        pytest.param(4000, 118, id="mired_midpoint"),
        pytest.param(3000, 0, id="warm_white"),
        pytest.param(6500, 255, id="cold_white"),
    ],
)
@pytest.mark.parametrize("device_fixture", ["cct"])
async def test_cct_light_white_kelvin_range(
    hass: HomeAssistant,
    mock_wled: MagicMock,
    mock_config_entry: MockConfigEntry,
    kelvin: int,
    cct: int,
) -> None:
    """Test the configured white LED range drives the color temperature mapping."""
    hass.config_entries.async_update_entry(
        mock_config_entry, options=WHITE_KELVIN_RANGE_OPTIONS
    )
    await _async_load_segment(
        hass, mock_wled, mock_config_entry, 7, [0, 0, 0, 255], WS2805_LED_CONFIG
    )

    assert (state := hass.states.get("light.wled_cct_light"))
    assert state.attributes.get(ATTR_MIN_COLOR_TEMP_KELVIN) == 3000
    assert state.attributes.get(ATTR_MAX_COLOR_TEMP_KELVIN) == 6500
    # CCT 127 is 4099 K when mixed in mireds between 3000 and 6500 K
    assert state.attributes.get(ATTR_COLOR_TEMP_KELVIN) == 4099

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "light.wled_cct_light",
            LightServiceArgument.COLOR_TEMP_KELVIN: kelvin,
        },
        blocking=True,
    )
    mock_wled.segment.assert_called_with(
        cct=cct,
        color_primary=(0, 0, 0, 255),
        on=True,
        segment_id=0,
    )


@pytest.mark.parametrize("device_fixture", ["cct"])
@pytest.mark.parametrize(
    ("led_config", "kelvin_range"),
    [
        pytest.param(WS2805_LED_CONFIG, (3000, 6500), id="warm_and_cold_white"),
        pytest.param(
            {"cct": True, "ins": [{"start": 0, "len": 178, "type": 30}]},
            (2000, 6535),
            id="white_balance_correction_only",
        ),
        pytest.param(
            {"cr": True, "ins": [{"start": 0, "len": 178, "type": 32}]},
            (2000, 6535),
            id="cct_from_rgb",
        ),
        pytest.param(
            {
                "ins": [
                    {"start": 0, "len": 100, "type": 32},
                    {"start": 100, "len": 78, "type": 30},
                ]
            },
            (2000, 6535),
            id="partly_warm_and_cold_white",
        ),
    ],
)
async def test_white_kelvin_range_only_for_white_leds(
    hass: HomeAssistant,
    mock_wled: MagicMock,
    mock_config_entry: MockConfigEntry,
    led_config: dict[str, Any],
    kelvin_range: tuple[int, int],
) -> None:
    """Test the white range only applies to segments mixing warm and cold white LEDs."""
    hass.config_entries.async_update_entry(
        mock_config_entry, options=WHITE_KELVIN_RANGE_OPTIONS
    )
    await _async_load_segment(
        hass, mock_wled, mock_config_entry, 7, [0, 0, 0, 255], led_config
    )

    assert (state := hass.states.get("light.wled_cct_light"))
    assert (
        state.attributes[ATTR_MIN_COLOR_TEMP_KELVIN],
        state.attributes[ATTR_MAX_COLOR_TEMP_KELVIN],
    ) == kelvin_range


@pytest.mark.parametrize("device_fixture", ["rgb_single_segment"])
async def test_main_light_group_updates_when_segments_change(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_wled: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """Test that the main light group field updates when segments are dynamically added or removed."""
    single_segment_data = mock_wled.update.return_value
    two_segment_data = WLEDDevice.from_dict(
        await async_load_json_object_fixture(hass, "rgb.json", DOMAIN)
    )

    # Enable keep_main_light so the main light persists even with a single segment
    hass.config_entries.async_update_entry(
        init_integration, options={CONF_KEEP_MAIN_LIGHT: True}
    )
    await hass.config_entries.async_reload(init_integration.entry_id)
    await hass.async_block_till_done()

    # 1 segment: group should contain only segment 0
    assert (state := hass.states.get("light.wled_rgb_light_main"))
    assert state.state == STATE_ON
    assert state.attributes[EntityCapabilityAttribute.GROUP_ENTITIES] == [
        "light.wled_rgb_light"
    ]

    # Add a second segment
    mock_wled.update.return_value = two_segment_data
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # 2 segments: group should contain both
    assert (state := hass.states.get("light.wled_rgb_light_main"))
    assert state.attributes[EntityCapabilityAttribute.GROUP_ENTITIES] == [
        "light.wled_rgb_light",
        "light.wled_rgb_light_segment_1",
    ]

    # Remove the second segment
    mock_wled.update.return_value = single_segment_data
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Back to 1 segment: group should contain only segment 0 again
    assert (state := hass.states.get("light.wled_rgb_light_main"))
    assert state.attributes[EntityCapabilityAttribute.GROUP_ENTITIES] == [
        "light.wled_rgb_light"
    ]


async def _async_load_segment(
    hass: HomeAssistant,
    mock_wled: MagicMock,
    mock_config_entry: MockConfigEntry,
    light_capabilities: int,
    color: list[int],
    led_config: dict[str, Any] | None = None,
) -> None:
    """Load the CCT device with one segment of the given capabilities and color."""
    data = await async_load_json_object_fixture(hass, "cct.json", DOMAIN)
    data["info"]["leds"]["seglc"] = [light_capabilities]
    data["state"]["seg"][0]["col"] = [color, [0, 0, 0, 0], [0, 0, 0, 0]]
    data["state"]["seg"][0]["cct"] = 127
    if led_config is not None:
        data["cfg"] = {"hw": {"led": led_config}}
    mock_wled.update.return_value = WLEDDevice.from_dict(data)
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize("device_fixture", ["cct"])
@pytest.mark.parametrize(
    ("light_capabilities", "color", "supported_color_modes", "color_mode"),
    [
        # RGB + white channel + color temperature
        (
            7,
            [0, 0, 0, 255],
            [ColorMode.COLOR_TEMP, ColorMode.RGBW],
            ColorMode.COLOR_TEMP,
        ),
        (7, [255, 0, 0, 0], [ColorMode.COLOR_TEMP, ColorMode.RGBW], ColorMode.RGBW),
        (7, [255, 0, 0, 128], [ColorMode.COLOR_TEMP, ColorMode.RGBW], ColorMode.RGBW),
        # A dimmed white channel is an RGBW color, not a color temperature.
        (7, [0, 0, 0, 64], [ColorMode.COLOR_TEMP, ColorMode.RGBW], ColorMode.RGBW),
        (7, [0, 0, 0, 0], [ColorMode.COLOR_TEMP, ColorMode.RGBW], ColorMode.RGBW),
        # RGB + color temperature
        (
            5,
            [255, 255, 255],
            [ColorMode.COLOR_TEMP, ColorMode.RGB],
            ColorMode.COLOR_TEMP,
        ),
        (5, [255, 0, 0], [ColorMode.COLOR_TEMP, ColorMode.RGB], ColorMode.RGB),
        (5, [128, 128, 128], [ColorMode.COLOR_TEMP, ColorMode.RGB], ColorMode.RGB),
        # Single color modes
        (1, [255, 0, 0], [ColorMode.RGB], ColorMode.RGB),
        (3, [255, 0, 0, 128], [ColorMode.RGBW], ColorMode.RGBW),
        (6, [0, 0, 0, 255], [ColorMode.COLOR_TEMP], ColorMode.COLOR_TEMP),
        # Bits firmware doesn't set, like manual white (8), are ignored.
        (11, [0, 0, 0, 255], [ColorMode.RGBW], ColorMode.RGBW),
        (
            13,
            [255, 255, 255],
            [ColorMode.COLOR_TEMP, ColorMode.RGB],
            ColorMode.COLOR_TEMP,
        ),
        (13, [255, 0, 0], [ColorMode.COLOR_TEMP, ColorMode.RGB], ColorMode.RGB),
    ],
)
async def test_color_mode_follows_color(
    hass: HomeAssistant,
    mock_wled: MagicMock,
    mock_config_entry: MockConfigEntry,
    light_capabilities: int,
    color: list[int],
    supported_color_modes: list[ColorMode],
    color_mode: ColorMode,
) -> None:
    """Test the color mode follows the segment's capabilities and color."""
    await _async_load_segment(
        hass, mock_wled, mock_config_entry, light_capabilities, color
    )

    assert (state := hass.states.get("light.wled_cct_light"))
    assert (
        state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES]
        == supported_color_modes
    )
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == color_mode


@pytest.mark.parametrize("device_fixture", ["cct"])
async def test_color_mode_changes_with_the_device(
    hass: HomeAssistant,
    mock_wled: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the color mode follows a color change on the device."""
    await _async_load_segment(hass, mock_wled, mock_config_entry, 7, [0, 0, 0, 255])
    assert (state := hass.states.get("light.wled_cct_light"))
    assert (
        state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.COLOR_TEMP
    )

    data = await async_load_json_object_fixture(hass, "cct.json", DOMAIN)
    data["state"]["seg"][0]["col"] = [[255, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]]
    mock_wled.update.return_value = WLEDDevice.from_dict(data)
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get("light.wled_cct_light"))
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.RGBW
    assert state.attributes[LightEntityStateAttribute.RGBW_COLOR] == (255, 0, 0, 0)


@pytest.mark.parametrize("device_fixture", ["cct"])
@pytest.mark.parametrize(
    ("light_capabilities", "color", "color_primary"),
    [
        (7, [255, 0, 0, 0], (0, 0, 0, 255)),
        (6, [0, 0, 0, 255], (0, 0, 0, 255)),
        (5, [255, 0, 0], (255, 255, 255)),
    ],
)
async def test_color_temp_sets_white(
    hass: HomeAssistant,
    mock_wled: MagicMock,
    mock_config_entry: MockConfigEntry,
    light_capabilities: int,
    color: list[int],
    color_primary: tuple[int, ...],
) -> None:
    """Test a color temperature turns on the white it shows on."""
    await _async_load_segment(
        hass, mock_wled, mock_config_entry, light_capabilities, color
    )

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "light.wled_cct_light",
            LightServiceArgument.COLOR_TEMP_KELVIN: 4321,
        },
        blocking=True,
    )

    mock_wled.segment.assert_called_with(
        cct=130, color_primary=color_primary, on=True, segment_id=0
    )


@pytest.mark.parametrize("device_fixture", ["cct"])
@pytest.mark.parametrize(
    ("light_capabilities", "color", "service_data", "color_primary"),
    [
        (
            7,
            [0, 0, 0, 255],
            {LightServiceArgument.RGBW_COLOR: (255, 0, 0, 0)},
            (255, 0, 0, 0),
        ),
        (
            5,
            [255, 255, 255],
            {LightServiceArgument.RGB_COLOR: (255, 0, 0)},
            (255, 0, 0),
        ),
    ],
)
async def test_color_leaves_color_temp_alone(
    hass: HomeAssistant,
    mock_wled: MagicMock,
    mock_config_entry: MockConfigEntry,
    light_capabilities: int,
    color: list[int],
    service_data: dict[str, Any],
    color_primary: tuple[int, ...],
) -> None:
    """Test setting a color doesn't change the color temperature."""
    await _async_load_segment(
        hass, mock_wled, mock_config_entry, light_capabilities, color
    )

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: "light.wled_cct_light", **service_data},
        blocking=True,
    )

    mock_wled.segment.assert_called_with(
        color_primary=color_primary, on=True, segment_id=0
    )


# A WS2805 strip (RGB plus warm and cold white), blending the whites by 30%.
WS2805 = {"cb": 30, "ins": [{"start": 0, "len": 178, "type": 32}]}


@pytest.mark.parametrize("device_fixture", ["cct"])
async def test_rgbww_light(
    hass: HomeAssistant,
    mock_wled: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test LEDs with warm and cold white show the white split over both."""
    await _async_load_segment(
        hass, mock_wled, mock_config_entry, 7, [255, 0, 0, 255], WS2805
    )

    assert (state := hass.states.get("light.wled_cct_light"))
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.COLOR_TEMP,
        ColorMode.RGBWW,
    ]
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.RGBWW
    # WLED splits full white at the middle color temperature into 150 warm
    # and 149 cold with a 30% blend.
    assert state.attributes[LightEntityStateAttribute.RGBWW_COLOR] == (
        255,
        0,
        0,
        149,
        150,
    )


@pytest.mark.parametrize("device_fixture", ["cct"])
async def test_rgbww_light_color_temp(
    hass: HomeAssistant,
    mock_wled: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test LEDs with warm and cold white still show a color temperature."""
    await _async_load_segment(
        hass, mock_wled, mock_config_entry, 7, [0, 0, 0, 255], WS2805
    )

    assert (state := hass.states.get("light.wled_cct_light"))
    assert (
        state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.COLOR_TEMP
    )


@pytest.mark.parametrize("device_fixture", ["cct"])
async def test_rgbww_light_turn_on(
    hass: HomeAssistant,
    mock_wled: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting warm and cold white sends the white and color temperature."""
    await _async_load_segment(
        hass, mock_wled, mock_config_entry, 7, [255, 0, 0, 255], WS2805
    )

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "light.wled_cct_light",
            LightServiceArgument.RGBWW_COLOR: (0, 0, 255, 149, 150),
        },
        blocking=True,
    )

    mock_wled.segment.assert_called_with(
        cct=127, color_primary=(0, 0, 255, 255), on=True, segment_id=0
    )


@pytest.mark.parametrize("device_fixture", ["cct"])
@pytest.mark.parametrize(
    "led_config",
    [
        # Not known
        None,
        # RGBW LEDs (SK6812), which also report color temperature when WLED
        # corrects their white balance.
        {"cct": True, "ins": [{"start": 0, "len": 178, "type": 30}]},
        # WLED calculates the color temperature from the RGB color.
        {"cr": True, "ins": [{"start": 0, "len": 178, "type": 32}]},
        # Only part of the segment is on LEDs with warm and cold white.
        {
            "ins": [
                {"start": 0, "len": 100, "type": 32},
                {"start": 100, "len": 78, "type": 30},
            ]
        },
    ],
)
async def test_no_rgbww_light(
    hass: HomeAssistant,
    mock_wled: MagicMock,
    mock_config_entry: MockConfigEntry,
    led_config: dict[str, Any] | None,
) -> None:
    """Test LEDs without (only) warm and cold white stay RGBW."""
    await _async_load_segment(
        hass, mock_wled, mock_config_entry, 7, [255, 0, 0, 255], led_config
    )

    assert (state := hass.states.get("light.wled_cct_light"))
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.COLOR_TEMP,
        ColorMode.RGBW,
    ]
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.RGBW


async def _async_refresh_with(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_wled: MagicMock,
    mock_config_entry: MockConfigEntry,
    light_capabilities: int,
    led_config: dict[str, Any] | None,
) -> None:
    """Let the device answer with another LED setup on the next update."""
    data = await async_load_json_object_fixture(hass, "cct.json", DOMAIN)
    data["info"]["leds"]["seglc"] = [light_capabilities]
    data["state"]["seg"][0]["col"] = [[255, 0, 0, 255], [0, 0, 0, 0], [0, 0, 0, 0]]
    # The library has no LED setup when fetching it failed.
    data["cfg"] = {"hw": {"led": led_config}} if led_config is not None else None

    # The library updates the device object in place, like the real one does.
    mock_wled.update.return_value.update_from_dict(data)
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize("device_fixture", ["cct"])
async def test_color_modes_follow_led_type_change(
    hass: HomeAssistant,
    mock_wled: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the color modes follow a change of the LED type."""
    sk6812 = {"cct": True, "ins": [{"start": 0, "len": 178, "type": 30}]}
    await _async_load_segment(
        hass, mock_wled, mock_config_entry, 7, [255, 0, 0, 255], sk6812
    )
    assert (state := hass.states.get("light.wled_cct_light"))
    assert (
        ColorMode.RGBW
        in state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES]
    )

    await _async_refresh_with(hass, freezer, mock_wled, mock_config_entry, 7, WS2805)

    assert (state := hass.states.get("light.wled_cct_light"))
    assert (
        ColorMode.RGBWW
        in state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES]
    )


@pytest.mark.parametrize("device_fixture", ["cct"])
async def test_color_modes_follow_light_capabilities_change(
    hass: HomeAssistant,
    mock_wled: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the color modes follow a change of a segment's capabilities."""
    await _async_load_segment(hass, mock_wled, mock_config_entry, 1, [255, 0, 0])
    assert (state := hass.states.get("light.wled_cct_light"))
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.RGB
    ]

    await _async_refresh_with(hass, freezer, mock_wled, mock_config_entry, 7, None)

    assert (state := hass.states.get("light.wled_cct_light"))
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.COLOR_TEMP,
        ColorMode.RGBW,
    ]


@pytest.mark.parametrize("device_fixture", ["cct"])
async def test_color_modes_kept_when_led_setup_not_known(
    hass: HomeAssistant,
    mock_wled: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an LED setup that can't be fetched for a moment changes nothing."""
    await _async_load_segment(
        hass, mock_wled, mock_config_entry, 7, [255, 0, 0, 255], WS2805
    )

    updates = mock_wled.update.call_count
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await _async_refresh_with(hass, freezer, mock_wled, mock_config_entry, 7, None)

    assert mock_wled.update.call_count > updates
    reload.assert_not_called()
    assert (state := hass.states.get("light.wled_cct_light"))
    assert (
        ColorMode.RGBWW
        in state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES]
    )


@pytest.mark.parametrize("device_fixture", ["cct"])
async def test_color_modes_once_led_setup_is_known(
    hass: HomeAssistant,
    mock_wled: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an LED setup not known at setup is picked up once it is."""
    await _async_load_segment(hass, mock_wled, mock_config_entry, 7, [255, 0, 0, 255])
    assert (state := hass.states.get("light.wled_cct_light"))
    assert (
        ColorMode.RGBW
        in state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES]
    )

    await _async_refresh_with(hass, freezer, mock_wled, mock_config_entry, 7, WS2805)

    assert (state := hass.states.get("light.wled_cct_light"))
    assert (
        ColorMode.RGBWW
        in state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES]
    )


async def test_color_modes_follow_segment_coming_back(
    hass: HomeAssistant,
    mock_wled: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a segment that comes back with other capabilities sets up again."""
    data = await async_load_json_object_fixture(hass, "rgb.json", DOMAIN)
    device = mock_wled.update.return_value

    # The second segment is removed, its entity stays.
    removed = deepcopy(data)
    removed["state"]["seg"] = removed["state"]["seg"][:1]
    removed["info"]["leds"]["seglc"] = [1]
    device.update_from_dict(removed)
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # It comes back on an RGBW output.
    data["info"]["leds"]["seglc"] = [1, 3]
    device.update_from_dict(data)
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    reload.assert_called_once_with(mock_config_entry.entry_id)


@pytest.mark.parametrize("device_fixture", ["cct"])
async def test_color_modes_follow_segment_moving_to_other_leds(
    hass: HomeAssistant,
    mock_wled: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a segment growing onto other kinds of LEDs sets up again."""
    led_config = {
        "cb": 30,
        "ins": [
            {"start": 0, "len": 89, "type": 32},
            {"start": 89, "len": 89, "type": 30},
        ],
    }
    await _async_load_segment(
        hass, mock_wled, mock_config_entry, 7, [255, 0, 0, 255], led_config
    )
    device = mock_wled.update.return_value
    device.state.segments[0].stop = 89
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get("light.wled_cct_light"))
    assert (
        ColorMode.RGBWW
        in state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES]
    )

    # The segment now covers the RGBW output too, same capabilities.
    data = await async_load_json_object_fixture(hass, "cct.json", DOMAIN)
    data["info"]["leds"]["seglc"] = [7]
    data["state"]["seg"][0]["stop"] = 178
    device.update_from_dict(data)
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    reload.assert_called_once_with(mock_config_entry.entry_id)
