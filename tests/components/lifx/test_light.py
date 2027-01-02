"""Tests for the LIFX light platform."""

from collections.abc import Callable
from datetime import timedelta
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call, patch

from lifx import (
    HSBK,
    Direction,
    EffectColorloop,
    EffectPulse,
    FirmwareEffect,
    LifxError,
    Light,
    MultiZoneEffect,
    Theme,
    ThemeLibrary,
    TileEffectSkyType,
)
import probatio
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from homeassistant.components import lifx
from homeassistant.components.lifx import DOMAIN
from homeassistant.components.lifx.const import (
    DATA_LIFX_MANAGER,
    LIFXService,
    LIFXServiceArgument,
)
from homeassistant.components.lifx.light import LIFX_MIN_COLOR_RAMP
from homeassistant.components.lifx.util import THEME_OPTIONS
from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntityCapabilityAttribute,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.yaml import load_yaml_dict

from . import (
    SERIAL,
    async_setup_lifx_entries,
    async_setup_lifx_entry,
    async_trigger_update,
)
from .helpers import (
    LABEL,
    MockDevice,
    assert_color_written,
    create_mock_brightness_light,
    create_mock_ceiling_light,
    create_mock_color_temperature_light,
    create_mock_hev_light,
    create_mock_infrared_light,
    create_mock_light,
    create_mock_luna_light,
    create_mock_matrix_light,
    create_mock_mirror_light,
    create_mock_multizone_light,
    record_paint,
    run_sky_effect,
    written_brightness,
)

ENTITY_ID = "light.my_group_my_bulb"
OTHER_IP_ADDRESS = "127.0.0.2"
OTHER_SERIAL = "d073d5aabbcc"
OTHER_MAC_ADDRESS = "d0:73:d5:aa:bb:cc"
OTHER_LABEL = "Other Bulb"
OTHER_ENTITY_ID = "light.my_group_other_bulb"
RENAMED_ENTITY_ID = "light.renamed_bulb"

pytestmark = pytest.mark.usefixtures("mock_effect_conductor")


@pytest.fixture(autouse=True)
def patch_lifx_state_settle_delay() -> Any:
    """Set the state settle delay to zero."""
    with (
        patch("homeassistant.components.lifx.light.LIFX_STATE_SETTLE_DELAY", 0),
        patch(
            "homeassistant.components.lifx.discovery.async_discover_devices",
            AsyncMock(return_value={}),
        ),
    ):
        yield


