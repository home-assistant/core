"""Tests for the Overkiz button platform."""

from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.const import (
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import FixtureDevice, MockOverkizClient, SetupOverkizIntegration
from .helpers import assert_command_call, async_deliver_events, device_unavailable_event

MY_POSITION = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "io://1234-1234-6233/12184029",
    "button.office_garden_house_shutter_my_position",
)
IDENTIFY = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "io://1234-1234-6233/12184029",
    "button.office_garden_house_shutter_identify",
)
CHECK_EVENT_TRIGGER = FixtureDevice(
    "setup/cloud_nexity_rail_din_europe.json",
    "io://1234-5678-1698/8907539",
    "button.maple_residence_living_room_smoke_detector_test",
)
VELUX_WINDOW = FixtureDevice(
    "setup/cloud_somfy_tahoma_switch_sc_europe.json",
    "io://1234-5678-5010/13522671",
    "button.loft_loft_window_ventilation_position",
)
STUDIO_WINDOW = FixtureDevice(
    "setup/cloud_somfy_tahoma_switch_sc_europe.json",
    "io://1234-5678-5010/3912866",
    "button.loft_studio_window_my_position",
)
GARAGE_DOOR = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "io://1234-1234-6233/16730050",
    "button.living_room_garage_door_partial_position",
)
GATE = FixtureDevice(
    "setup/local_somfy_tahoma_switch_europe_2.json",
    "io://1234-5678-1516/4204152",
    "button.elixo_3s_io_pedestrian_position",
)
VENETIAN_BLIND = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "ogp://1234-1234-6233/16730100",
    "button.main_bedroom_bedroom_venetian_blind_my_position",
)
STEP_POSITIVE = FixtureDevice(
    "setup/cloud_somfy_connexoon_rts_asia.json",
    "rts://1234-1234-6362/16752757",
    "button.palm_court_led_strip_brightness_up",
)
STEP_NEGATIVE = FixtureDevice(
    "setup/cloud_somfy_connexoon_rts_asia.json",
    "rts://1234-1234-6362/16752757",
    "button.palm_court_led_strip_brightness_down",
)

TILT_STEP_OPEN = FixtureDevice(
    "setup/cloud_somfy_connexoon_rts_asia.json",
    "rts://1234-1234-6362/16730044",
    "button.palm_court_jaloezie_open_tilt_one_step",
)
TILT_STEP_CLOSE = FixtureDevice(
    "setup/cloud_somfy_connexoon_rts_asia.json",
    "rts://1234-1234-6362/16730044",
    "button.palm_court_jaloezie_close_tilt_one_step",
)

SNAPSHOT_FIXTURES = [
    MY_POSITION,
    CHECK_EVENT_TRIGGER,
    VELUX_WINDOW,
    GATE,
    STEP_POSITIVE,
]


@pytest.fixture(autouse=True)
def fixture_platforms() -> Generator[None]:
    """Limit platforms to button only."""
    with patch("homeassistant.components.overkiz.PLATFORMS", [Platform.BUTTON]):
        yield


@pytest.mark.parametrize(
    "device",
    SNAPSHOT_FIXTURES,
    ids=[Path(device.fixture).name for device in SNAPSHOT_FIXTURES],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_button_entities_snapshot(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    device: FixtureDevice,
) -> None:
    """Test representative real setups via snapshot."""
    config_entry = await setup_overkiz_integration(fixture=device.fixture)

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_button_press(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
) -> None:
    """Test pressing a button without arguments sends the correct command."""
    await setup_overkiz_integration(fixture=MY_POSITION.fixture)

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: MY_POSITION.entity_id},
        blocking=True,
    )

    assert_command_call(
        mock_client,
        device_url=MY_POSITION.device_url,
        command_name="my",
    )


@pytest.mark.parametrize(
    ("device", "command_name", "parameters"),
    [
        pytest.param(STEP_POSITIVE, "stepPositive", [5], id="step_positive"),
        pytest.param(STEP_NEGATIVE, "stepNegative", [5], id="step_negative"),
        pytest.param(TILT_STEP_OPEN, "tiltPositive", [5], id="tilt_step_open"),
        pytest.param(TILT_STEP_CLOSE, "tiltNegative", [5], id="tilt_step_close"),
        pytest.param(VELUX_WINDOW, "goToAlias", ["55299"], id="alias_ventilation"),
        pytest.param(STUDIO_WINDOW, "goToAlias", ["1"], id="alias_favorite1"),
        pytest.param(GARAGE_DOOR, "goToAlias", ["55305"], id="alias_partial"),
        pytest.param(GATE, "goToAlias", ["55303"], id="alias_pedestrian"),
        pytest.param(
            VENETIAN_BLIND, "goToAlias", ["6"], id="alias_favorite1_most_featured"
        ),
    ],
)
async def test_button_press_with_args(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    device: FixtureDevice,
    command_name: str,
    parameters: list[Any],
) -> None:
    """Test pressing a button with arguments sends the correct command."""
    await setup_overkiz_integration(fixture=device.fixture)

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: device.entity_id},
        blocking=True,
    )

    assert_command_call(
        mock_client,
        device_url=device.device_url,
        command_name=command_name,
        parameters=parameters,
    )


async def test_button_unavailability(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test button becomes unavailable when device goes offline."""
    await setup_overkiz_integration(fixture=MY_POSITION.fixture)

    state = hass.states.get(MY_POSITION.entity_id)
    assert state
    assert state.state != STATE_UNAVAILABLE

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_unavailable_event(
                device_url=MY_POSITION.device_url,
            )
        ],
    )

    assert hass.states.get(MY_POSITION.entity_id).state == STATE_UNAVAILABLE


async def test_no_button_without_supported_aliases_attribute(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
) -> None:
    """Test that no goToAlias button is created when SupportedAliases attribute is missing."""
    await setup_overkiz_integration(
        fixture="setup/local_somfy_tahoma_switch_europe_2.json"
    )

    # The Roof Window device in this fixture has a goToAlias command but no
    # core:SupportedAliases attribute, so it should not get an alias button.
    assert hass.states.get("button.roof_window_my_position") is None


async def test_one_alias_button_per_type(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that a type advertised under several alias ids yields a single button."""
    await setup_overkiz_integration(fixture=VENETIAN_BLIND.fixture)

    # This blind advertises six favorite1 slots for one logical "My position".
    device_entry = entity_registry.async_get(VENETIAN_BLIND.entity_id)
    assert device_entry
    alias_entries = [
        entry
        for entry in er.async_entries_for_device(
            entity_registry, device_entry.device_id
        )
        if "goToAlias" in entry.unique_id
    ]

    assert len(alias_entries) == 1


async def test_button_alias_without_translation(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that an alias type we don't translate yet still gets a named button."""
    with patch(
        "homeassistant.components.overkiz.button.ALIAS_TYPES_WITH_TRANSLATION", set()
    ):
        await setup_overkiz_integration(fixture=VELUX_WINDOW.fixture)

    state = hass.states.get(VELUX_WINDOW.entity_id)
    assert state
    assert (
        state.attributes[EntityStateAttribute.FRIENDLY_NAME]
        == "Loft Window Ventilation position"
    )
    assert state.attributes[EntityStateAttribute.ICON] == "mdi:star"
    assert "Unsupported goToAlias type ventilation (55299)" in caplog.text