async def test_light_identity_is_unchanged(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entity and device identity from public device state."""
    device = create_mock_light()
    entry = await async_setup_lifx_entry(hass, device)

    assert entity_registry.async_get(ENTITY_ID).unique_id == SERIAL
    registry_device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, SERIAL), entry.entry_id
    )
    assert registry_device.identifiers == {(DOMAIN, SERIAL)}


async def test_color_light_state_and_modes(hass: HomeAssistant) -> None:
    """Test public color state renders with unchanged Home Assistant modes."""
    device = create_mock_light()
    device.state.color = HSBK(20.0, 0.25, 0.75, 4000)
    await async_setup_lifx_entry(hass, device)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 191
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.HS
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.COLOR_TEMP,
        ColorMode.HS,
    ]
    assert state.attributes[LightEntityStateAttribute.HS_COLOR] == (20.0, 25.0)
    assert state.attributes[LightEntityStateAttribute.EFFECT] is None


@pytest.mark.parametrize(
    ("factory", "expected_mode"),
    [
        pytest.param(
            create_mock_color_temperature_light, ColorMode.COLOR_TEMP, id="color_temp"
        ),
        pytest.param(
            create_mock_brightness_light, ColorMode.BRIGHTNESS, id="brightness"
        ),
    ],
)
async def test_white_light_modes(
    hass: HomeAssistant,
    factory: Callable[[], Light],
    expected_mode: ColorMode,
) -> None:
    """Test white and brightness-only capability presentation."""
    await async_setup_lifx_entry(hass, factory())

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == expected_mode
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        expected_mode
    ]
    assert state.attributes[LightEntityCapabilityAttribute.EFFECT_LIST] == [
        LIFXService.EFFECT_PULSE,
        LIFXService.EFFECT_STOP,
    ]


@pytest.mark.parametrize(
    ("factory", "effect_list", "component_keys"),
    [
        (
            create_mock_multizone_light,
            [
                LIFXService.EFFECT_COLORLOOP,
                LIFXService.EFFECT_PULSE,
                LIFXService.EFFECT_MOVE,
                LIFXService.EFFECT_STOP,
            ],
            (),
        ),
        (
            create_mock_luna_light,
            [
                LIFXService.EFFECT_COLORLOOP,
                LIFXService.EFFECT_FLAME,
                LIFXService.EFFECT_PULSE,
                LIFXService.EFFECT_MORPH,
                LIFXService.EFFECT_CLOUDS,
                LIFXService.EFFECT_SUNRISE,
                LIFXService.EFFECT_SUNSET,
                LIFXService.EFFECT_STOP,
            ],
            (),
        ),
        (
            create_mock_matrix_light,
            [
                LIFXService.EFFECT_COLORLOOP,
                LIFXService.EFFECT_FLAME,
                LIFXService.EFFECT_PULSE,
                LIFXService.EFFECT_MORPH,
                LIFXService.EFFECT_STOP,
            ],
            (),
        ),
        (
            create_mock_ceiling_light,
            [
                LIFXService.EFFECT_COLORLOOP,
                LIFXService.EFFECT_FLAME,
                LIFXService.EFFECT_PULSE,
                LIFXService.EFFECT_MORPH,
                LIFXService.EFFECT_CLOUDS,
                LIFXService.EFFECT_SUNRISE,
                LIFXService.EFFECT_SUNSET,
                LIFXService.EFFECT_STOP,
            ],
            ("uplight", "downlight"),
        ),
        (
            create_mock_mirror_light,
            [
                LIFXService.EFFECT_COLORLOOP,
                LIFXService.EFFECT_FLAME,
                LIFXService.EFFECT_PULSE,
                LIFXService.EFFECT_MORPH,
                LIFXService.EFFECT_CLOUDS,
                LIFXService.EFFECT_SUNRISE,
                LIFXService.EFFECT_SUNSET,
                LIFXService.EFFECT_COLORSWEEP,
                LIFXService.EFFECT_STOP,
            ],
            ("front", "back"),
        ),
    ],
)
async def test_zoned_effect_names_and_firmware_state(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    factory: Callable[[], MockDevice],
    effect_list: list[str],
    component_keys: tuple[str, ...],
) -> None:
    """Test existing zoned effect names, alongside any component entities."""
    device = factory()
    device.state.effect = FirmwareEffect.MOVE
    await async_setup_lifx_entry(hass, device)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[LightEntityCapabilityAttribute.EFFECT_LIST] == effect_list
    assert state.attributes[LightEntityStateAttribute.EFFECT] == "effect_move"
    expected_entries = [entity_registry.async_get(ENTITY_ID)] + [
        entity_registry.async_get(f"{ENTITY_ID}_{key}") for key in component_keys
    ]
    assert [
        entry
        for entry in entity_registry.entities.values()
        if entry.platform == DOMAIN and entry.domain == LIGHT_DOMAIN
    ] == expected_entries


@pytest.mark.parametrize(
    ("running_effect", "expected_effect"),
    [
        pytest.param(EffectPulse(), "effect_pulse", id="pulse"),
        pytest.param(EffectColorloop(), "effect_colorloop", id="colorloop"),
        pytest.param(None, None, id="idle"),
    ],
)
async def test_running_software_effect_is_reported(
    hass: HomeAssistant,
    mock_effect_conductor: MagicMock,
    running_effect: EffectPulse | EffectColorloop | None,
    expected_effect: str | None,
) -> None:
    """Test a running software effect is reported by the light entity."""
    device = create_mock_light()
    await async_setup_lifx_entry(hass, device)
    mock_effect_conductor.effect.return_value = running_effect

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID, LightServiceArgument.BRIGHTNESS: 128},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[LightEntityStateAttribute.EFFECT] == expected_effect


async def test_effect_pulse_uses_public_effect(
    hass: HomeAssistant, mock_effect_conductor: MagicMock
) -> None:
    """Test pulse service constructs a public-unit effect."""
    device = create_mock_light()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.EFFECT_PULSE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LIFXServiceArgument.POWER_ON: False,
            LIFXServiceArgument.MODE: "breathe",
            LIFXServiceArgument.PERIOD: 2.5,
            LIFXServiceArgument.CYCLES: 4,
            LIFXServiceArgument.HS_COLOR: (120.0, 50.0),
            LIFXServiceArgument.BRIGHTNESS: 128,
        },
        blocking=True,
    )

    effect, participants = mock_effect_conductor.start.await_args.args
    assert isinstance(effect, EffectPulse)
    assert effect.power_on is False
    assert effect.mode == "breathe"
    assert effect.period == 2.5
    assert effect.cycles == 4
    assert effect.color == HSBK(120.0, 0.5, 128 / 255, 3500)
    assert participants == [device]


async def test_effect_service_follows_renamed_entity_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_effect_conductor: MagicMock,
) -> None:
    """Test effect services target a light by its new entity_id after a rename."""
    device = create_mock_light()
    entry = await async_setup_lifx_entry(hass, device)
    manager = hass.data[DATA_LIFX_MANAGER]

    entity_registry.async_update_entity(ENTITY_ID, new_entity_id=RENAMED_ENTITY_ID)
    await hass.async_block_till_done()

    assert set(manager.entity_id_to_coordinator) == {RENAMED_ENTITY_ID}
    await hass.services.async_call(
        DOMAIN,
        LIFXService.EFFECT_PULSE,
        {TargetKey.ENTITY_ID: RENAMED_ENTITY_ID},
        blocking=True,
    )
    _, participants = mock_effect_conductor.start.await_args.args
    assert participants == [device]

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            LIFXService.EFFECT_PULSE,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )

    # Unloading must unregister the new entity_id, not the old one
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert manager.entity_id_to_coordinator == {}


async def test_effect_pulse_reads_color_before_merging(
    hass: HomeAssistant, mock_effect_conductor: MagicMock
) -> None:
    """Test pulse merges a partial color over what the device reports now."""
    device = create_mock_light()
    await async_setup_lifx_entry(hass, device)
    device.get_color.return_value = (HSBK(120.0, 1.0, 1.0, 3500), 65535, LABEL)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.EFFECT_PULSE,
        {TargetKey.ENTITY_ID: ENTITY_ID, LIFXServiceArgument.BRIGHTNESS: 128},
        blocking=True,
    )

    device.get_color.assert_awaited_once()
    effect, _ = mock_effect_conductor.start.await_args.args
    assert effect.color == HSBK(120.0, 1.0, 128 / 255, 3500)


@pytest.mark.parametrize(
    ("brightness", "expected"),
    [
        pytest.param({LIFXServiceArgument.BRIGHTNESS: 0}, 1 / 255, id="brightness"),
        pytest.param(
            {LIFXServiceArgument.BRIGHTNESS_PCT: 0}, 0.01, id="brightness_pct"
        ),
    ],
)
async def test_effect_pulse_clamps_brightness_above_zero(
    hass: HomeAssistant,
    mock_effect_conductor: MagicMock,
    brightness: dict[str, int],
    expected: float,
) -> None:
    """Test a zero brightness is raised, as it would pulse to black."""
    await async_setup_lifx_entry(hass, create_mock_light())

    await hass.services.async_call(
        DOMAIN,
        LIFXService.EFFECT_PULSE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LIFXServiceArgument.HS_COLOR: (120.0, 50.0),
            **brightness,
        },
        blocking=True,
    )

    effect, _ = mock_effect_conductor.start.await_args.args
    assert effect.color == HSBK(120.0, 0.5, expected, 3500)


async def test_effect_colorloop_uses_public_effect_defaults(
    hass: HomeAssistant, mock_effect_conductor: MagicMock
) -> None:
    """Test colorloop service constructs a normalized public effect."""
    device = create_mock_light()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.EFFECT_COLORLOOP,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LIFXServiceArgument.BRIGHTNESS_PCT: 50,
            LIFXServiceArgument.SATURATION_MIN: 90,
        },
        blocking=True,
    )

    effect, participants = mock_effect_conductor.start.await_args.args
    assert isinstance(effect, EffectColorloop)
    assert effect.power_on is True
    assert effect.period == 60.0
    assert effect.change == 20.0
    assert effect.spread == 30.0
    assert effect.brightness == 0.5
    assert effect.saturation_min == 0.9
    assert effect.saturation_max == 1.0
    assert effect.transition is None
    assert participants == [device]


async def test_effect_colorloop_orders_saturation_bounds(
    hass: HomeAssistant, mock_effect_conductor: MagicMock
) -> None:
    """Test a saturation_max below the default minimum is still accepted."""
    await async_setup_lifx_entry(hass, create_mock_light())

    await hass.services.async_call(
        DOMAIN,
        LIFXService.EFFECT_COLORLOOP,
        {TargetKey.ENTITY_ID: ENTITY_ID, LIFXServiceArgument.SATURATION_MAX: 50},
        blocking=True,
    )

    effect = mock_effect_conductor.start.await_args.args[0]
    assert effect.saturation_min == 0.5
    assert effect.saturation_max == 0.8


async def test_effect_colorloop_clamps_saturation_above_zero(
    hass: HomeAssistant, mock_effect_conductor: MagicMock
) -> None:
    """Test a zero saturation is raised, as it switches the bulb to white."""
    await async_setup_lifx_entry(hass, create_mock_light())

    await hass.services.async_call(
        DOMAIN,
        LIFXService.EFFECT_COLORLOOP,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LIFXServiceArgument.SATURATION_MIN: 0,
            LIFXServiceArgument.SATURATION_MAX: 0,
        },
        blocking=True,
    )

    effect = mock_effect_conductor.start.await_args.args[0]
    assert effect.saturation_min == 0.01
    assert effect.saturation_max == 0.01


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        pytest.param(0, 1.0, id="zero"),
        pytest.param(180, 179.0, id="half-circle"),
        pytest.param(360, 179.0, id="full-circle"),
    ],
)
async def test_effect_colorloop_change_is_clamped_to_what_the_library_accepts(
    hass: HomeAssistant,
    mock_effect_conductor: MagicMock,
    change: int,
    expected: float,
) -> None:
    """Test a change of 0 or of 180 degrees and more is clamped, not refused."""
    await async_setup_lifx_entry(hass, create_mock_light())

    await hass.services.async_call(
        DOMAIN,
        LIFXService.EFFECT_COLORLOOP,
        {TargetKey.ENTITY_ID: ENTITY_ID, LIFXServiceArgument.CHANGE: change},
        blocking=True,
    )

    effect = mock_effect_conductor.start.await_args.args[0]
    assert effect.change == expected


async def test_effect_colorloop_accepts_absolute_brightness(
    hass: HomeAssistant, mock_effect_conductor: MagicMock
) -> None:
    """Test colorloop normalises the 0-255 brightness attribute."""
    await async_setup_lifx_entry(hass, create_mock_light())

    await hass.services.async_call(
        DOMAIN,
        LIFXService.EFFECT_COLORLOOP,
        {TargetKey.ENTITY_ID: ENTITY_ID, LIFXServiceArgument.BRIGHTNESS: 128},
        blocking=True,
    )

    effect = mock_effect_conductor.start.await_args.args[0]
    assert effect.brightness == 128 / 255


async def test_software_effect_errors_become_home_assistant_errors(
    hass: HomeAssistant, mock_effect_conductor: MagicMock
) -> None:
    """Test conductor failures surface as Home Assistant errors."""
    await async_setup_lifx_entry(hass, create_mock_light())
    mock_effect_conductor.start.side_effect = LifxError("software boom")

    with pytest.raises(HomeAssistantError, match="software boom"):
        await hass.services.async_call(
            DOMAIN,
            LIFXService.EFFECT_PULSE,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )


async def test_stopping_an_effect_to_set_state_can_fail(
    hass: HomeAssistant, mock_effect_conductor: MagicMock
) -> None:
    """Test the pre-effect state restore that precedes every command is reported."""
    await async_setup_lifx_entry(hass, create_mock_light())
    mock_effect_conductor.stop.side_effect = LifxError("restore boom")

    with pytest.raises(HomeAssistantError, match="restore boom"):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )


async def test_running_color_sweep_is_reported_by_its_action_name(
    hass: HomeAssistant,
) -> None:
    """Test a running Color Sweep shows the effect name the Mirror offers."""
    device = create_mock_mirror_light()
    device.state.effect = FirmwareEffect.COLOR_SWEEP
    await async_setup_lifx_entry(hass, device)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[LightEntityStateAttribute.EFFECT] == "effect_colorsweep"
    assert (
        "effect_colorsweep"
        in state.attributes[LightEntityCapabilityAttribute.EFFECT_LIST]
    )


async def test_undocumented_firmware_effect_is_not_reported(
    hass: HomeAssistant,
) -> None:
    """Test an effect type the protocol does not document shows no effect."""
    device = create_mock_mirror_light()
    device.state.effect = FirmwareEffect(99)
    await async_setup_lifx_entry(hass, device)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[LightEntityStateAttribute.EFFECT] is None


@pytest.mark.parametrize(
    ("service", "service_data", "effect_type", "expected_kwargs"),
    [
        pytest.param(
            LIFXService.EFFECT_FLAME,
            {LIFXServiceArgument.SPEED: 4},
            FirmwareEffect.FLAME,
            {"speed": 4},
            id="flame",
        ),
    ],
)
async def test_matrix_effects_use_public_firmware_api(
    hass: HomeAssistant,
    service: str,
    service_data: dict[str, Any],
    effect_type: FirmwareEffect,
    expected_kwargs: dict[str, Any],
) -> None:
    """Test matrix effects delegate public firmware operations."""
    device = create_mock_matrix_light()
    device.state.power = 0
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
        blocking=True,
    )

    device.set_power.assert_awaited_once_with(True, duration=0.0)
    device.set_effect.assert_awaited_once_with(effect_type, **expected_kwargs)


async def test_firmware_effect_errors_become_home_assistant_errors(
    hass: HomeAssistant,
) -> None:
    """Test firmware effect failures surface as Home Assistant errors."""
    device = create_mock_matrix_light()
    device.set_effect.side_effect = LifxError("firmware boom")
    await async_setup_lifx_entry(hass, device)

    with pytest.raises(HomeAssistantError, match="firmware boom"):
        await hass.services.async_call(
            DOMAIN,
            LIFXService.EFFECT_FLAME,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("service_data", "slug"),
    [
        pytest.param({}, "exciting", id="default"),
        pytest.param({LIFXServiceArgument.THEME: "arctic"}, "arctic", id="library"),
        pytest.param(
            {LIFXServiceArgument.THEME: "aurora_borealis"}, "aurora", id="renamed"
        ),
    ],
)
async def test_morph_theme_is_sent_by_slug(
    hass: HomeAssistant, service_data: dict[str, Any], slug: str
) -> None:
    """Test a theme Morph starts from a library theme, so the library can report it."""
    device = create_mock_matrix_light()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.EFFECT_MORPH,
        {TargetKey.ENTITY_ID: ENTITY_ID, LIFXServiceArgument.SPEED: 6, **service_data},
        blocking=True,
    )

    device.set_morph_effect.assert_awaited_once()
    assert device.set_morph_effect.await_args.args[0].slug == slug
    assert device.set_morph_effect.await_args.kwargs == {"speed": 6}
    device.set_effect.assert_not_awaited()


async def test_morph_palette_keeps_the_firmware_path(hass: HomeAssistant) -> None:
    """Test a custom palette Morph is sent as a palette, with nothing to record."""
    device = create_mock_matrix_light()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.EFFECT_MORPH,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LIFXServiceArgument.SPEED: 6,
            LIFXServiceArgument.PALETTE: [(0, 100, 100, 3500), (240, 50, 25, 6500)],
        },
        blocking=True,
    )

    device.set_effect.assert_awaited_once_with(
        FirmwareEffect.MORPH,
        speed=6,
        palette=[HSBK(0, 1.0, 1.0, 3500), HSBK(240, 0.5, 0.25, 6500)],
    )
    device.set_morph_effect.assert_not_awaited()


async def test_morph_theme_powers_on_an_off_light(hass: HomeAssistant) -> None:
    """Test a theme Morph turns an off light on first, as before."""
    device = create_mock_matrix_light()
    device.state.power = 0
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.EFFECT_MORPH,
        {TargetKey.ENTITY_ID: ENTITY_ID, LIFXServiceArgument.THEME: "arctic"},
        blocking=True,
    )

    device.set_power.assert_awaited_once_with(True, duration=0.0)


SKY_SERVICES = (
    LIFXService.EFFECT_CLOUDS,
    LIFXService.EFFECT_SKY,
    LIFXService.EFFECT_SUNRISE,
    LIFXService.EFFECT_SUNSET,
)


@pytest.mark.parametrize(
    ("service", "service_data", "expected_kwargs"),
    [
        pytest.param(
            LIFXService.EFFECT_CLOUDS,
            {},
            {
                "speed": 50,
                "duration": 0,
                "palette": None,
                "sky_type": TileEffectSkyType.CLOUDS,
                "cloud_saturation_min": 50,
                "cloud_saturation_max": 180,
            },
            id="clouds-defaults",
        ),
        pytest.param(
            LIFXService.EFFECT_CLOUDS,
            {
                LIFXServiceArgument.SPEED: 20,
                LIFXServiceArgument.DURATION: 600,
                LIFXServiceArgument.CLOUD_SATURATION_MIN: 10,
                LIFXServiceArgument.CLOUD_SATURATION_MAX: 200,
                LIFXServiceArgument.PALETTE: [
                    (200, 1, 0.01, 3500),
                    (40, 50, 100, 3500),
                ],
            },
            {
                "speed": 20,
                "duration": 600_000_000_000,
                "palette": [HSBK(200, 1.0, 0.01, 3500), HSBK(40, 0.5, 1.0, 3500)],
                "sky_type": TileEffectSkyType.CLOUDS,
                "cloud_saturation_min": 10,
                "cloud_saturation_max": 200,
            },
            id="clouds",
        ),
        # A sunrise or sunset plays once across half an hour, as in the LIFX app
        pytest.param(
            LIFXService.EFFECT_SUNRISE,
            {},
            {
                "speed": 0,
                "duration": 1_800_000_000_000,
                "palette": None,
                "sky_type": TileEffectSkyType.SUNRISE,
            },
            id="sunrise-defaults",
        ),
        pytest.param(
            LIFXService.EFFECT_SUNRISE,
            {LIFXServiceArgument.DURATION: 600},
            {
                "speed": 0,
                "duration": 600_000_000_000,
                "palette": None,
                "sky_type": TileEffectSkyType.SUNRISE,
            },
            id="sunrise",
        ),
        pytest.param(
            LIFXService.EFFECT_SUNSET,
            {},
            {
                "speed": 0,
                "duration": 1_800_000_000_000,
                "palette": None,
                "sky_type": TileEffectSkyType.SUNSET,
                "soft_off": True,
            },
            id="sunset-defaults",
        ),
        pytest.param(
            LIFXService.EFFECT_SUNSET,
            {
                LIFXServiceArgument.DURATION: 600,
                LIFXServiceArgument.POWER_OFF: False,
            },
            {
                "speed": 0,
                "duration": 600_000_000_000,
                "palette": None,
                "sky_type": TileEffectSkyType.SUNSET,
                "soft_off": False,
            },
            id="sunset-stays-on",
        ),
    ],
)
async def test_sky_type_effects_use_public_firmware_api(
    hass: HomeAssistant,
    service: str,
    service_data: dict[str, Any],
    expected_kwargs: dict[str, Any],
) -> None:
    """Test each sky type action starts the Sky effect with its own defaults."""
    device = create_mock_ceiling_light()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
        blocking=True,
    )

    device.set_effect.assert_awaited_once_with(FirmwareEffect.SKY, **expected_kwargs)


@pytest.mark.parametrize(
    "service", [LIFXService.EFFECT_SUNRISE, LIFXService.EFFECT_SUNSET]
)
async def test_sun_effect_needs_a_duration(hass: HomeAssistant, service: str) -> None:
    """Test a sunrise or sunset refuses to play once across no time at all."""
    device = create_mock_ceiling_light()
    await async_setup_lifx_entry(hass, device)

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            service,
            {TargetKey.ENTITY_ID: ENTITY_ID, LIFXServiceArgument.DURATION: 0},
            blocking=True,
        )

    device.set_effect.assert_not_awaited()


@pytest.mark.parametrize(
    ("sky_type", "replacement", "expected_kwargs"),
    [
        pytest.param(
            "Clouds",
            "lifx.effect_clouds",
            {
                "speed": 50,
                "duration": 0,
                "palette": [HSBK(200, 1.0, 0.01, 3500), HSBK(40, 0.5, 1.0, 3500)],
                "sky_type": TileEffectSkyType.CLOUDS,
                "cloud_saturation_min": 50,
                "cloud_saturation_max": 180,
            },
            id="clouds",
        ),
        pytest.param(
            "Sunrise",
            "lifx.effect_sunrise",
            {
                "speed": 50,
                "duration": 0,
                "palette": [HSBK(200, 1.0, 0.01, 3500), HSBK(40, 0.5, 1.0, 3500)],
                "sky_type": TileEffectSkyType.SUNRISE,
                "cloud_saturation_min": 50,
                "cloud_saturation_max": 180,
            },
            id="sunrise",
        ),
        pytest.param(
            "Sunset",
            "lifx.effect_sunset",
            {
                "speed": 50,
                "duration": 0,
                "palette": [HSBK(200, 1.0, 0.01, 3500), HSBK(40, 0.5, 1.0, 3500)],
                "sky_type": TileEffectSkyType.SUNSET,
                "cloud_saturation_min": 50,
                "cloud_saturation_max": 180,
            },
            id="sunset",
        ),
    ],
)
async def test_deprecated_sky_effect_still_runs_and_raises_an_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    sky_type: str,
    replacement: str,
    expected_kwargs: dict[str, Any],
) -> None:
    """Test the Sky action keeps its old defaults and names its replacement."""
    device = create_mock_ceiling_light()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.EFFECT_SKY,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LIFXServiceArgument.SKY_TYPE: sky_type,
            LIFXServiceArgument.PALETTE: [(200, 1, 0.01, 3500), (40, 50, 100, 3500)],
        },
        blocking=True,
    )

    device.set_effect.assert_awaited_once_with(FirmwareEffect.SKY, **expected_kwargs)
    issue = issue_registry.async_get_issue(DOMAIN, "deprecated_effect_sky")
    assert issue is not None
    assert issue.breaks_in_ha_version == "2027.7.0"
    assert not issue.is_fixable
    assert (
        issue.learn_more_url == f"https://www.home-assistant.io/actions/{replacement}/"
    )
    assert issue.translation_placeholders == {
        "sky_type": sky_type,
        "replacement": replacement,
    }


async def test_sky_effect_from_turn_on_raises_the_deprecation_issue(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test light.turn_on still starts the Sky effect, which is deprecated."""
    device = create_mock_ceiling_light()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LightServiceArgument.EFFECT: LIFXService.EFFECT_SKY,
        },
        blocking=True,
    )

    assert device.set_effect.await_args.kwargs["sky_type"] is TileEffectSkyType.CLOUDS
    issue = issue_registry.async_get_issue(DOMAIN, "deprecated_effect_sky")
    assert issue is not None
    assert issue.translation_placeholders == {
        "sky_type": "Clouds",
        "replacement": "lifx.effect_clouds",
    }


@pytest.mark.parametrize(
    "service",
    [
        LIFXService.EFFECT_CLOUDS,
        LIFXService.EFFECT_SUNRISE,
        LIFXService.EFFECT_SUNSET,
    ],
)
async def test_sky_type_effects_raise_no_deprecation_issue(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry, service: str
) -> None:
    """Test only the deprecated Sky action raises its issue."""
    await async_setup_lifx_entry(hass, create_mock_ceiling_light())

    await hass.services.async_call(
        DOMAIN, service, {TargetKey.ENTITY_ID: ENTITY_ID}, blocking=True
    )

    assert issue_registry.async_get_issue(DOMAIN, "deprecated_effect_sky") is None


async def test_sky_effect_plays_once_across_a_duration(
    hass: HomeAssistant,
) -> None:
    """Test speed 0 plays a sunrise once across the duration, in nanoseconds."""
    device = create_mock_ceiling_light()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.EFFECT_SKY,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LIFXServiceArgument.SKY_TYPE: "Sunrise",
            LIFXServiceArgument.SPEED: 0,
            LIFXServiceArgument.DURATION: 1800,
        },
        blocking=True,
    )

    assert device.set_effect.await_args.kwargs["speed"] == 0
    assert device.set_effect.await_args.kwargs["duration"] == 1_800_000_000_000
    assert device.set_effect.await_args.kwargs["sky_type"] is TileEffectSkyType.SUNRISE


@pytest.mark.parametrize("service", [LIFXService.EFFECT_CLOUDS, LIFXService.EFFECT_SKY])
async def test_sky_effect_speed_zero_needs_a_duration(
    hass: HomeAssistant, service: str
) -> None:
    """Test speed 0 without a duration is refused instead of quietly changed."""
    device = create_mock_ceiling_light()
    await async_setup_lifx_entry(hass, device)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            service,
            {TargetKey.ENTITY_ID: ENTITY_ID, LIFXServiceArgument.SPEED: 0},
            blocking=True,
        )

    assert exc_info.value.translation_key == "sky_speed_needs_duration"
    device.set_effect.assert_not_awaited()


@pytest.mark.parametrize("service", SKY_SERVICES)
async def test_sky_effect_named_on_firmware_3_is_rejected(
    hass: HomeAssistant, service: str
) -> None:
    """Test Sky named on a matrix light too old to run it reports that."""
    device = create_mock_matrix_light()
    await async_setup_lifx_entry(hass, device)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN, service, {TargetKey.ENTITY_ID: ENTITY_ID}, blocking=True
        )

    assert exc_info.value.translation_key == "no_sky_target"
    device.set_power.assert_not_awaited()
    device.set_effect.assert_not_awaited()


@pytest.mark.parametrize("service", SKY_SERVICES)
async def test_sky_effect_skips_matrix_lights_on_firmware_3(
    hass: HomeAssistant, service: str
) -> None:
    """Test Sky only reaches the lights that run it when an older one is named."""
    ceiling = create_mock_ceiling_light()
    matrix = create_mock_matrix_light()
    matrix.ip = OTHER_IP_ADDRESS
    matrix.serial = matrix.state.serial = OTHER_SERIAL
    matrix.state.mac_address = OTHER_MAC_ADDRESS
    matrix.state.label = OTHER_LABEL
    await async_setup_lifx_entries(hass, [ceiling, matrix])

    await hass.services.async_call(
        DOMAIN,
        service,
        {TargetKey.ENTITY_ID: [ENTITY_ID, OTHER_ENTITY_ID]},
        blocking=True,
    )

    ceiling.set_effect.assert_awaited_once()
    matrix.set_power.assert_not_awaited()
    matrix.set_effect.assert_not_awaited()


@pytest.mark.parametrize("service", SKY_SERVICES)
async def test_sky_effect_without_a_palette_omits_it(
    hass: HomeAssistant, service: str
) -> None:
    """Test omitting the palette sends no palette and skips the power on."""
    device = create_mock_ceiling_light()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ENTITY_ID, LIFXServiceArgument.POWER_ON: False},
        blocking=True,
    )

    # The library rejects an empty palette, so it is not given one at all
    assert device.set_effect.await_args.kwargs["palette"] is None
    device.set_power.assert_not_awaited()


@pytest.mark.parametrize(
    ("sky_type", "expected_effect"),
    [
        pytest.param(TileEffectSkyType.CLOUDS, "effect_clouds", id="clouds"),
        pytest.param(TileEffectSkyType.SUNRISE, "effect_sunrise", id="sunrise"),
        pytest.param(TileEffectSkyType.SUNSET, "effect_sunset", id="sunset"),
        # The Mirror's own button runs a Color Sweep the protocol reads as Sky
        pytest.param(TileEffectSkyType(13), None, id="undocumented"),
    ],
)
async def test_running_sky_effect_is_reported_by_sky_type(
    hass: HomeAssistant, sky_type: TileEffectSkyType, expected_effect: str | None
) -> None:
    """Test a running Sky effect is reported as the action for its sky type."""
    device = create_mock_mirror_light()
    run_sky_effect(device, sky_type)
    await async_setup_lifx_entry(hass, device)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[LightEntityStateAttribute.EFFECT] == expected_effect


async def test_sky_effect_not_read_back_is_not_reported(hass: HomeAssistant) -> None:
    """Test a Sky effect whose sky type has not been read reports no effect."""
    device = create_mock_ceiling_light()
    device.state.effect = FirmwareEffect.SKY
    await async_setup_lifx_entry(hass, device)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.attributes[LightEntityStateAttribute.EFFECT] is None


@pytest.mark.parametrize(
    ("service_data", "expected_kwargs"),
    [
        pytest.param(
            {
                LIFXServiceArgument.SPEED: 5,
                LIFXServiceArgument.DURATION: 0,
                LIFXServiceArgument.PALETTE: [(0, 100, 100, 3500), (240, 50, 80, 3500)],
            },
            {
                "speed": 5,
                "duration": 0,
                "palette": [HSBK(0, 1.0, 1.0, 3500), HSBK(240, 0.5, 0.8, 3500)],
            },
            id="palette",
        ),
        # By default one sweep runs across the color temperature range
        pytest.param(
            {},
            {
                "speed": 0,
                "duration": 30_000_000_000,
                "palette": [HSBK(0, 0.0, 1.0, 1500), HSBK(0, 0.0, 1.0, 6500)],
            },
            id="defaults",
        ),
    ],
)
async def test_color_sweep_effect_uses_public_firmware_api(
    hass: HomeAssistant,
    service_data: dict[str, Any],
    expected_kwargs: dict[str, Any],
) -> None:
    """Test Color Sweep delegates to the firmware effect on a Mirror."""
    device = create_mock_mirror_light()
    device.state.power = 0
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.EFFECT_COLORSWEEP,
        {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
        blocking=True,
    )

    device.set_power.assert_awaited_once_with(True, duration=0.0)
    device.set_effect.assert_awaited_once_with(
        FirmwareEffect.COLOR_SWEEP, **expected_kwargs
    )


async def test_color_sweep_speed_zero_needs_a_duration(
    hass: HomeAssistant,
) -> None:
    """Test speed 0 without a duration is refused instead of quietly changed."""
    device = create_mock_mirror_light()
    await async_setup_lifx_entry(hass, device)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            LIFXService.EFFECT_COLORSWEEP,
            {TargetKey.ENTITY_ID: ENTITY_ID, LIFXServiceArgument.DURATION: 0},
            blocking=True,
        )

    assert exc_info.value.translation_key == "colorsweep_speed_needs_duration"
    device.set_effect.assert_not_awaited()


async def test_color_sweep_effect_skips_other_matrix_lights(
    hass: HomeAssistant,
) -> None:
    """Test Color Sweep only reaches the Mirror when another matrix light is named."""
    mirror = create_mock_mirror_light()
    matrix = create_mock_matrix_light()
    matrix.ip = OTHER_IP_ADDRESS
    matrix.serial = matrix.state.serial = OTHER_SERIAL
    matrix.state.mac_address = OTHER_MAC_ADDRESS
    matrix.state.label = OTHER_LABEL
    await async_setup_lifx_entries(hass, [mirror, matrix])

    await hass.services.async_call(
        DOMAIN,
        LIFXService.EFFECT_COLORSWEEP,
        {TargetKey.ENTITY_ID: [ENTITY_ID, OTHER_ENTITY_ID]},
        blocking=True,
    )

    mirror.set_effect.assert_awaited_once()
    matrix.set_power.assert_not_awaited()
    matrix.set_effect.assert_not_awaited()


async def test_move_effect_uses_public_firmware_api(hass: HomeAssistant) -> None:
    """Test move service delegates theme and firmware operations."""
    device = create_mock_multizone_light()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.EFFECT_MOVE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LIFXServiceArgument.SPEED: 4.5,
            LIFXServiceArgument.DIRECTION: "left",
            LIFXServiceArgument.THEME: "sports",
        },
        blocking=True,
    )

    device.apply_theme.assert_awaited_once()
    theme = device.apply_theme.await_args.args[0]
    assert theme.colors == ThemeLibrary.get("sports").colors
    assert device.apply_theme.await_args.kwargs == {"power_on": False, "duration": 4}
    expected = MultiZoneEffect(
        FirmwareEffect.MOVE,
        4500,
        parameters=[0, int(Direction.FORWARD), 0, 0, 0, 0, 0, 0],
    )
    device.set_effect.assert_awaited_once_with(expected)


@pytest.mark.parametrize(
    ("factory", "method", "args"),
    [
        pytest.param(
            create_mock_matrix_light,
            "set_effect",
            (FirmwareEffect.OFF,),
            id="matrix",
        ),
        pytest.param(create_mock_multizone_light, "stop_effect", (), id="multizone"),
    ],
)
async def test_effect_stop_uses_compatible_public_firmware_api(
    hass: HomeAssistant,
    mock_effect_conductor: MagicMock,
    factory: Callable[[], MockDevice],
    method: str,
    args: tuple[object, ...],
) -> None:
    """Test stop service delegates only the compatible firmware operation."""
    device = factory()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.EFFECT_STOP,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    mock_effect_conductor.stop.assert_awaited_once_with([device])
    getattr(device, method).assert_awaited_once_with(*args)


@pytest.mark.parametrize(
    ("factory", "running_effect", "method", "args"),
    [
        pytest.param(
            create_mock_matrix_light,
            FirmwareEffect.MORPH,
            "set_effect",
            (FirmwareEffect.OFF,),
            id="matrix",
        ),
        pytest.param(
            create_mock_multizone_light,
            FirmwareEffect.MOVE,
            "stop_effect",
            (),
            id="multizone",
        ),
    ],
)
@pytest.mark.parametrize(
    ("domain", "service", "data"),
    [
        pytest.param(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                LightServiceArgument.BRIGHTNESS: 178,
                LightServiceArgument.COLOR_TEMP_KELVIN: 3500,
            },
            id="brightness_and_kelvin",
        ),
        pytest.param(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {LightServiceArgument.COLOR_TEMP_KELVIN: 3500},
            id="kelvin",
        ),
        pytest.param(
            DOMAIN,
            LIFXService.SET_STATE,
            {LightServiceArgument.HS_COLOR: (120, 100)},
            id="set_state",
        ),
    ],
)
async def test_color_change_stops_a_firmware_effect(
    hass: HomeAssistant,
    factory: Callable[[], MockDevice],
    running_effect: FirmwareEffect,
    method: str,
    args: tuple[object, ...],
    domain: str,
    service: str,
    data: dict[str, Any],
) -> None:
    """Test a color change stops the firmware effect that would draw over it."""
    device = factory()
    device.state.effect = running_effect
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        domain, service, {TargetKey.ENTITY_ID: ENTITY_ID, **data}, blocking=True
    )

    getattr(device, method).assert_awaited_once_with(*args)


@pytest.mark.parametrize(
    ("running_effect", "service", "data"),
    [
        pytest.param(FirmwareEffect.MORPH, LightService.TURN_ON, {}, id="turn_on"),
        pytest.param(FirmwareEffect.MORPH, LightService.TURN_OFF, {}, id="turn_off"),
        pytest.param(
            FirmwareEffect.MORPH,
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: LIFXService.EFFECT_PULSE},
            id="new_effect",
        ),
        pytest.param(
            FirmwareEffect.OFF,
            LightService.TURN_ON,
            {LightServiceArgument.BRIGHTNESS: 178},
            id="no_effect_running",
        ),
    ],
)
async def test_firmware_effect_not_stopped(
    hass: HomeAssistant,
    running_effect: FirmwareEffect,
    service: str,
    data: dict[str, Any],
) -> None:
    """Test the firmware effect is only stopped by a color change."""
    device = create_mock_matrix_light()
    device.state.effect = running_effect
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        LIGHT_DOMAIN, service, {TargetKey.ENTITY_ID: ENTITY_ID, **data}, blocking=True
    )

    device.set_effect.assert_not_awaited()


@pytest.mark.parametrize(
    ("factory", "running_effect", "method"),
    [
        pytest.param(
            create_mock_ceiling_light, FirmwareEffect.MORPH, "set_effect", id="morph"
        ),
        pytest.param(
            create_mock_ceiling_light, FirmwareEffect.FLAME, "set_effect", id="flame"
        ),
        pytest.param(
            create_mock_ceiling_light, FirmwareEffect.SKY, "set_effect", id="sky"
        ),
        pytest.param(
            create_mock_multizone_light, FirmwareEffect.MOVE, "stop_effect", id="move"
        ),
    ],
)
@pytest.mark.parametrize(
    ("domain", "service"),
    [
        pytest.param(LIGHT_DOMAIN, LightService.TURN_ON, id="turn_on"),
        pytest.param(DOMAIN, LIFXService.SET_STATE, id="set_state"),
    ],
)
@pytest.mark.parametrize(
    ("data", "expected_brightness"),
    [
        pytest.param(
            {LightServiceArgument.BRIGHTNESS: 178}, 178 / 255, id="brightness"
        ),
        pytest.param(
            {LightServiceArgument.BRIGHTNESS_PCT: 60}, 0.6, id="brightness_pct"
        ),
        pytest.param({LightServiceArgument.BRIGHTNESS_STEP: 25}, 153 / 255, id="step"),
        pytest.param(
            {LightServiceArgument.BRIGHTNESS_STEP_PCT: -10}, 102 / 255, id="step_pct"
        ),
    ],
)
async def test_brightness_leaves_a_firmware_effect_running(
    hass: HomeAssistant,
    factory: Callable[[], MockDevice],
    running_effect: FirmwareEffect,
    method: str,
    domain: str,
    service: str,
    data: dict[str, Any],
    expected_brightness: float,
) -> None:
    """Test changing only the brightness is written without stopping an effect."""
    device = factory()
    device.state.effect = running_effect
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        domain, service, {TargetKey.ENTITY_ID: ENTITY_ID, **data}, blocking=True
    )

    getattr(device, method).assert_not_awaited()
    assert written_brightness(device) == {expected_brightness}


async def test_stopping_a_firmware_effect_can_fail(hass: HomeAssistant) -> None:
    """Test a failure to stop a firmware effect is reported and no color is set."""
    device = create_mock_matrix_light()
    device.state.effect = FirmwareEffect.MORPH
    device.set_effect.side_effect = LifxError("stop boom")
    await async_setup_lifx_entry(hass, device)

    with pytest.raises(HomeAssistantError, match="stop boom"):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                LightServiceArgument.COLOR_TEMP_KELVIN: 3500,
            },
            blocking=True,
        )
    device.set_matrix_colors.assert_not_awaited()


@pytest.mark.parametrize(
    ("service_data", "expected_colors"),
    [
        pytest.param(
            {LIFXServiceArgument.THEME: "autumn"},
            ThemeLibrary.get("autumn").colors,
            id="library",
        ),
        pytest.param(
            {LIFXServiceArgument.PALETTE: [(0, 100, 100, 3500), (240, 50, 25, 6500)]},
            [HSBK(0, 1.0, 1.0, 3500), HSBK(240, 0.5, 0.25, 6500)],
            id="percentage_palette",
        ),
        pytest.param(
            {LIFXServiceArgument.PALETTE: [(0, 1, 1, 3500), (240, 0.5, 0.25, 6500)]},
            [HSBK(0, 1.0, 1.0, 3500), HSBK(240, 0.5, 0.25, 6500)],
            id="fraction_palette",
        ),
    ],
)
async def test_paint_theme_uses_public_device_api(
    hass: HomeAssistant,
    service_data: dict[str, Any],
    expected_colors: list[HSBK],
) -> None:
    """Test paint service applies one public theme to each target."""
    device = create_mock_light()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.PAINT_THEME,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LIFXServiceArgument.POWER_ON: False,
            LIFXServiceArgument.TRANSITION: 4,
            **service_data,
        },
        blocking=True,
    )

    device.apply_theme.assert_awaited_once()
    theme = device.apply_theme.await_args.args[0]
    assert theme.colors == expected_colors
    assert device.apply_theme.await_args.kwargs == {"power_on": False, "duration": 4}


async def test_typed_light_sets_public_hsbk(hass: HomeAssistant) -> None:
    """Test Home Assistant color values are sent in public library units."""
    device = create_mock_light()
    device.state.color = HSBK(20.0, 0.25, 0.75, 4000)
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LightServiceArgument.HS_COLOR: (120.0, 50.0),
            LightServiceArgument.BRIGHTNESS: 128,
        },
        blocking=True,
    )

    # A color request resets the light to neutral white
    assert_color_written(device, HSBK(120.0, 0.5, 128 / 255, 3500))
    device.set_color.assert_not_awaited()


@pytest.mark.parametrize(
    ("service_data", "expected", "written"),
    [
        pytest.param(
            {LightServiceArgument.COLOR_TEMP_KELVIN: 2700},
            HSBK(20.0, 0.0, 0.75, 2700),
            {"hue": False, "brightness": False},
            id="color_temp",
        ),
        pytest.param(
            {LightServiceArgument.BRIGHTNESS_PCT: 50},
            HSBK(20.0, 0.25, 0.5, 4000),
            {"hue": False, "saturation": False, "kelvin": False},
            id="brightness_pct",
        ),
        pytest.param(
            {LightServiceArgument.COLOR_NAME: "red"},
            HSBK(0.0, 1.0, 0.75, 3500),
            {"brightness": False},
            id="color_name",
        ),
        pytest.param(
            {LightServiceArgument.RGB_COLOR: (255, 0, 0)},
            HSBK(0.0, 1.0, 0.75, 3500),
            {"brightness": False},
            id="rgb_color",
        ),
        pytest.param(
            {LightServiceArgument.XY_COLOR: (0.3, 0.6)},
            HSBK(91.915, 0.73725, 0.75, 3500),
            {"brightness": False},
            id="xy_color",
        ),
    ],
)
async def test_public_color_inputs(
    hass: HomeAssistant,
    service_data: dict[str, Any],
    expected: HSBK,
    written: dict[str, bool],
) -> None:
    """Test retained color input forms use public HSBK units."""
    device = create_mock_light()
    device.state.color = HSBK(20.0, 0.25, 0.75, 4000)
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.SET_STATE,
        {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
        blocking=True,
    )

    assert_color_written(device, expected, **written)


async def test_kelvin_outside_the_protocol_range_is_rejected(
    hass: HomeAssistant,
) -> None:
    """Test a kelvin the protocol cannot carry surfaces as a Home Assistant error."""
    device = create_mock_light()
    await async_setup_lifx_entry(hass, device)

    with pytest.raises(ServiceValidationError, match="not valid"):
        await hass.services.async_call(
            DOMAIN,
            LIFXService.SET_STATE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                LightServiceArgument.COLOR_TEMP_KELVIN: 500,
            },
            blocking=True,
        )

    device.set_waveform_optional.assert_not_awaited()


async def test_unknown_color_name_falls_back_to_neutral_white(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test an unrecognised color name warns and leaves the light white."""
    device = create_mock_light()
    device.state.color = HSBK(20.0, 0.25, 0.75, 4000)
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.SET_STATE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LightServiceArgument.COLOR_NAME: "burnt sienna",
        },
        blocking=True,
    )

    assert caplog.text.count("Got unknown color burnt sienna") == 1
    assert_color_written(device, HSBK(0.0, 0.0, 0.75, 3500), brightness=False)


@pytest.mark.parametrize(
    ("step", "expected_brightness"),
    [
        ({LightServiceArgument.BRIGHTNESS_STEP: 64}, 192 / 255),
        ({LightServiceArgument.BRIGHTNESS_STEP_PCT: 25}, 191 / 255),
    ],
)
async def test_brightness_steps(
    hass: HomeAssistant,
    step: dict[str, Any],
    expected_brightness: float,
) -> None:
    """Test retained brightness-step automation behavior."""
    device = create_mock_light()
    device.state.color = HSBK(0.0, 0.0, 0.5, 4000)
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.SET_STATE,
        {TargetKey.ENTITY_ID: ENTITY_ID, **step},
        blocking=True,
    )

    assert_color_written(
        device,
        HSBK(0.0, 0.0, expected_brightness, 4000),
        hue=False,
        saturation=False,
        kelvin=False,
    )


@pytest.mark.parametrize(
    ("initial_power", "service", "data", "expected"),
    [
        (
            65535,
            LightService.TURN_OFF,
            {LightServiceArgument.TRANSITION: 5},
            (False, 5.0),
        ),
        (0, LightService.TURN_OFF, {LightServiceArgument.TRANSITION: 5}, (False, 0.0)),
        (0, LightService.TURN_ON, {LightServiceArgument.TRANSITION: 5}, (True, 5.0)),
    ],
)
async def test_power_transitions_use_seconds(
    hass: HomeAssistant,
    initial_power: int,
    service: str,
    data: dict[str, Any],
    expected: tuple[bool, float],
) -> None:
    """Test power transitions preserve existing on/off semantics in seconds."""
    device = create_mock_light()
    device.state.power = initial_power
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ENTITY_ID, **data},
        blocking=True,
    )

    device.set_power.assert_awaited_once_with(expected[0], duration=expected[1])


async def test_color_is_set_before_fading_on(hass: HomeAssistant) -> None:
    """Test an off light receives color immediately before a power fade."""
    device = create_mock_light()
    device.state.power = 0
    device.state.color = HSBK(20.0, 0.25, 0.75, 4000)
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LightServiceArgument.HS_COLOR: (120.0, 50.0),
            LightServiceArgument.TRANSITION: 5,
        },
        blocking=True,
    )

    # The power fade ramps the color into place, so it is written instantly
    assert_color_written(
        device, HSBK(120.0, 0.5, 0.75, 3500), period=0.0, brightness=False
    )
    device.set_power.assert_awaited_once_with(True, duration=5.0)


async def test_transition_requests_one_postponed_refresh(
    hass: HomeAssistant,
) -> None:
    """Test a transition refreshes immediately and once when it finishes."""
    device = create_mock_light()
    await async_setup_lifx_entry(hass, device)
    device.refresh_state.reset_mock()

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID, LightServiceArgument.TRANSITION: 5},
        blocking=True,
    )
    device.refresh_state.assert_awaited_once()

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=6))
    await hass.async_block_till_done()
    assert device.refresh_state.await_count == 2


async def test_superseding_transition_cancels_old_refresh(
    hass: HomeAssistant,
) -> None:
    """Test a new operation cancels the previous transition-end refresh."""
    device = create_mock_light()
    await async_setup_lifx_entry(hass, device)
    device.refresh_state.reset_mock()

    first_cancel = MagicMock()
    second_cancel = MagicMock()
    with patch(
        "homeassistant.components.lifx.light.async_call_later",
        side_effect=[first_cancel, second_cancel],
    ):
        for brightness in (100, 200):
            await hass.services.async_call(
                LIGHT_DOMAIN,
                LightService.TURN_ON,
                {
                    TargetKey.ENTITY_ID: ENTITY_ID,
                    LightServiceArgument.BRIGHTNESS: brightness,
                    LightServiceArgument.TRANSITION: 5,
                },
                blocking=True,
            )

    first_cancel.assert_called_once_with()
    second_cancel.assert_not_called()


@pytest.mark.parametrize("extended", [True, False], ids=["extended", "legacy"])
async def test_multizone_selection(hass: HomeAssistant, extended: bool) -> None:
    """Test selected zones send the full span whatever the wire protocol is."""
    device = create_mock_multizone_light(extended=extended)
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.SET_STATE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LIFXServiceArgument.ZONES: [0],
            LightServiceArgument.BRIGHTNESS: 128,
            LightServiceArgument.TRANSITION: 2,
        },
        blocking=True,
    )

    first, *rest = device.state.zones
    device.set_all_color_zones.assert_awaited_once_with(
        [HSBK(first.hue, first.saturation, 128 / 255, first.kelvin), *rest],
        start=0,
        end=0,
        duration=2.0,
    )


async def test_multizone_brightness_preserves_zone_colors(
    hass: HomeAssistant,
) -> None:
    """Test whole-strip brightness retains each public zone color."""
    device = create_mock_multizone_light()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID, LightServiceArgument.BRIGHTNESS: 128},
        blocking=True,
    )

    zones = device.state.zones
    device.set_all_color_zones.assert_awaited_once_with(
        [HSBK(zone.hue, zone.saturation, 128 / 255, zone.kelvin) for zone in zones],
        start=0,
        end=len(zones) - 1,
        duration=LIFX_MIN_COLOR_RAMP,
    )
    device.set_waveform_optional.assert_not_awaited()


@pytest.mark.parametrize(
    ("service_data", "expected"),
    [
        pytest.param(
            {
                LightServiceArgument.HS_COLOR: (120.0, 50.0),
                LightServiceArgument.BRIGHTNESS: 128,
            },
            HSBK(120.0, 0.5, 128 / 255, 3500),
            id="color_and_brightness",
        ),
        pytest.param(
            {
                LightServiceArgument.COLOR_TEMP_KELVIN: 2700,
                LightServiceArgument.BRIGHTNESS: 128,
            },
            HSBK(0.0, 0.0, 128 / 255, 2700),
            id="color_temp_and_brightness",
        ),
    ],
)
async def test_multizone_full_overwrite_skips_reading_the_strip(
    hass: HomeAssistant, service_data: dict[str, Any], expected: HSBK
) -> None:
    """Test a change that leaves nothing of a zone showing writes without a read."""
    device = create_mock_multizone_light()
    device.state.color = HSBK(0.0, 1.0, 0.5, 3500)
    await async_setup_lifx_entry(hass, device)
    device.refresh_state.reset_mock()

    reads_before_write = None

    async def _record_reads(*args: Any, **kwargs: Any) -> None:
        nonlocal reads_before_write
        reads_before_write = device.refresh_state.await_count

    device.set_all_color_zones.side_effect = _record_reads

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
        blocking=True,
    )

    zone_count = device.state.zone_count
    device.set_all_color_zones.assert_awaited_once_with(
        [expected] * zone_count,
        start=0,
        end=zone_count - 1,
        duration=LIFX_MIN_COLOR_RAMP,
    )
    assert reads_before_write == 0


async def test_multizone_selection_writes_only_the_requested_window(
    hass: HomeAssistant,
) -> None:
    """Test a non-zero zone selection leaves the zones outside it untouched."""
    device = create_mock_multizone_light()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.SET_STATE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LIFXServiceArgument.ZONES: [1],
            LightServiceArgument.HS_COLOR: (120.0, 50.0),
        },
        blocking=True,
    )

    first, second, *rest = device.state.zones
    device.set_all_color_zones.assert_awaited_once_with(
        [first, HSBK(120.0, 0.5, second.brightness, second.kelvin), *rest],
        start=1,
        end=1,
        duration=LIFX_MIN_COLOR_RAMP,
    )


async def test_multizone_selection_outside_the_strip_writes_nothing(
    hass: HomeAssistant,
) -> None:
    """Test zone numbers past the end of the strip are dropped."""
    device = create_mock_multizone_light()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.SET_STATE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LIFXServiceArgument.ZONES: [99],
            LightServiceArgument.BRIGHTNESS: 128,
        },
        blocking=True,
    )

    device.set_all_color_zones.assert_not_awaited()
    device.set_waveform_optional.assert_not_awaited()


@pytest.mark.parametrize(
    ("service_data", "reads_expected"),
    [
        pytest.param(
            {LightServiceArgument.HS_COLOR: (120.0, 50.0)}, 1, id="partial_change_reads"
        ),
        pytest.param(
            {
                LightServiceArgument.HS_COLOR: (120.0, 50.0),
                LightServiceArgument.BRIGHTNESS: 128,
            },
            0,
            id="full_overwrite_skips_read",
        ),
    ],
)
async def test_matrix_reads_the_tiles_before_merging_over_them(
    hass: HomeAssistant, service_data: dict[str, Any], reads_expected: int
) -> None:
    """Test tiles are only merged over after the device has been read."""
    device = create_mock_matrix_light()
    await async_setup_lifx_entry(hass, device)
    device.refresh_state.reset_mock()

    reads_before_write = None

    async def _record_reads(*args: Any, **kwargs: Any) -> None:
        nonlocal reads_before_write
        reads_before_write = device.refresh_state.await_count

    device.set_matrix_colors.side_effect = _record_reads

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
        blocking=True,
    )

    assert reads_before_write == reads_expected


async def test_matrix_without_tile_colors_sets_the_whole_device(
    hass: HomeAssistant,
) -> None:
    """Test a matrix device with no cached tile colors writes the device color."""
    device = create_mock_matrix_light()
    device.state.tile_colors = []
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID, LightServiceArgument.HS_COLOR: (120.0, 50.0)},
        blocking=True,
    )

    assert_color_written(device, HSBK(120.0, 0.5, 0.5, 3500), brightness=False)
    device.set_matrix_colors.assert_not_awaited()


async def test_turn_on_with_effect_delegates_to_the_effect_service(
    hass: HomeAssistant, mock_effect_conductor: MagicMock
) -> None:
    """Test the effect attribute of light.turn_on calls the LIFX effect service."""
    device = create_mock_light()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LightServiceArgument.EFFECT: LIFXService.EFFECT_PULSE,
        },
        blocking=True,
    )
    # The effect service is called without waiting for it to finish
    await hass.async_block_till_done()

    effect, participants = mock_effect_conductor.start.await_args.args
    assert isinstance(effect, EffectPulse)
    assert participants == [device]
    device.set_waveform_optional.assert_not_awaited()


async def test_multizone_color_preserves_zone_brightness(hass: HomeAssistant) -> None:
    """Test a whole-strip color change keeps each zone at its own brightness."""
    device = create_mock_multizone_light()
    device.state.zones = [HSBK(300.0, 1.0, 1.0, 3500), HSBK(255.0, 1.0, 0.25, 3500)]
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID, LightServiceArgument.HS_COLOR: (120.0, 50.0)},
        blocking=True,
    )

    device.set_all_color_zones.assert_awaited_once_with(
        [HSBK(120.0, 0.5, 1.0, 3500), HSBK(120.0, 0.5, 0.25, 3500)],
        start=0,
        end=1,
        duration=LIFX_MIN_COLOR_RAMP,
    )
    device.set_waveform_optional.assert_not_awaited()


async def test_multizone_color_keeps_the_brightness_of_a_dark_strip(
    hass: HomeAssistant,
) -> None:
    """Test a color-only change on a dark strip reads its zones where they are."""
    device = create_mock_multizone_light()
    device.state.power = 0
    device.state.zones = [HSBK(300.0, 1.0, 1.0, 3500), HSBK(255.0, 1.0, 0.25, 3500)]
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID, LightServiceArgument.HS_COLOR: (120.0, 50.0)},
        blocking=True,
    )

    # Powered on once for the caller, since a dark strip still reports its zones
    assert device.set_power.await_args_list == [call(True, duration=0.0)]
    device.set_all_color_zones.assert_awaited_once_with(
        [HSBK(120.0, 0.5, 1.0, 3500), HSBK(120.0, 0.5, 0.25, 3500)],
        start=0,
        end=1,
        duration=0.0,
    )


@pytest.mark.parametrize(
    "factory",
    [create_mock_matrix_light, create_mock_luna_light, create_mock_ceiling_light],
)
async def test_matrix_color_uses_public_convenience_api(
    hass: HomeAssistant, factory: Callable[[], MockDevice]
) -> None:
    """Test matrix and ceiling color changes delegate tile mechanics."""
    device = factory()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LightServiceArgument.HS_COLOR: (120.0, 50.0),
            LightServiceArgument.TRANSITION: 1.5,
        },
        blocking=True,
    )

    expected = HSBK(120.0, 0.5, 0.5, 3500)
    assert device.set_matrix_colors.await_args_list == [
        call(tile.tile_index, [expected] * (tile.width * tile.height), duration=1500)
        for tile in device.state.chain
    ]


@pytest.mark.parametrize(
    "factory",
    [create_mock_matrix_light, create_mock_luna_light, create_mock_ceiling_light],
)
async def test_matrix_color_preserves_tile_brightness(
    hass: HomeAssistant, factory: Callable[[], MockDevice]
) -> None:
    """Test a whole-device color change keeps each tile at its own brightness."""
    device = factory()
    # Each tile is lit brightly across its first half and dimly across the rest
    halves = [
        (
            tile.width * tile.height // 2,
            tile.width * tile.height - tile.width * tile.height // 2,
        )
        for tile in device.state.chain
    ]
    device.state.tile_colors = [
        color
        for bright, dim in halves
        for color in [HSBK(0.0, 0.0, 1.0, 3500)] * bright
        + [HSBK(0.0, 0.0, 0.25, 3500)] * dim
    ]
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID, LightServiceArgument.HS_COLOR: (120.0, 50.0)},
        blocking=True,
    )

    assert device.set_matrix_colors.await_args_list == [
        call(
            tile.tile_index,
            [HSBK(120.0, 0.5, 1.0, 3500)] * bright
            + [HSBK(120.0, 0.5, 0.25, 3500)] * dim,
            duration=round(LIFX_MIN_COLOR_RAMP * 1000),
        )
        for tile, (bright, dim) in zip(device.state.chain, halves, strict=True)
    ]


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(LifxError("device unreachable"), id="library-error"),
        pytest.param(OSError("network down"), id="unexpected-error"),
    ],
)
@pytest.mark.parametrize(
    ("factory", "method"),
    [
        pytest.param(
            create_mock_multizone_light, "set_all_color_zones", id="multizone"
        ),
        pytest.param(create_mock_matrix_light, "set_matrix_colors", id="matrix"),
    ],
)
async def test_partial_write_is_refused_when_the_state_cannot_be_read(
    hass: HomeAssistant,
    factory: Callable[[], MockDevice],
    method: str,
    error: Exception,
) -> None:
    """Test a partial write is not merged over the state of a failed read."""
    device = factory()
    await async_setup_lifx_entry(hass, device)
    device.refresh_state.side_effect = error

    with pytest.raises(HomeAssistantError, match="could not be read"):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                LightServiceArgument.HS_COLOR: (120.0, 50.0),
            },
            blocking=True,
        )

    getattr(device, method).assert_not_awaited()


async def test_matrix_color_writes_each_tile_in_the_chain(
    hass: HomeAssistant,
) -> None:
    """Test a chained matrix device is written one tile at a time."""
    device = create_mock_matrix_light()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID, LightServiceArgument.HS_COLOR: (120.0, 50.0)},
        blocking=True,
    )

    expected = [HSBK(120.0, 0.5, 0.5, 3500)] * 64
    assert device.set_matrix_colors.await_args_list == [
        call(tile_index, expected, duration=round(LIFX_MIN_COLOR_RAMP * 1000))
        for tile_index in range(5)
    ]


async def test_matrix_color_stops_at_a_short_color_list(hass: HomeAssistant) -> None:
    """Test a chain reporting fewer colors than zones writes only whole tiles."""
    device = create_mock_matrix_light()
    device.state.tile_colors = device.state.tile_colors[:100]
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID, LightServiceArgument.HS_COLOR: (120.0, 50.0)},
        blocking=True,
    )

    device.set_matrix_colors.assert_awaited_once_with(
        0,
        [HSBK(120.0, 0.5, 0.5, 3500)] * 64,
        duration=round(LIFX_MIN_COLOR_RAMP * 1000),
    )


@pytest.mark.parametrize(
    "factory",
    [
        create_mock_matrix_light,
        create_mock_luna_light,
        create_mock_ceiling_light,
        create_mock_mirror_light,
    ],
)
@pytest.mark.parametrize(
    ("domain", "service"),
    [
        pytest.param(LIGHT_DOMAIN, LightService.TURN_ON, id="turn_on"),
        pytest.param(DOMAIN, LIFXService.SET_STATE, id="set_state"),
    ],
)
async def test_matrix_brightness_does_not_rewrite_the_tiles(
    hass: HomeAssistant,
    factory: Callable[[], MockDevice],
    domain: str,
    service: str,
) -> None:
    """Test matrix brightness is one write that leaves the tile colors alone."""
    device = factory()
    await async_setup_lifx_entry(hass, device)
    device.refresh_state.reset_mock()
    reads_before_write = None

    async def _record_reads(*args: Any, **kwargs: Any) -> None:
        nonlocal reads_before_write
        reads_before_write = device.refresh_state.await_count

    device.set_waveform_optional.side_effect = _record_reads

    await hass.services.async_call(
        domain,
        service,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LightServiceArgument.BRIGHTNESS: 51,
            LightServiceArgument.TRANSITION: 1.5,
        },
        blocking=True,
    )

    assert_color_written(
        device,
        HSBK(0.0, 0.0, 0.2, 3500),
        period=1.5,
        hue=False,
        saturation=False,
        kelvin=False,
    )
    assert reads_before_write == 0
    device.set_matrix_colors.assert_not_awaited()


async def test_deprecated_infrared_uses_public_level(hass: HomeAssistant) -> None:
    """Test the deprecated infrared field delegates a normalized public level."""
    device = create_mock_infrared_light()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.SET_STATE,
        {TargetKey.ENTITY_ID: ENTITY_ID, LIFXServiceArgument.INFRARED: 100},
        blocking=True,
    )

    device.set_infrared.assert_awaited_once_with(100 / 255)


async def test_hev_cycle_service(hass: HomeAssistant) -> None:
    """Test HEV cycle control retains the existing entity service."""
    device = create_mock_hev_light()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.SET_HEV_CYCLE_STATE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LIFXServiceArgument.POWER: True,
            LIFXServiceArgument.DURATION: 12,
        },
        blocking=True,
    )

    device.set_hev_cycle.assert_awaited_once_with(True, 12)


async def test_hev_cycle_library_error_becomes_home_assistant_error(
    hass: HomeAssistant,
) -> None:
    """Test a library failure surfaces as a Home Assistant error."""
    device = create_mock_hev_light()
    await async_setup_lifx_entry(hass, device)
    device.set_hev_cycle.side_effect = LifxError("device unreachable")

    with pytest.raises(HomeAssistantError, match="device unreachable"):
        await hass.services.async_call(
            DOMAIN,
            LIFXService.SET_HEV_CYCLE_STATE,
            {TargetKey.ENTITY_ID: ENTITY_ID, LIFXServiceArgument.POWER: True},
            blocking=True,
        )


async def test_hev_cycle_rejected_for_regular_light(hass: HomeAssistant) -> None:
    """Test the action a LIFX Clean bulb registers is turned down by other lights."""
    regular = create_mock_light(ip=OTHER_IP_ADDRESS, serial=OTHER_SERIAL)
    regular.state.label = OTHER_LABEL
    await async_setup_lifx_entries(hass, [create_mock_hev_light(), regular])

    with pytest.raises(ServiceValidationError, match="does not have HEV LEDs"):
        await hass.services.async_call(
            DOMAIN,
            LIFXService.SET_HEV_CYCLE_STATE,
            {TargetKey.ENTITY_ID: OTHER_ENTITY_ID, LIFXServiceArgument.POWER: True},
            blocking=True,
        )


async def test_hev_cycle_action_rejects_target_without_a_clean_bulb(
    hass: HomeAssistant,
) -> None:
    """Test the registered action rejects a light without HEV LEDs."""
    await async_setup_lifx_entry(hass, create_mock_light())

    assert hass.states.get(ENTITY_ID) is not None
    assert hass.services.has_service(DOMAIN, LIFXService.SET_HEV_CYCLE_STATE)
    with pytest.raises(ServiceValidationError, match="does not have HEV LEDs"):
        await hass.services.async_call(
            DOMAIN,
            LIFXService.SET_HEV_CYCLE_STATE,
            {TargetKey.ENTITY_ID: ENTITY_ID, LIFXServiceArgument.POWER: True},
            blocking=True,
        )


async def test_infrared_rejected_for_light_without_infrared(
    hass: HomeAssistant,
) -> None:
    """Test the deprecated infrared attribute rejects an unsupported device."""
    await async_setup_lifx_entry(hass, create_mock_light())

    with pytest.raises(ServiceValidationError, match="does not have infrared LEDs"):
        await hass.services.async_call(
            DOMAIN,
            LIFXService.SET_STATE,
            {TargetKey.ENTITY_ID: ENTITY_ID, LIFXServiceArgument.INFRARED: 128},
            blocking=True,
        )


async def test_effect_without_a_lifx_target_is_rejected(hass: HomeAssistant) -> None:
    """Test an effect action that resolves to no LIFX light reports it."""
    await async_setup_lifx_entry(hass, create_mock_light())

    with pytest.raises(ServiceValidationError, match="include no LIFX light"):
        await hass.services.async_call(
            DOMAIN,
            LIFXService.EFFECT_PULSE,
            {TargetKey.ENTITY_ID: "light.does_not_exist"},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("service", "message"),
    [
        pytest.param(
            LIFXService.EFFECT_FLAME, "no LIFX matrix light", id="flame-needs-matrix"
        ),
        pytest.param(
            LIFXService.EFFECT_COLORSWEEP,
            "no LIFX Mirror",
            id="color-sweep-needs-mirror",
        ),
        pytest.param(
            LIFXService.EFFECT_MOVE,
            "no LIFX multizone light",
            id="move-needs-multizone",
        ),
        pytest.param(
            LIFXService.EFFECT_SKY,
            "no LIFX light that runs the Sky effect",
            id="sky-needs-sky-firmware",
        ),
    ],
)
async def test_firmware_effect_named_on_an_incapable_light_is_rejected(
    hass: HomeAssistant, service: str, message: str
) -> None:
    """Test a firmware effect reports a target set that cannot run it."""
    device = create_mock_light()
    await async_setup_lifx_entry(hass, device)

    with pytest.raises(ServiceValidationError, match=message):
        await hass.services.async_call(
            DOMAIN, service, {TargetKey.ENTITY_ID: ENTITY_ID}, blocking=True
        )

    device.set_power.assert_not_called()


async def test_firmware_effect_on_an_area_without_a_capable_light_is_a_no_op(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test an area that holds a LIFX light but no matrix one is not an error.

    Naming a light that cannot run the effect is a mistake, but sweeping an
    area that happens to hold none is not.
    """
    device = create_mock_light()
    entry = await async_setup_lifx_entry(hass, device)
    area = area_registry.async_create("No Matrix Here")
    registered = device_registry.async_get_device_by_identifier(
        (DOMAIN, SERIAL), entry.entry_id
    )
    assert registered is not None
    device_registry.async_update_device(registered.id, area_id=area.id)

    await hass.services.async_call(
        DOMAIN, LIFXService.EFFECT_FLAME, {TargetKey.AREA_ID: area.id}, blocking=True
    )

    device.set_power.assert_not_called()


async def test_effect_on_an_area_without_a_lifx_light_is_a_no_op(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
) -> None:
    """Test an effect action on an area holding no LIFX light does nothing."""
    device = create_mock_light()
    await async_setup_lifx_entry(hass, device)
    area = area_registry.async_create("No LIFX Here")

    await hass.services.async_call(
        DOMAIN,
        LIFXService.EFFECT_PULSE,
        {TargetKey.AREA_ID: area.id},
        blocking=True,
    )

    device.set_waveform_optional.assert_not_called()


@pytest.mark.parametrize(
    ("factory", "method", "domain", "service", "data"),
    [
        (
            create_mock_light,
            "set_waveform_optional",
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {LightServiceArgument.HS_COLOR: (120.0, 50.0)},
        ),
        (create_mock_light, "set_power", LIGHT_DOMAIN, LightService.TURN_OFF, {}),
        (
            create_mock_multizone_light,
            "set_all_color_zones",
            DOMAIN,
            LIFXService.SET_STATE,
            {LIFXServiceArgument.ZONES: [0], LightServiceArgument.BRIGHTNESS: 128},
        ),
        (
            create_mock_matrix_light,
            "set_matrix_colors",
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {LightServiceArgument.HS_COLOR: (120.0, 50.0)},
        ),
        (
            create_mock_infrared_light,
            "set_infrared",
            DOMAIN,
            LIFXService.SET_STATE,
            {LIFXServiceArgument.INFRARED: 100},
        ),
    ],
)
async def test_library_errors_become_home_assistant_errors(
    hass: HomeAssistant,
    factory: Callable[[], MockDevice],
    method: str,
    domain: str,
    service: str,
    data: dict[str, Any],
) -> None:
    """Test LifxError is translated around each public library operation."""
    device = factory()
    setattr(device, method, AsyncMock(side_effect=LifxError("boom")))
    await async_setup_lifx_entry(hass, device)

    with pytest.raises(HomeAssistantError, match="boom"):
        await hass.services.async_call(
            domain,
            service,
            {TargetKey.ENTITY_ID: ENTITY_ID, **data},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("missed_polls", "expected_state"),
    [
        pytest.param(1, STATE_ON, id="one_missed_poll"),
        pytest.param(2, STATE_ON, id="two_missed_polls"),
        pytest.param(3, STATE_UNAVAILABLE, id="three_missed_polls"),
    ],
)
async def test_light_is_unavailable_after_three_missed_polls(
    hass: HomeAssistant, missed_polls: int, expected_state: str
) -> None:
    """Test a light keeps its last state until it misses three polls in a row."""
    device = create_mock_light()
    device.state.power = 65535
    await async_setup_lifx_entry(hass, device)
    device.refresh_state.side_effect = LifxError("offline")

    for _ in range(missed_polls):
        await async_trigger_update(hass)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == expected_state


async def test_answered_poll_resets_missed_polls(hass: HomeAssistant) -> None:
    """Test the missed polls are counted again after the light answers."""
    device = create_mock_light()
    device.state.power = 65535
    await async_setup_lifx_entry(hass, device)

    device.refresh_state.side_effect = LifxError("offline")
    await async_trigger_update(hass)
    await async_trigger_update(hass)
    device.refresh_state.side_effect = None
    await async_trigger_update(hass)
    device.refresh_state.side_effect = LifxError("offline")
    await async_trigger_update(hass)
    await async_trigger_update(hass)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == STATE_ON


async def test_light_recovers_after_being_unavailable(hass: HomeAssistant) -> None:
    """Test a light is available again as soon as it answers a poll."""
    device = create_mock_light()
    device.state.power = 65535
    await async_setup_lifx_entry(hass, device)
    device.refresh_state.side_effect = LifxError("offline")
    for _ in range(3):
        await async_trigger_update(hass)

    device.refresh_state.side_effect = None
    await async_trigger_update(hass)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == STATE_ON


async def test_unavailable_light_only_recovers_by_answering(
    hass: HomeAssistant,
) -> None:
    """Test a missed poll does not bring back a light that went unavailable."""
    device = create_mock_light()
    device.state.power = 65535
    await async_setup_lifx_entry(hass, device)

    device.refresh_state.side_effect = OSError("network down")
    await async_trigger_update(hass)
    device.refresh_state.side_effect = LifxError("offline")
    await async_trigger_update(hass)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == STATE_UNAVAILABLE

    device.refresh_state.side_effect = None
    await async_trigger_update(hass)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == STATE_ON


@pytest.mark.parametrize(
    "data",
    [{LIFXServiceArgument.INFRARED: 256}, {LIFXServiceArgument.ZONES: [-1]}],
)
async def test_set_state_schema_rejects_invalid_values(
    hass: HomeAssistant, data: dict[str, Any]
) -> None:
    """Test the retained set_state service schema."""
    await async_setup_lifx_entry(hass, create_mock_light())

    with pytest.raises((HomeAssistantError, probatio.Invalid)):
        await hass.services.async_call(
            DOMAIN,
            LIFXService.SET_STATE,
            {TargetKey.ENTITY_ID: ENTITY_ID, **data},
            blocking=True,
        )


async def test_light_starts_off(hass: HomeAssistant) -> None:
    """Test public power state zero is exposed as off."""
    device = create_mock_light()
    device.state.power = 0
    await async_setup_lifx_entry(hass, device)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == STATE_OFF


def _theme_label(slug: str) -> str:
    """Return the label the app shows for a theme."""
    theme = ThemeLibrary.get(slug)
    return f"{theme.category} > {theme.unicode_name}"


def _theme_sort_key(slug: str) -> tuple[str, str]:
    """Order themes as the app does: by category, then by name."""
    theme = ThemeLibrary.get(slug)
    return theme.category, theme.unicode_name.casefold()


def _load_strings() -> dict[str, Any]:
    """Return the integration's source strings."""
    return json.loads(
        Path(lifx.__path__[0], "strings.json").read_text(encoding="utf-8")
    )


def test_theme_options_list_each_library_theme_once() -> None:
    """Test the dropdowns offer every theme once, grouped by category.

    Rename aliases would repeat their successor's label, so they are left out
    of the dropdowns while the schemas keep accepting them.
    """
    canonical = [
        slug
        for slug in ThemeLibrary.get_available_themes()
        if ThemeLibrary.get(slug).disposition != "renamed"
    ]

    assert sorted(THEME_OPTIONS) == sorted(canonical)
    assert len(THEME_OPTIONS) == 378
    assert sorted(THEME_OPTIONS, key=_theme_sort_key) == THEME_OPTIONS


@pytest.mark.parametrize(
    "service",
    [LIFXService.EFFECT_MOVE, LIFXService.EFFECT_MORPH, LIFXService.PAINT_THEME],
)
def test_theme_selectors_use_the_labelled_options(service: str) -> None:
    """Test every theme field offers the labelled theme dropdown."""
    services = load_yaml_dict(f"{lifx.__path__[0]}/services.yaml")
    selector = services[service]["fields"][LIFXServiceArgument.THEME]["selector"][
        "select"
    ]

    assert selector["options"] == THEME_OPTIONS
    assert selector["translation_key"] == "theme"


def test_theme_labels_name_category_and_theme() -> None:
    """Test each dropdown label is the app's category and name.

    Only the Theme select offers rename aliases, so only it labels them.
    """
    strings = _load_strings()

    assert strings["selector"]["theme"]["options"] == {
        slug: _theme_label(slug) for slug in THEME_OPTIONS
    }
    assert strings["entity"]["select"]["theme"]["state"] == {
        **{
            slug: f"[%key:component::lifx::selector::theme::options::{slug}%]"
            for slug in THEME_OPTIONS
        },
        "aurora_borealis": "Nature > Aurora Borealis (renamed to Aurora)",
        "energising": "Moods > Energising (renamed to Energizing)",
        "forest": "Nature > Forest (renamed to Forrest)",
    }


@pytest.mark.parametrize(
    ("service", "default"),
    [
        pytest.param(LIFXService.EFFECT_MOVE, None, id="move"),
        pytest.param(LIFXService.PAINT_THEME, "exciting", id="paint_theme"),
    ],
)
def test_theme_field_default_matches_the_action(
    service: str, default: str | None
) -> None:
    """Test the UI pre-fills the theme the action applies when none is given.

    Move applies no theme without one, so a default would suggest a color
    change the action does not otherwise make.
    """
    services = load_yaml_dict(f"{lifx.__path__[0]}/services.yaml")

    assert (
        services[service]["fields"][LIFXServiceArgument.THEME].get("default") == default
    )


@pytest.mark.parametrize(
    ("service", "factory", "palette"),
    [
        pytest.param(
            LIFXService.EFFECT_MORPH,
            create_mock_matrix_light,
            [(0, 100, 100, 3500)],
            id="morph-below-minimum",
        ),
        pytest.param(
            LIFXService.EFFECT_MORPH,
            create_mock_matrix_light,
            [(0, 100, 100, 3500)] * 17,
            id="morph-above-maximum",
        ),
        pytest.param(
            LIFXService.EFFECT_SKY,
            create_mock_matrix_light,
            [(0, 100, 100, 3500)] * 7,
            id="sky-above-maximum",
        ),
        pytest.param(
            LIFXService.EFFECT_COLORSWEEP,
            create_mock_mirror_light,
            [(0, 100, 100, 3500)],
            id="color-sweep-below-minimum",
        ),
        pytest.param(
            LIFXService.EFFECT_COLORSWEEP,
            create_mock_mirror_light,
            [(0, 100, 100, 3500)] * 17,
            id="color-sweep-above-maximum",
        ),
        pytest.param(
            LIFXService.PAINT_THEME,
            create_mock_light,
            [(0, 100, 100, 3500)],
            id="paint-theme-below-minimum",
        ),
        pytest.param(
            LIFXService.PAINT_THEME,
            create_mock_light,
            [(0, 100, 100, 3500)] * 17,
            id="paint-theme-above-maximum",
        ),
    ],
)
async def test_palette_bounds_match_the_documented_action(
    hass: HomeAssistant,
    service: str,
    factory: Callable[[], MockDevice],
    palette: list[tuple[int, int, int, int]],
) -> None:
    """Test palettes outside the documented bounds are rejected."""
    device = factory()
    await async_setup_lifx_entry(hass, device)

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            service,
            {TargetKey.ENTITY_ID: ENTITY_ID, LIFXServiceArgument.PALETTE: palette},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("service", "service_data", "factory"),
    [
        pytest.param(LIFXService.PAINT_THEME, {}, create_mock_light, id="paint_theme"),
        pytest.param(
            LIFXService.EFFECT_MOVE,
            {LIFXServiceArgument.SPEED: 3},
            create_mock_multizone_light,
            id="move",
        ),
    ],
)
async def test_renamed_theme_paints_its_successor(
    hass: HomeAssistant,
    service: str,
    service_data: dict[str, Any],
    factory: Callable[[], MockDevice],
) -> None:
    """Test a renamed theme paints, and is recorded as, the theme it became.

    The library records the slug it is given, and the selects only offer the
    successor, so painting the alias itself would leave them blank.
    """
    device = factory()
    await async_setup_lifx_entry(hass, device)

    await hass.services.async_call(
        DOMAIN,
        service,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LIFXServiceArgument.THEME: "forest",
            **service_data,
        },
        blocking=True,
    )

    assert device.apply_theme.await_args.args[0].slug == "forrest"


async def test_set_mood_applies_one_group_across_the_targets(
    hass: HomeAssistant, mock_device_group: MagicMock
) -> None:
    """Test one call applies the Mood to every target together.

    Bulbs in one group share the Mood's colours out, as in the LIFX app.
    """
    first = create_mock_light()
    second = create_mock_light(ip=OTHER_IP_ADDRESS, serial=OTHER_SERIAL)
    second.state.label = OTHER_LABEL
    await async_setup_lifx_entries(hass, [first, second])

    await hass.services.async_call(
        DOMAIN,
        LIFXService.SET_MOOD,
        {
            TargetKey.ENTITY_ID: [ENTITY_ID, OTHER_ENTITY_ID],
            LIFXServiceArgument.MOOD: "dream",
        },
        blocking=True,
    )

    mock_device_group.assert_called_once()
    assert set(mock_device_group.call_args.args[0]) == {first, second}
    group = mock_device_group.return_value
    group.apply_mood.assert_awaited_once()
    assert group.apply_mood.await_args.args[0].slug == "dream"


async def test_set_mood_follows_a_rename(
    hass: HomeAssistant, mock_device_group: MagicMock
) -> None:
    """Test a renamed Mood is applied as the Mood it became."""
    await async_setup_lifx_entry(hass, create_mock_light())

    await hass.services.async_call(
        DOMAIN,
        LIFXService.SET_MOOD,
        {TargetKey.ENTITY_ID: ENTITY_ID, LIFXServiceArgument.MOOD: "energising"},
        blocking=True,
    )

    group = mock_device_group.return_value
    assert group.apply_mood.await_args.args[0].slug == "energizing"


async def test_set_mood_updates_each_target_mood_select(
    hass: HomeAssistant, mock_device_group: MagicMock
) -> None:
    """Test each target's Mood select shows the Mood once the action applies it."""
    device = create_mock_multizone_light()
    await async_setup_lifx_entry(hass, device)

    async def apply_mood(theme: Theme) -> None:
        record_paint(device, "mood", theme.slug)

    mock_device_group.return_value.apply_mood.side_effect = apply_mood
    await hass.services.async_call(
        DOMAIN,
        LIFXService.SET_MOOD,
        {TargetKey.ENTITY_ID: ENTITY_ID, LIFXServiceArgument.MOOD: "dream"},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("select.my_group_my_bulb_mood")
    assert state
    assert state.state == "dream"


async def test_set_mood_rejects_a_component_only_target(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_device_group: MagicMock,
) -> None:
    """Test a Mood cannot be applied to one component of a Ceiling.

    Moods paint whole devices, so naming only a component must not paint the light.
    """
    device = create_mock_ceiling_light()
    await async_setup_lifx_entry(hass, device)
    downlight = entity_registry.async_get_entity_id(
        Platform.LIGHT, DOMAIN, f"{SERIAL}_downlight"
    )
    assert downlight
    assert hass.states.get(downlight)

    with pytest.raises(ServiceValidationError, match="include no LIFX light"):
        await hass.services.async_call(
            DOMAIN,
            LIFXService.SET_MOOD,
            {TargetKey.ENTITY_ID: downlight, LIFXServiceArgument.MOOD: "dream"},
            blocking=True,
        )

    mock_device_group.return_value.apply_mood.assert_not_awaited()


@pytest.mark.usefixtures("mock_device_group")
async def test_set_mood_requires_a_known_mood(hass: HomeAssistant) -> None:
    """Test the action rejects a Mood the library does not have."""
    await async_setup_lifx_entry(hass, create_mock_light())

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            LIFXService.SET_MOOD,
            {TargetKey.ENTITY_ID: ENTITY_ID, LIFXServiceArgument.MOOD: "no_such_mood"},
            blocking=True,
        )


def test_set_mood_selector_uses_the_labelled_options() -> None:
    """Test the Mood field offers the labelled theme dropdown."""
    services = load_yaml_dict(f"{lifx.__path__[0]}/services.yaml")
    field = services[LIFXService.SET_MOOD]["fields"][LIFXServiceArgument.MOOD]

    assert field["required"] is True
    assert field["selector"]["select"]["options"] == THEME_OPTIONS
    assert field["selector"]["select"]["translation_key"] == "theme"


async def test_set_mood_on_an_area_applies_each_whole_light_once(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_device_group: MagicMock,
) -> None:
    """Test an area holding a Ceiling and its components applies the Ceiling once."""
    device = create_mock_ceiling_light()
    entry = await async_setup_lifx_entry(hass, device)
    # Area targets skip hidden entities, so the components only count once shown
    for key in ("uplight", "downlight"):
        entity_registry.async_update_entity(f"{ENTITY_ID}_{key}", hidden_by=None)
    area = area_registry.async_create("Living Room")
    registered = device_registry.async_get_device_by_identifier(
        (DOMAIN, SERIAL), entry.entry_id
    )
    assert registered is not None
    device_registry.async_update_device(registered.id, area_id=area.id)

    await hass.services.async_call(
        DOMAIN,
        LIFXService.SET_MOOD,
        {TargetKey.AREA_ID: area.id, LIFXServiceArgument.MOOD: "dream"},
        blocking=True,
    )

    mock_device_group.assert_called_once_with([device])
