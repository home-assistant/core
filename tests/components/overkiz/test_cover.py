"""Tests for the Overkiz cover platform."""

import asyncio
from collections.abc import Generator
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

from aiohttp import ClientConnectorError, ServerDisconnectedError
from freezegun.api import FrozenDateTimeFactory
from pyoverkiz.enums import APIType, ExecutionState, OverkizCommandParam, OverkizState
from pyoverkiz.models import DeviceStateChangedEvent, Event, ExecutionStateChangedEvent
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverEntityFeature,
    CoverEntityStateAttribute,
    CoverService,
    CoverServiceArgument,
    CoverState,
)
from homeassistant.components.overkiz import DOMAIN
from homeassistant.components.overkiz.const import (
    COMMAND_RETRY_DELAYS,
    COMMAND_RETRY_TIMEOUT,
    MAX_COMMAND_FAILURES,
    UPDATE_INTERVAL,
    UPDATE_INTERVAL_ALL_ASSUMED_STATE,
    OverkizServiceArgument,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    EVENT_HOMEASSISTANT_STARTED,
    SERVICE_CLOSE_COVER,
    SERVICE_STOP_COVER,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import CoreState, HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component

from .conftest import FixtureDevice, MockOverkizClient, SetupOverkizIntegration
from .helpers import (
    assert_command_call,
    async_deliver_events,
    device_available_event,
    device_removed_event,
    device_state_changed_event,
    device_unavailable_event,
    execution_registered_event,
    execution_state_changed_event,
    gateway_alive_event,
    gateway_down_event,
)

AWNING = FixtureDevice(
    "setup/local_somfy_connexoon_europe.json",
    "io://1234-1234-1234/5928357",
    "cover.terrace_awning",
)
LOW_SPEED = FixtureDevice(
    "setup/cloud_nexity_rail_din_europe.json",
    "io://1234-5678-1698/141613",
    "cover.maple_residence_nursery_shutter",
)
DEPRECATED_LOW_SPEED_ENTITY_ID = "cover.maple_residence_nursery_shutter_low_speed"
DEPRECATED_LOW_SPEED_ISSUE_ID = f"deprecated_low_speed_cover_{LOW_SPEED.device_url}"
CLOSE_SLOWLY_AUTOMATION = {
    "id": "close_shutter_slowly",
    "alias": "Close shutter slowly",
    "triggers": {"trigger": "event", "event_type": "test_event"},
    "actions": {
        "action": "cover.close_cover",
        "target": {"entity_id": DEPRECATED_LOW_SPEED_ENTITY_ID},
    },
}
PERGOLA = FixtureDevice(
    "setup/local_somfy_tahoma_v2_europe.json",
    "io://1234-5678-3293/7614902",
    "cover.garden_pergola",
)
UP_DOWN_BIOCLIMATIC_PERGOLA = FixtureDevice(
    "setup/local_somfy_tahoma_v2_europe.json",
    "rts://1234-5678-3293/16757826",
    "cover.kitchen_pergola",
)
RTS = FixtureDevice(
    "setup/cloud_somfy_connexoon_rts_asia.json",
    "rts://1234-1234-6362/16730022",
    "cover.patio_shutter",
)
SHUTTER = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "io://1234-1234-6233/12184029",
    "cover.office_garden_house_shutter",
)
GARAGE = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "io://1234-1234-6233/1166863",
    "cover.living_room_main_garage_door",
)
TILTED_WINDOW = FixtureDevice(
    "setup/local_somfy_tahoma_switch_europe_3.json",
    "io://1234-5678-9373/10202865",
    "cover.main_bedroom_bedroom_blinds",
)
# Device with ClosureState=108
DYNAMIC_EXTERIOR_VENETIAN_BLIND = FixtureDevice(
    "setup/local_somfy_tahoma_switch_europe.json",
    "io://1234-5678-6508/4877511",
    "cover.office_blinds",
)
# Device with ClosureState=124
POSITIONABLE_ROLLER_SHUTTER_UNO = FixtureDevice(
    "setup/local_somfy_tahoma_switch_europe_2.json",
    "io://1234-5678-1516/3656107",
    "cover.front_door_shutter",
)
# Device that only reports TargetClosureState (no ClosureState/OpenClosedState)
POSITIONABLE_SCREEN_UNO = FixtureDevice(
    "setup/local_somfy_tahoma_switch_europe_2.json",
    "io://1234-5678-1516/3959838",
    "cover.patio_screen",
)
POSITIONABLE_DUAL_ROLLER_SHUTTER = FixtureDevice(
    "setup/cloud_somfy_tahoma_switch_sc_europe.json",
    "io://1234-5678-5010/12931361",
    "cover.veranda_veranda_roller_shutter",
)
TILT_ONLY_VENETIAN_BLIND = FixtureDevice(
    "setup/cloud_somfy_connexoon_rts_asia.json",
    "rts://1234-1234-6362/16730044",
    "cover.palm_court_jaloezie",
)
UP_DOWN_VENETIAN_BLIND = FixtureDevice(
    "setup/cloud_somfy_connexoon_rts_asia.json",
    "rts://1234-1234-6362/16747291",
    "cover.palm_court_office_venetian_blind",
)
UP_DOWN_SHEER_SCREEN = FixtureDevice(
    "setup/cloud_somfy_connexoon_rts_asia.json",
    "rts://1234-1234-6362/16753206",
    "cover.palm_court_kitchen_sheer_screen",
)
# RTSGeneric only exposes raw up/down/stop commands (no open/close)
RTS_GENERIC = FixtureDevice(
    "setup/cloud_somfy_connexoon_rts_asia.json",
    "rts://1234-1234-6362/16718220",
    "cover.palm_court_living_room_screen",
)
DISCRETE_GARAGE_DOOR = FixtureDevice(
    "setup/local_somfy_tahoma_v2_europe.json",
    "io://1234-5678-3293/12745774",
    "cover.garage_door_rollixo",
)
DYNAMIC_GARAGE_DOOR = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "io://1234-1234-6233/16730050",
    "cover.living_room_garage_door",
)
DYNAMIC_GARAGE_DOOR_OGP = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "ogp://1234-1234-6233/6632544",
    "cover.living_room_ogp_garage_door",
)
PARTIAL_GARAGE_DOOR = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "io://1234-1234-6233/7433515",
    "cover.living_room_partial_garage_door",
)
RTS_GATE_4T = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "rts://1234-1234-6233/16730717",
    "cover.living_room_rts_gate",
)
RTS_GARAGE_DOOR_4T = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "rts://1234-1234-6233/16721270",
    "cover.living_room_rts_garage_door_4t",
)
CYCLIC_GARAGE_DOOR = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "io://1234-1234-6233/6416929",
    "cover.living_room_cyclic_garage_door",
)
CYCLIC_SWINGING_GATE = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "io://1234-1234-8983/1959462",
    "cover.living_room_swinging_gate",
)
SLIDING_DISCRETE_GATE = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "io://1234-1234-6233/16730051",
    "cover.living_room_sliding_gate",
)
DYNAMIC_GATE = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "ogp://1234-1234-6233/10410217",
    "cover.living_room_ogp_gate",
)
DYNAMIC_PERGOLA = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "ogp://1234-1234-6233/14356699",
    "cover.living_room_somfy_pergola",
)
DYNAMIC_PERGOLA_TILT_ONLY = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "ogp://1234-1234-6233/10943109",
    "cover.living_room_bioclimatic_pergola",
)
PERGOLA_HORIZONTAL_AWNING = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "io://1234-1234-6233/11447718",
    "cover.living_room_pergola_awning",
)
DYNAMIC_VENETIAN_BLIND = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "ogp://1234-1234-6233/16730100",
    "cover.main_bedroom_bedroom_venetian_blind",
)
POSITIONABLE_VENETIAN_BLIND = FixtureDevice(
    "setup/local_somfy_tahoma_v2_europe.json",
    "zigbee://1234-5678-3293/16730099",
    "cover.living_room_venetian_blind",
)

SNAPSHOT_FIXTURES = [
    AWNING,
    LOW_SPEED,
    PERGOLA,
    RTS,
    SHUTTER,
    TILTED_WINDOW,
    DYNAMIC_EXTERIOR_VENETIAN_BLIND,
    POSITIONABLE_ROLLER_SHUTTER_UNO,
    POSITIONABLE_DUAL_ROLLER_SHUTTER,
]


@pytest.fixture(autouse=True)
def fixture_platforms() -> Generator[None]:
    """Limit platforms to cover only."""
    with patch("homeassistant.components.overkiz.PLATFORMS", [Platform.COVER]):
        yield


@pytest.mark.parametrize(
    "device",
    SNAPSHOT_FIXTURES,
    ids=[Path(device.fixture).name for device in SNAPSHOT_FIXTURES],
)
async def test_cover_entities_snapshot(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    device: FixtureDevice,
) -> None:
    """Test representative real setups via snapshot."""
    config_entry = await setup_overkiz_integration(fixture=device.fixture)

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.parametrize(
    ("device", "service", "command_name", "parameters", "expected_state"),
    [
        (SHUTTER, CoverService.OPEN, "open", None, CoverState.OPENING),
        (AWNING, CoverService.OPEN, "deploy", None, CoverState.OPENING),
        (GARAGE, CoverService.OPEN, "open", None, CoverState.OPENING),
        (DISCRETE_GARAGE_DOOR, CoverService.OPEN, "open", None, CoverState.OPENING),
        (DYNAMIC_GARAGE_DOOR, CoverService.OPEN, "open", None, CoverState.OPENING),
        (DYNAMIC_GARAGE_DOOR_OGP, CoverService.OPEN, "open", None, CoverState.OPENING),
        (DYNAMIC_GATE, CoverService.OPEN, "open", None, CoverState.OPENING),
        (RTS_GATE_4T, CoverService.OPEN, "cycle", None, CoverState.OPENING),
        (RTS_GARAGE_DOOR_4T, CoverService.OPEN, "cycle", None, CoverState.OPENING),
        (CYCLIC_GARAGE_DOOR, CoverService.OPEN, "cycle", None, CoverState.OPENING),
        (CYCLIC_SWINGING_GATE, CoverService.OPEN, "cycle", None, CoverState.OPENING),
        (SLIDING_DISCRETE_GATE, CoverService.OPEN, "open", None, CoverState.OPENING),
        (PARTIAL_GARAGE_DOOR, CoverService.OPEN, "open", None, CoverState.OPENING),
        (DYNAMIC_PERGOLA, CoverService.OPEN, "open", None, CoverState.OPENING),
        (
            PERGOLA_HORIZONTAL_AWNING,
            CoverService.OPEN,
            "deploy",
            None,
            CoverState.OPENING,
        ),
        (
            UP_DOWN_BIOCLIMATIC_PERGOLA,
            CoverService.OPEN,
            "open",
            None,
            CoverState.OPENING,
        ),
        (
            TILT_ONLY_VENETIAN_BLIND,
            CoverService.OPEN_TILT,
            "my",
            None,
            CoverState.OPENING,
        ),
        (UP_DOWN_VENETIAN_BLIND, CoverService.OPEN, "open", None, CoverState.OPENING),
        (UP_DOWN_SHEER_SCREEN, CoverService.OPEN, "open", None, CoverState.OPENING),
        (RTS_GENERIC, CoverService.OPEN, "up", None, CoverState.OPENING),
        (
            DYNAMIC_VENETIAN_BLIND,
            CoverService.OPEN,
            "open",
            None,
            CoverState.OPENING,
        ),
        (SHUTTER, CoverService.CLOSE, "close", None, CoverState.CLOSING),
        (AWNING, CoverService.CLOSE, "undeploy", None, CoverState.CLOSING),
        (GARAGE, CoverService.CLOSE, "close", None, CoverState.CLOSING),
        (DISCRETE_GARAGE_DOOR, CoverService.CLOSE, "close", None, CoverState.CLOSING),
        (DYNAMIC_GARAGE_DOOR, CoverService.CLOSE, "close", None, CoverState.CLOSING),
        (
            DYNAMIC_GARAGE_DOOR_OGP,
            CoverService.CLOSE,
            "close",
            None,
            CoverState.CLOSING,
        ),
        (DYNAMIC_GATE, CoverService.CLOSE, "close", None, CoverState.CLOSING),
        # Cycle command is used for both open and close; device reports OPENING
        # since the RTS protocol has no directional feedback.
        (RTS_GATE_4T, CoverService.CLOSE, "cycle", None, CoverState.OPENING),
        (RTS_GARAGE_DOOR_4T, CoverService.CLOSE, "cycle", None, CoverState.OPENING),
        (CYCLIC_GARAGE_DOOR, CoverService.CLOSE, "cycle", None, CoverState.OPENING),
        (CYCLIC_SWINGING_GATE, CoverService.CLOSE, "cycle", None, CoverState.OPENING),
        (SLIDING_DISCRETE_GATE, CoverService.CLOSE, "close", None, CoverState.CLOSING),
        (PARTIAL_GARAGE_DOOR, CoverService.CLOSE, "close", None, CoverState.CLOSING),
        (DYNAMIC_PERGOLA, CoverService.CLOSE, "close", None, CoverState.CLOSING),
        (
            PERGOLA_HORIZONTAL_AWNING,
            CoverService.CLOSE,
            "undeploy",
            None,
            CoverState.CLOSING,
        ),
        (
            UP_DOWN_BIOCLIMATIC_PERGOLA,
            CoverService.CLOSE,
            "close",
            None,
            CoverState.CLOSING,
        ),
        (
            TILT_ONLY_VENETIAN_BLIND,
            CoverService.CLOSE_TILT,
            "close",
            None,
            CoverState.CLOSING,
        ),
        (
            UP_DOWN_VENETIAN_BLIND,
            CoverService.CLOSE,
            "close",
            None,
            CoverState.CLOSING,
        ),
        (UP_DOWN_SHEER_SCREEN, CoverService.CLOSE, "close", None, CoverState.CLOSING),
        (RTS_GENERIC, CoverService.CLOSE, "down", None, CoverState.CLOSING),
        (
            DYNAMIC_VENETIAN_BLIND,
            CoverService.CLOSE,
            "close",
            None,
            CoverState.CLOSING,
        ),
        (SHUTTER, CoverService.STOP, "stop", None, CoverState.CLOSED),
        (AWNING, CoverService.STOP, "stop", None, CoverState.CLOSED),
        (GARAGE, CoverService.STOP, "stop", None, CoverState.CLOSED),
        (DISCRETE_GARAGE_DOOR, CoverService.STOP, "stop", None, CoverState.CLOSED),
        (DYNAMIC_GARAGE_DOOR, CoverService.STOP, "stop", None, CoverState.CLOSED),
        (DYNAMIC_GARAGE_DOOR_OGP, CoverService.STOP, "stop", None, CoverState.CLOSED),
        (DYNAMIC_GATE, CoverService.STOP, "stop", None, CoverState.OPEN),
        (SLIDING_DISCRETE_GATE, CoverService.STOP, "stop", None, CoverState.CLOSED),
        (PARTIAL_GARAGE_DOOR, CoverService.STOP, "stop", None, CoverState.CLOSED),
        (DYNAMIC_PERGOLA, CoverService.STOP, "stop", None, CoverState.CLOSED),
        (
            PERGOLA_HORIZONTAL_AWNING,
            CoverService.STOP,
            "stop",
            None,
            CoverState.OPEN,
        ),
        (
            UP_DOWN_BIOCLIMATIC_PERGOLA,
            CoverService.STOP,
            "stop",
            None,
            STATE_UNKNOWN,
        ),
        (
            TILT_ONLY_VENETIAN_BLIND,
            CoverService.STOP_TILT,
            "stop",
            None,
            STATE_UNKNOWN,
        ),
        (
            DYNAMIC_VENETIAN_BLIND,
            CoverService.STOP,
            "stop",
            None,
            CoverState.CLOSED,
        ),
        (UP_DOWN_VENETIAN_BLIND, CoverService.STOP, "stop", None, STATE_UNKNOWN),
        (UP_DOWN_SHEER_SCREEN, CoverService.STOP, "stop", None, STATE_UNKNOWN),
        (RTS_GENERIC, CoverService.STOP, "stop", None, STATE_UNKNOWN),
        (
            UP_DOWN_VENETIAN_BLIND,
            CoverService.OPEN_TILT,
            "tiltPositive",
            [5],
            CoverState.OPENING,
        ),
        (
            UP_DOWN_VENETIAN_BLIND,
            CoverService.CLOSE_TILT,
            "tiltNegative",
            [5],
            CoverState.CLOSING,
        ),
        (
            UP_DOWN_VENETIAN_BLIND,
            CoverService.STOP_TILT,
            "stop",
            None,
            STATE_UNKNOWN,
        ),
        (
            UP_DOWN_SHEER_SCREEN,
            CoverService.OPEN_TILT,
            "tiltPositive",
            [5],
            CoverState.OPENING,
        ),
        (
            UP_DOWN_SHEER_SCREEN,
            CoverService.CLOSE_TILT,
            "tiltNegative",
            [5],
            CoverState.CLOSING,
        ),
        (
            UP_DOWN_SHEER_SCREEN,
            CoverService.STOP_TILT,
            "stop",
            None,
            STATE_UNKNOWN,
        ),
        (
            POSITIONABLE_SCREEN_UNO,
            CoverService.OPEN,
            "open",
            None,
            CoverState.OPENING,
        ),
        (
            POSITIONABLE_SCREEN_UNO,
            CoverService.CLOSE,
            "close",
            None,
            CoverState.CLOSING,
        ),
        (POSITIONABLE_SCREEN_UNO, CoverService.STOP, "stop", None, CoverState.OPEN),
    ],
    ids=[
        "open-roller-shutter",
        "open-awning",
        "open-garage-door",
        "open-discrete-garage-door",
        "open-dynamic-garage-door",
        "open-dynamic-garage-door-ogp",
        "open-dynamic-gate",
        "open-rts-gate-4t",
        "open-rts-garage-door-4t",
        "open-cyclic-garage-door",
        "open-cyclic-swinging-gate",
        "open-sliding-discrete-gate",
        "open-partial-garage-door",
        "open-dynamic-pergola",
        "open-pergola-horizontal-awning",
        "open-up-down-bioclimatic-pergola",
        "open-tilt-only-venetian-blind",
        "open-venetian-blind-rts",
        "open-sheer-screen-rts",
        "open-rts-generic",
        "open-dynamic-venetian-blind",
        "close-roller-shutter",
        "close-awning",
        "close-garage-door",
        "close-discrete-garage-door",
        "close-dynamic-garage-door",
        "close-dynamic-garage-door-ogp",
        "close-dynamic-gate",
        "close-rts-gate-4t",
        "close-rts-garage-door-4t",
        "close-cyclic-garage-door",
        "close-cyclic-swinging-gate",
        "close-sliding-discrete-gate",
        "close-partial-garage-door",
        "close-dynamic-pergola",
        "close-pergola-horizontal-awning",
        "close-up-down-bioclimatic-pergola",
        "close-tilt-only-venetian-blind",
        "close-venetian-blind-rts",
        "close-sheer-screen-rts",
        "close-rts-generic",
        "close-dynamic-venetian-blind",
        "stop-roller-shutter",
        "stop-awning",
        "stop-garage-door",
        "stop-discrete-garage-door",
        "stop-dynamic-garage-door",
        "stop-dynamic-garage-door-ogp",
        "stop-dynamic-gate",
        "stop-sliding-discrete-gate",
        "stop-partial-garage-door",
        "stop-dynamic-pergola",
        "stop-pergola-horizontal-awning",
        "stop-up-down-bioclimatic-pergola",
        "stop-tilt-only-venetian-blind",
        "stop-dynamic-venetian-blind",
        "stop-venetian-blind-rts",
        "stop-sheer-screen-rts",
        "stop-rts-generic",
        "open-tilt-venetian-blind-rts",
        "close-tilt-venetian-blind-rts",
        "stop-tilt-venetian-blind-rts",
        "open-tilt-sheer-screen-rts",
        "close-tilt-sheer-screen-rts",
        "stop-tilt-sheer-screen-rts",
        "open-positionable-screen-uno",
        "close-positionable-screen-uno",
        "stop-positionable-screen-uno",
    ],
)
async def test_cover_service_actions(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    device: FixtureDevice,
    service: str,
    command_name: str,
    parameters: list[Any] | None,
    expected_state: CoverState | str,
) -> None:
    """Test open, close, and stop cover and tilt services."""
    await setup_overkiz_integration(fixture=device.fixture)

    await hass.services.async_call(
        COVER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: device.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert hass.states.get(device.entity_id).state == expected_state

    assert_command_call(
        mock_client,
        device_url=device.device_url,
        command_name=command_name,
        parameters=parameters,
    )


async def test_merged_action_groups_keep_per_device_tracking(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that covers sharing a merged execution each keep their movement state.

    The action queue can merge concurrent action groups into one execution and
    return the same exec_id to every caller. Both covers must therefore report
    OPENING, and both must clear once that execution completes.
    """
    await setup_overkiz_integration(fixture=SHUTTER.fixture)

    # Both action groups merge into one execution sharing a single exec_id.
    mock_client.execute_action_group.side_effect = None
    mock_client.execute_action_group.return_value = "merged-exec"

    for device in (SHUTTER, GARAGE):
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: device.entity_id},
            blocking=True,
        )
    await hass.async_block_till_done()

    assert hass.states.get(SHUTTER.entity_id).state == CoverState.OPENING
    assert hass.states.get(GARAGE.entity_id).state == CoverState.OPENING

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            execution_state_changed_event(
                exec_id="merged-exec",
                new_state=ExecutionState.COMPLETED,
                old_state=ExecutionState.IN_PROGRESS,
            )
        ],
    )

    assert hass.states.get(SHUTTER.entity_id).state == CoverState.CLOSED
    assert hass.states.get(GARAGE.entity_id).state == CoverState.CLOSED


@pytest.mark.parametrize(
    ("command_name", "expected_state"),
    [
        pytest.param("open", CoverState.OPENING, id="open"),
        pytest.param("close", CoverState.CLOSING, id="close"),
    ],
)
async def test_external_execution_tracks_movement(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    command_name: str,
    expected_state: CoverState,
) -> None:
    """Test that an execution started outside Home Assistant reports movement."""
    await setup_overkiz_integration(fixture=SHUTTER.fixture)
    assert hass.states.get(SHUTTER.entity_id).state == CoverState.CLOSED

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            execution_registered_event(
                exec_id="app-exec",
                device_url=SHUTTER.device_url,
                command_name=command_name,
                label="Shutter - TaHoma PC",
                source="mobile:pc",
            )
        ],
    )

    assert hass.states.get(SHUTTER.entity_id).state == expected_state

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            execution_state_changed_event(
                exec_id="app-exec",
                new_state=ExecutionState.COMPLETED,
                old_state=ExecutionState.IN_PROGRESS,
            )
        ],
    )

    assert hass.states.get(SHUTTER.entity_id).state == CoverState.CLOSED


async def _async_call_and_complete(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_client: MockOverkizClient,
    device: FixtureDevice,
    service: str,
) -> None:
    """Call a cover service and complete the execution it started.

    Setups where every device lacks state feedback refresh with the long
    interval of stateless setups.
    """
    mock_client.execute_action_group.side_effect = None
    mock_client.execute_action_group.return_value = "exec"

    await hass.services.async_call(
        COVER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: device.entity_id},
        blocking=True,
    )
    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            execution_state_changed_event(
                exec_id="exec",
                new_state=ExecutionState.COMPLETED,
                old_state=ExecutionState.IN_PROGRESS,
            )
        ],
        update_interval=UPDATE_INTERVAL_ALL_ASSUMED_STATE,
    )


@pytest.mark.parametrize(
    ("device", "service", "stop_service", "expected_state"),
    [
        pytest.param(
            TILT_ONLY_VENETIAN_BLIND,
            CoverService.OPEN_TILT,
            CoverService.STOP_TILT,
            CoverState.OPEN,
            id="open-tilt",
        ),
        pytest.param(
            TILT_ONLY_VENETIAN_BLIND,
            CoverService.CLOSE_TILT,
            CoverService.STOP_TILT,
            CoverState.CLOSED,
            id="close-tilt",
        ),
        pytest.param(
            UP_DOWN_VENETIAN_BLIND,
            CoverService.OPEN,
            CoverService.STOP,
            CoverState.OPEN,
            id="open",
        ),
        pytest.param(
            UP_DOWN_VENETIAN_BLIND,
            CoverService.CLOSE,
            CoverService.STOP,
            CoverState.CLOSED,
            id="close",
        ),
    ],
)
async def test_assumed_state_follows_last_command(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    device: FixtureDevice,
    service: str,
    stop_service: str,
    expected_state: CoverState,
) -> None:
    """Test that a cover without state feedback assumes its last full movement."""
    await setup_overkiz_integration(fixture=device.fixture)
    assert hass.states.get(device.entity_id).state == STATE_UNKNOWN

    await _async_call_and_complete(hass, freezer, mock_client, device, service)
    assert hass.states.get(device.entity_id).state == expected_state

    # Stopping doesn't tell where the cover ended up, so the assumed state stays
    await _async_call_and_complete(hass, freezer, mock_client, device, stop_service)
    assert hass.states.get(device.entity_id).state == expected_state


@pytest.mark.parametrize(
    ("device", "service"),
    [
        pytest.param(UP_DOWN_VENETIAN_BLIND, CoverService.OPEN_TILT, id="tilt-step"),
        pytest.param(RTS_GATE_4T, CoverService.OPEN, id="cycle"),
    ],
)
async def test_no_assumed_state_without_known_end_state(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    device: FixtureDevice,
    service: str,
) -> None:
    """Test that tilt steps and toggles don't change the assumed state."""
    await setup_overkiz_integration(fixture=device.fixture)

    await _async_call_and_complete(hass, freezer, mock_client, device, service)
    assert hass.states.get(device.entity_id).state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("command_name", "expected_state"),
    [
        pytest.param("my", CoverState.OPEN, id="my"),
        pytest.param("close", CoverState.CLOSED, id="close"),
        pytest.param("tiltPositive", STATE_UNKNOWN, id="tilt-step"),
    ],
)
async def test_assumed_state_follows_other_executions(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    command_name: str,
    expected_state: CoverState | str,
) -> None:
    """Test that the assumed state follows commands not sent by the cover.

    For example the my position button or the vendor app.
    """
    await setup_overkiz_integration(fixture=TILT_ONLY_VENETIAN_BLIND.fixture)

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            execution_registered_event(
                exec_id="app-exec",
                device_url=TILT_ONLY_VENETIAN_BLIND.device_url,
                command_name=command_name,
                label="Jaloezie - TaHoma",
                source="mobile:app",
            )
        ],
        [
            execution_state_changed_event(
                exec_id="app-exec",
                new_state=ExecutionState.COMPLETED,
                old_state=ExecutionState.IN_PROGRESS,
            )
        ],
        update_interval=UPDATE_INTERVAL_ALL_ASSUMED_STATE,
    )
    await async_deliver_events(
        hass, freezer, mock_client, update_interval=UPDATE_INTERVAL_ALL_ASSUMED_STATE
    )

    assert hass.states.get(TILT_ONLY_VENETIAN_BLIND.entity_id).state == expected_state


@pytest.mark.parametrize("restored_state", [CoverState.OPEN, CoverState.CLOSED])
async def test_assumed_state_restored(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    restored_state: CoverState,
) -> None:
    """Test that a cover without state feedback restores its assumed state."""
    mock_restore_cache(
        hass, [State(TILT_ONLY_VENETIAN_BLIND.entity_id, restored_state)]
    )

    await setup_overkiz_integration(fixture=TILT_ONLY_VENETIAN_BLIND.fixture)

    assert hass.states.get(TILT_ONLY_VENETIAN_BLIND.entity_id).state == restored_state


async def test_assumed_state_not_restored_with_state_feedback(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
) -> None:
    """Test that a cover with state feedback ignores a restored state."""
    mock_restore_cache(hass, [State(SHUTTER.entity_id, CoverState.OPEN)])

    await setup_overkiz_integration(fixture=SHUTTER.fixture)

    assert hass.states.get(SHUTTER.entity_id).state == CoverState.CLOSED


@pytest.mark.parametrize(
    "exception",
    [
        TimeoutError("Connection timeout to host"),
        ClientConnectorError(None, OSError()),
        ServerDisconnectedError(),
    ],
    ids=["timeout", "client-connector", "server-disconnected"],
)
async def test_cover_command_connection_error_raises(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    exception: Exception,
) -> None:
    """Test that connection failures while sending a command raise HomeAssistantError."""
    await setup_overkiz_integration(fixture=SHUTTER.fixture)

    mock_client.execute_action_group.side_effect = exception

    with pytest.raises(HomeAssistantError, match="Failed to connect"):
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.CLOSE,
            {TargetKey.ENTITY_ID: SHUTTER.entity_id},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("device", "entity_id", "command_name", "parameters", "position"),
    [
        (SHUTTER, SHUTTER.entity_id, "setClosure", [75], 25),
        (AWNING, AWNING.entity_id, "setDeployment", [80], 80),
        (DYNAMIC_PERGOLA, DYNAMIC_PERGOLA.entity_id, "setClosure", [60], 40),
        (
            PERGOLA_HORIZONTAL_AWNING,
            PERGOLA_HORIZONTAL_AWNING.entity_id,
            "setDeployment",
            [80],
            80,
        ),
        (
            DYNAMIC_VENETIAN_BLIND,
            DYNAMIC_VENETIAN_BLIND.entity_id,
            "setClosure",
            [75],
            25,
        ),
        (
            POSITIONABLE_SCREEN_UNO,
            POSITIONABLE_SCREEN_UNO.entity_id,
            "setDeployment",
            [75],
            25,
        ),
    ],
    ids=[
        "roller-shutter",
        "awning",
        "dynamic-pergola",
        "pergola-horizontal-awning",
        "dynamic-venetian-blind",
        "positionable-screen-uno",
    ],
)
async def test_cover_set_position(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    device: FixtureDevice,
    entity_id: str,
    command_name: str,
    parameters: list[Any],
    position: int,
) -> None:
    """Test cover position services and mapping."""
    await setup_overkiz_integration(fixture=device.fixture)

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {TargetKey.ENTITY_ID: entity_id, CoverServiceArgument.POSITION: position},
        blocking=True,
    )

    assert_command_call(
        mock_client,
        device_url=device.device_url,
        command_name=command_name,
        parameters=parameters,
    )


@pytest.mark.parametrize(
    ("device", "command_name", "parameters", "tilt_position"),
    [
        (PERGOLA, "setOrientation", [60], 40),
        (DYNAMIC_PERGOLA_TILT_ONLY, "setOrientation", [60], 40),
    ],
    ids=[
        "bioclimatic-pergola",
        "dynamic-pergola-tilt-only",
    ],
)
async def test_cover_set_tilt_position(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    device: FixtureDevice,
    command_name: str,
    parameters: list[Any],
    tilt_position: int,
) -> None:
    """Test cover tilt position services and mapping."""
    await setup_overkiz_integration(fixture=device.fixture)

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_TILT_POSITION,
        {
            TargetKey.ENTITY_ID: device.entity_id,
            CoverServiceArgument.TILT_POSITION: tilt_position,
        },
        blocking=True,
    )

    assert_command_call(
        mock_client,
        device_url=device.device_url,
        command_name=command_name,
        parameters=parameters,
    )


async def test_is_closed_falls_back_to_position(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test is_closed derives from position when OpenClosedState is absent."""
    await setup_overkiz_integration(fixture=POSITIONABLE_VENETIAN_BLIND.fixture)

    state = hass.states.get(POSITIONABLE_VENETIAN_BLIND.entity_id)
    assert state.state == CoverState.CLOSED
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=POSITIONABLE_VENETIAN_BLIND.device_url,
                device_states=[
                    {
                        "name": OverkizState.CORE_CLOSURE.value,
                        "type": 1,
                        "value": 50,
                    },
                ],
            )
        ],
    )

    state = hass.states.get(POSITIONABLE_VENETIAN_BLIND.entity_id)
    assert state.state == CoverState.OPEN
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 50


async def test_cover_tilt_services(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test tilt services for a pergola from a full user setup."""
    await setup_overkiz_integration(fixture=PERGOLA.fixture)

    state = hass.states.get(PERGOLA.entity_id)
    assert state
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 0
    assert CoverEntityStateAttribute.CURRENT_POSITION not in state.attributes
    assert state.attributes["supported_features"] == (
        CoverEntityFeature.OPEN_TILT
        | CoverEntityFeature.CLOSE_TILT
        | CoverEntityFeature.STOP_TILT
        | CoverEntityFeature.SET_TILT_POSITION
    )

    mock_client.execute_action_group.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN_TILT,
        {TargetKey.ENTITY_ID: PERGOLA.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert_command_call(
        mock_client,
        device_url=PERGOLA.device_url,
        command_name="setOrientation",
        parameters=[40],
    )

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            execution_state_changed_event(
                exec_id="exec-1",
                new_state=ExecutionState.COMPLETED,
                old_state=ExecutionState.IN_PROGRESS,
            )
        ],
    )
    assert hass.states.get(PERGOLA.entity_id).state == CoverState.CLOSED

    mock_client.execute_action_group.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE_TILT,
        {TargetKey.ENTITY_ID: PERGOLA.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(PERGOLA.entity_id).state == CoverState.CLOSING
    assert_command_call(
        mock_client,
        device_url=PERGOLA.device_url,
        command_name="closeSlats",
    )

    mock_client.execute_action_group.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP_TILT,
        {TargetKey.ENTITY_ID: PERGOLA.entity_id},
        blocking=True,
    )
    assert_command_call(
        mock_client,
        device_url=PERGOLA.device_url,
        command_name="stop",
    )

    mock_client.execute_action_group.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_TILT_POSITION,
        {
            TargetKey.ENTITY_ID: PERGOLA.entity_id,
            CoverServiceArgument.TILT_POSITION: 40,
        },
        blocking=True,
    )
    assert_command_call(
        mock_client,
        device_url=PERGOLA.device_url,
        command_name="setOrientation",
        parameters=[60],
    )


async def test_cover_state_updates(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test cover state updates via events and execution tracking."""
    await setup_overkiz_integration(fixture=SHUTTER.fixture)

    assert (
        hass.states.get(SHUTTER.entity_id).attributes[
            CoverEntityStateAttribute.CURRENT_POSITION
        ]
        == 0
    )

    # Position update via device state change event
    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=SHUTTER.device_url,
                device_states=[
                    {
                        "name": OverkizState.CORE_CLOSURE.value,
                        "type": 1,
                        "value": 0,
                    },
                    {
                        "name": OverkizState.CORE_TARGET_CLOSURE.value,
                        "type": 1,
                        "value": 0,
                    },
                    {
                        "name": OverkizState.CORE_MOVING.value,
                        "type": 6,
                        "value": False,
                    },
                    {
                        "name": OverkizState.CORE_OPEN_CLOSED.value,
                        "type": 3,
                        "value": OverkizCommandParam.OPEN.value,
                    },
                ],
            )
        ],
    )

    state = hass.states.get(SHUTTER.entity_id)
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 100
    assert state.state == CoverState.OPEN

    # Position update to closed
    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=SHUTTER.device_url,
                device_states=[
                    {
                        "name": OverkizState.CORE_CLOSURE.value,
                        "type": 1,
                        "value": 100,
                    },
                    {
                        "name": OverkizState.CORE_TARGET_CLOSURE.value,
                        "type": 1,
                        "value": 100,
                    },
                    {
                        "name": OverkizState.CORE_MOVING.value,
                        "type": 6,
                        "value": False,
                    },
                    {
                        "name": OverkizState.CORE_OPEN_CLOSED.value,
                        "type": 3,
                        "value": OverkizCommandParam.CLOSED.value,
                    },
                ],
            )
        ],
    )

    state = hass.states.get(SHUTTER.entity_id)
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0
    assert state.state == CoverState.CLOSED

    # Execution tracking: state stays OPENING until execution completes
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: SHUTTER.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(SHUTTER.entity_id).state == CoverState.OPENING

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=SHUTTER.device_url,
                device_states=[
                    {
                        "name": OverkizState.CORE_CLOSURE.value,
                        "type": 1,
                        "value": 0,
                    },
                    {
                        "name": OverkizState.CORE_TARGET_CLOSURE.value,
                        "type": 1,
                        "value": 0,
                    },
                    {
                        "name": OverkizState.CORE_MOVING.value,
                        "type": 6,
                        "value": False,
                    },
                    {
                        "name": OverkizState.CORE_OPEN_CLOSED.value,
                        "type": 3,
                        "value": OverkizCommandParam.OPEN.value,
                    },
                ],
            )
        ],
    )
    assert hass.states.get(SHUTTER.entity_id).state == CoverState.OPENING

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            execution_state_changed_event(
                exec_id="exec-1",
                new_state=ExecutionState.COMPLETED,
                old_state=ExecutionState.IN_PROGRESS,
            )
        ],
    )
    assert hass.states.get(SHUTTER.entity_id).state == CoverState.OPEN

    # Unavailability propagates to entity state
    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [device_unavailable_event(device_url=SHUTTER.device_url)],
    )
    assert hass.states.get(SHUTTER.entity_id).state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("device_states", "expected_state"),
    [
        (
            [
                {"name": OverkizState.CORE_MOVING.value, "type": 6, "value": True},
                {"name": OverkizState.CORE_CLOSURE.value, "type": 1, "value": 75},
                {
                    "name": OverkizState.CORE_TARGET_CLOSURE.value,
                    "type": 1,
                    "value": 20,
                },
            ],
            CoverState.OPENING,
        ),
        (
            [
                {"name": OverkizState.CORE_MOVING.value, "type": 6, "value": True},
                {"name": OverkizState.CORE_CLOSURE.value, "type": 1, "value": 20},
                {
                    "name": OverkizState.CORE_TARGET_CLOSURE.value,
                    "type": 1,
                    "value": 75,
                },
            ],
            CoverState.CLOSING,
        ),
    ],
    ids=["opening", "closing"],
)
async def test_vertical_cover_moving_direction(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    device_states: list[dict[str, Any]],
    expected_state: CoverState,
) -> None:
    """Test moving direction detection for vertical covers."""
    await setup_overkiz_integration(fixture=SHUTTER.fixture)

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=SHUTTER.device_url,
                device_states=device_states,
            )
        ],
    )

    assert hass.states.get(SHUTTER.entity_id).state == expected_state


@pytest.mark.parametrize(
    ("device_states", "expected_state"),
    [
        (
            [
                {"name": OverkizState.CORE_MOVING.value, "type": 6, "value": True},
                {
                    "name": OverkizState.CORE_DEPLOYMENT.value,
                    "type": 1,
                    "value": 20,
                },
                {
                    "name": OverkizState.CORE_TARGET_CLOSURE.value,
                    "type": 1,
                    "value": 80,
                },
            ],
            CoverState.OPENING,
        ),
        (
            [
                {"name": OverkizState.CORE_MOVING.value, "type": 6, "value": True},
                {
                    "name": OverkizState.CORE_DEPLOYMENT.value,
                    "type": 1,
                    "value": 80,
                },
                {
                    "name": OverkizState.CORE_TARGET_CLOSURE.value,
                    "type": 1,
                    "value": 20,
                },
            ],
            CoverState.CLOSING,
        ),
    ],
    ids=["opening", "closing"],
)
async def test_awning_moving_direction(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    device_states: list[dict[str, Any]],
    expected_state: CoverState,
) -> None:
    """Test moving direction detection for awnings."""
    await setup_overkiz_integration(fixture=AWNING.fixture)

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=AWNING.device_url,
                device_states=device_states,
            )
        ],
    )

    assert hass.states.get(AWNING.entity_id).state == expected_state


async def test_awning_direct_position_mapping(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test awning deployment uses direct mapping while vertical covers invert."""
    await setup_overkiz_integration(fixture=AWNING.fixture)

    assert (
        hass.states.get(AWNING.entity_id).attributes[
            CoverEntityStateAttribute.CURRENT_POSITION
        ]
        == 0
    )

    mock_client.execute_action_group.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {TargetKey.ENTITY_ID: AWNING.entity_id, CoverServiceArgument.POSITION: 35},
        blocking=True,
    )
    assert_command_call(
        mock_client,
        device_url=AWNING.device_url,
        command_name="setDeployment",
        parameters=[35],
    )

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=AWNING.device_url,
                device_states=[
                    {
                        "name": OverkizState.CORE_DEPLOYMENT.value,
                        "type": 1,
                        "value": 100,
                    }
                ],
            )
        ],
    )
    assert (
        hass.states.get(AWNING.entity_id).attributes[
            CoverEntityStateAttribute.CURRENT_POSITION
        ]
        == 100
    )


async def test_moving_offset_missing_closure_states(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test is_opening/is_closing None when states missing."""
    await setup_overkiz_integration(fixture=PERGOLA.fixture)

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=PERGOLA.device_url,
                device_states=[
                    {
                        "name": OverkizState.CORE_MOVING.value,
                        "type": 6,
                        "value": True,
                    },
                ],
            )
        ],
    )

    state = hass.states.get(PERGOLA.entity_id)
    assert state.state == CoverState.CLOSED


async def test_moving_offset_none_values(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that is_opening/is_closing return None when closure value_as_int is None."""
    await setup_overkiz_integration(fixture=SHUTTER.fixture)

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=SHUTTER.device_url,
                device_states=[
                    {
                        "name": OverkizState.CORE_MOVING.value,
                        "type": 6,
                        "value": True,
                    },
                    {
                        "name": OverkizState.CORE_CLOSURE.value,
                        "type": 1,
                        "value": None,
                    },
                    {
                        "name": OverkizState.CORE_TARGET_CLOSURE.value,
                        "type": 1,
                        "value": 50,
                    },
                    {
                        "name": OverkizState.CORE_OPEN_CLOSED.value,
                        "type": 3,
                        "value": OverkizCommandParam.OPEN.value,
                    },
                ],
            )
        ],
    )

    state = hass.states.get(SHUTTER.entity_id)
    assert state.state == CoverState.OPEN


async def test_tilt_position_none_value(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that tilt position returns None when value_as_int is None."""
    await setup_overkiz_integration(fixture=PERGOLA.fixture)

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=PERGOLA.device_url,
                device_states=[
                    {
                        "name": OverkizState.CORE_SLATE_ORIENTATION.value,
                        "type": 1,
                        "value": None,
                    },
                ],
            )
        ],
    )

    state = hass.states.get(PERGOLA.entity_id)
    assert CoverEntityStateAttribute.CURRENT_TILT_POSITION not in state.attributes


@pytest.mark.parametrize(
    ("service", "service_data", "command_name", "parameters"),
    [
        pytest.param(
            CoverService.OPEN,
            {CoverServiceArgument.SPEED: "slow"},
            "setClosureAndLinearSpeed",
            [0, OverkizCommandParam.LOWSPEED],
            id="open-slow",
        ),
        pytest.param(
            CoverService.CLOSE,
            {CoverServiceArgument.SPEED: "slow"},
            "setClosureAndLinearSpeed",
            [100, OverkizCommandParam.LOWSPEED],
            id="close-slow",
        ),
        pytest.param(
            CoverService.SET_POSITION,
            {CoverServiceArgument.POSITION: 35, CoverServiceArgument.SPEED: "slow"},
            "setClosureAndLinearSpeed",
            [65, OverkizCommandParam.LOWSPEED],
            id="set-position-slow",
        ),
        pytest.param(
            CoverService.OPEN,
            {CoverServiceArgument.SPEED: "fast"},
            "open",
            None,
            id="open-fast",
        ),
        pytest.param(
            CoverService.CLOSE,
            {CoverServiceArgument.SPEED: "fast"},
            "close",
            None,
            id="close-fast",
        ),
        pytest.param(
            CoverService.SET_POSITION,
            {CoverServiceArgument.POSITION: 35, CoverServiceArgument.SPEED: "fast"},
            "setClosure",
            [65],
            id="set-position-fast",
        ),
        # An unsupported speed is dropped, so the cover opens at its default speed
        pytest.param(
            CoverService.OPEN,
            {CoverServiceArgument.SPEED: "medium"},
            "open",
            None,
            id="open-unsupported",
        ),
    ],
)
async def test_cover_speed(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    service: str,
    service_data: dict[str, Any],
    command_name: str,
    parameters: list[Any] | None,
) -> None:
    """Test the speed option maps to the matching Overkiz command."""
    await setup_overkiz_integration(fixture=LOW_SPEED.fixture)

    await hass.services.async_call(
        COVER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: LOW_SPEED.entity_id, **service_data},
        blocking=True,
    )

    assert_command_call(
        mock_client,
        device_url=LOW_SPEED.device_url,
        command_name=command_name,
        parameters=parameters,
    )


async def test_cover_speed_supported(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test only the main cover advertises the speed option."""
    entity_registry.async_get_or_create(
        COVER_DOMAIN,
        DOMAIN,
        f"{LOW_SPEED.device_url}_low_speed",
        config_entry=mock_config_entry,
        suggested_object_id="maple_residence_nursery_shutter_low_speed",
    )
    await setup_overkiz_integration(fixture=LOW_SPEED.fixture)

    state = hass.states.get(LOW_SPEED.entity_id)
    assert (
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & CoverEntityFeature.SPEED
    )
    assert state.attributes["supported_speeds"] == ["fast", "slow"]

    state = hass.states.get(DEPRECATED_LOW_SPEED_ENTITY_ID)
    assert (
        not state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & CoverEntityFeature.SPEED
    )
    assert "supported_speeds" not in state.attributes


async def test_low_speed_cover_not_created_for_new_installations(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the deprecated low speed cover is not created without a registry entry."""
    await setup_overkiz_integration(fixture=LOW_SPEED.fixture)

    assert entity_registry.async_get(DEPRECATED_LOW_SPEED_ENTITY_ID) is None
    assert issue_registry.async_get_issue(DOMAIN, DEPRECATED_LOW_SPEED_ISSUE_ID) is None


@pytest.mark.parametrize(
    ("disabled_by", "entity_kept"),
    [
        pytest.param(None, True, id="enabled"),
        pytest.param(er.RegistryEntryDisabler.USER, False, id="disabled"),
    ],
)
async def test_deprecated_low_speed_cover(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    disabled_by: er.RegistryEntryDisabler | None,
    entity_kept: bool,
) -> None:
    """Test the deprecated low speed cover is kept with an issue until disabled."""
    entity_registry.async_get_or_create(
        COVER_DOMAIN,
        DOMAIN,
        f"{LOW_SPEED.device_url}_low_speed",
        config_entry=mock_config_entry,
        suggested_object_id="maple_residence_nursery_shutter_low_speed",
        disabled_by=disabled_by,
    )

    await setup_overkiz_integration(fixture=LOW_SPEED.fixture)

    assert (
        entity_registry.async_get(DEPRECATED_LOW_SPEED_ENTITY_ID) is not None
    ) is entity_kept
    assert (
        issue_registry.async_get_issue(DOMAIN, DEPRECATED_LOW_SPEED_ISSUE_ID)
        is not None
    ) is entity_kept


@pytest.mark.parametrize(
    "disabled_by",
    [
        pytest.param(None, id="enabled"),
        pytest.param(er.RegistryEntryDisabler.USER, id="disabled"),
    ],
)
async def test_deprecated_low_speed_cover_used(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    disabled_by: er.RegistryEntryDisabler | None,
) -> None:
    """Test the deprecated low speed cover is kept while automations or scripts use it."""
    entity_registry.async_get_or_create(
        COVER_DOMAIN,
        DOMAIN,
        f"{LOW_SPEED.device_url}_low_speed",
        config_entry=mock_config_entry,
        suggested_object_id="maple_residence_nursery_shutter_low_speed",
        disabled_by=disabled_by,
    )
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": [
                CLOSE_SLOWLY_AUTOMATION,
                # Without an ID, the automation can't be linked to the editor
                {
                    "alias": "Open shutter slowly",
                    "triggers": {"trigger": "event", "event_type": "test_event"},
                    "actions": {
                        "action": "cover.open_cover",
                        "target": {"entity_id": DEPRECATED_LOW_SPEED_ENTITY_ID},
                    },
                },
            ]
        },
    )
    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "stop_shutter": {
                    "alias": "Stop shutter",
                    "sequence": {
                        "action": "cover.stop_cover",
                        "target": {"entity_id": DEPRECATED_LOW_SPEED_ENTITY_ID},
                    },
                }
            }
        },
    )

    await setup_overkiz_integration(fixture=LOW_SPEED.fixture)

    assert entity_registry.async_get(DEPRECATED_LOW_SPEED_ENTITY_ID) is not None
    issue = issue_registry.async_get_issue(DOMAIN, DEPRECATED_LOW_SPEED_ISSUE_ID)
    assert issue is not None
    assert issue.config_entry_id == mock_config_entry.entry_id
    assert issue.translation_key == "deprecated_low_speed_cover_used"
    assert issue.translation_placeholders["items"] == (
        "- [Close shutter slowly](/config/automation/edit/close_shutter_slowly)\n"
        "- `automation.open_shutter_slowly`\n"
        "- [Stop shutter](/config/script/edit/stop_shutter)"
    )


async def test_deprecated_low_speed_cover_issue_removed_with_entry(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the issue is linked to the config entry and removed together with it."""
    entity_registry.async_get_or_create(
        COVER_DOMAIN,
        DOMAIN,
        f"{LOW_SPEED.device_url}_low_speed",
        config_entry=mock_config_entry,
        suggested_object_id="maple_residence_nursery_shutter_low_speed",
    )
    await setup_overkiz_integration(fixture=LOW_SPEED.fixture)

    issue = issue_registry.async_get_issue(DOMAIN, DEPRECATED_LOW_SPEED_ISSUE_ID)
    assert issue is not None
    assert issue.config_entry_id == mock_config_entry.entry_id

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, DEPRECATED_LOW_SPEED_ISSUE_ID) is None


@pytest.mark.parametrize(
    ("automations", "entity_kept"),
    [
        pytest.param([], False, id="unused"),
        pytest.param([CLOSE_SLOWLY_AUTOMATION], True, id="used"),
    ],
)
async def test_deprecated_low_speed_cover_checked_after_startup(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    automations: list[dict[str, Any]],
    entity_kept: bool,
) -> None:
    """Test usage of the low speed cover is only checked once startup has finished."""
    entity_registry.async_get_or_create(
        COVER_DOMAIN,
        DOMAIN,
        f"{LOW_SPEED.device_url}_low_speed",
        config_entry=mock_config_entry,
        suggested_object_id="maple_residence_nursery_shutter_low_speed",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    hass.set_state(CoreState.starting)

    await setup_overkiz_integration(fixture=LOW_SPEED.fixture)

    # Automations are only set up after Overkiz, so nothing is decided yet
    assert entity_registry.async_get(DEPRECATED_LOW_SPEED_ENTITY_ID) is not None
    assert issue_registry.async_get_issue(DOMAIN, DEPRECATED_LOW_SPEED_ISSUE_ID) is None

    assert await async_setup_component(hass, "automation", {"automation": automations})
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    assert (
        entity_registry.async_get(DEPRECATED_LOW_SPEED_ENTITY_ID) is not None
    ) is entity_kept
    assert (
        issue_registry.async_get_issue(DOMAIN, DEPRECATED_LOW_SPEED_ISSUE_ID)
        is not None
    ) is entity_kept


@pytest.mark.parametrize(
    ("service", "service_data", "parameters"),
    [
        pytest.param(
            CoverService.OPEN, {}, [0, OverkizCommandParam.LOWSPEED], id="open"
        ),
        pytest.param(
            CoverService.CLOSE, {}, [100, OverkizCommandParam.LOWSPEED], id="close"
        ),
        pytest.param(
            CoverService.SET_POSITION,
            {CoverServiceArgument.POSITION: 35},
            [65, OverkizCommandParam.LOWSPEED],
            id="set-position",
        ),
    ],
)
async def test_deprecated_low_speed_cover_commands(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    service: str,
    service_data: dict[str, Any],
    parameters: list[Any],
) -> None:
    """Test the deprecated low speed cover keeps sending low speed commands."""
    entity_registry.async_get_or_create(
        COVER_DOMAIN,
        DOMAIN,
        f"{LOW_SPEED.device_url}_low_speed",
        config_entry=mock_config_entry,
        suggested_object_id="maple_residence_nursery_shutter_low_speed",
    )
    await setup_overkiz_integration(fixture=LOW_SPEED.fixture)

    await hass.services.async_call(
        COVER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: DEPRECATED_LOW_SPEED_ENTITY_ID, **service_data},
        blocking=True,
    )

    assert_command_call(
        mock_client,
        device_url=LOW_SPEED.device_url,
        command_name="setClosureAndLinearSpeed",
        parameters=parameters,
    )


async def test_set_cover_position_and_tilt_service_is_registered(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
) -> None:
    """The overkiz.set_cover_position_and_tilt service must be registered."""
    await setup_overkiz_integration(fixture=DYNAMIC_EXTERIOR_VENETIAN_BLIND.fixture)

    assert hass.services.has_service("overkiz", "set_cover_position_and_tilt")


async def test_set_cover_position_and_tilt_executes_single_command(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
) -> None:
    """Position+tilt must be sent as one atomic setClosureAndOrientation call.

    Replaces two sequential set_cover_position + set_cover_tilt_position calls,
    which cause Somfy motors to stop mid-movement between commands.
    """
    await setup_overkiz_integration(fixture=DYNAMIC_EXTERIOR_VENETIAN_BLIND.fixture)

    await hass.services.async_call(
        DOMAIN,
        "set_cover_position_and_tilt",
        {
            TargetKey.ENTITY_ID: DYNAMIC_EXTERIOR_VENETIAN_BLIND.entity_id,
            OverkizServiceArgument.POSITION: 30,
            OverkizServiceArgument.TILT_POSITION: 80,
        },
        blocking=True,
    )

    # Home Assistant position 30 -> Overkiz closure 70 (inverted),
    # tilt 80 -> orientation 20 (inverted).
    assert_command_call(
        mock_client,
        device_url=DYNAMIC_EXTERIOR_VENETIAN_BLIND.device_url,
        command_name="setClosureAndOrientation",
        parameters=[70, 20],
    )


@pytest.mark.parametrize(
    ("position", "tilt_position", "expected_parameters"),
    [
        (0, 100, [100, 0]),
        (100, 0, [0, 100]),
        (50, 50, [50, 50]),
    ],
    ids=["closed-tilt-open", "open-tilt-closed", "midpoint"],
)
async def test_set_cover_position_and_tilt_inverts_boundaries(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    position: int,
    tilt_position: int,
    expected_parameters: list[int],
) -> None:
    """Boundary and midpoint values must invert consistently."""
    await setup_overkiz_integration(fixture=DYNAMIC_EXTERIOR_VENETIAN_BLIND.fixture)

    await hass.services.async_call(
        DOMAIN,
        "set_cover_position_and_tilt",
        {
            TargetKey.ENTITY_ID: DYNAMIC_EXTERIOR_VENETIAN_BLIND.entity_id,
            OverkizServiceArgument.POSITION: position,
            OverkizServiceArgument.TILT_POSITION: tilt_position,
        },
        blocking=True,
    )

    assert_command_call(
        mock_client,
        device_url=DYNAMIC_EXTERIOR_VENETIAN_BLIND.device_url,
        command_name="setClosureAndOrientation",
        parameters=expected_parameters,
    )


async def test_set_cover_position_and_tilt_unsupported_command_raises(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
) -> None:
    """Error raised when SET_CLOSURE_AND_ORIENTATION is missing.

    Defence-in-depth: even when a cover advertises both SET_POSITION and
    SET_TILT_POSITION (so it passes the ``required_features`` filter), the
    handler still checks the atomic command and aborts cleanly if it is
    missing.
    """
    # DYNAMIC_VENETIAN_BLIND supports setClosure and setOrientation (so it passes
    # the SET_POSITION | SET_TILT_POSITION required_features filter) but not the
    # atomic setClosureAndOrientation command, exactly the case this guard handles.
    await setup_overkiz_integration(fixture=DYNAMIC_VENETIAN_BLIND.fixture)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "set_cover_position_and_tilt",
            {
                TargetKey.ENTITY_ID: DYNAMIC_VENETIAN_BLIND.entity_id,
                OverkizServiceArgument.POSITION: 50,
                OverkizServiceArgument.TILT_POSITION: 50,
            },
            blocking=True,
        )

    assert mock_client.execute_action_group.await_count == 0


@pytest.mark.parametrize(
    ("device", "device_states", "expected_state", "expected_position"),
    [
        pytest.param(
            POSITIONABLE_SCREEN_UNO,
            {OverkizState.CORE_TARGET_CLOSURE: 0},
            CoverState.OPEN,
            100,
            id="screen-uno-open",
        ),
        pytest.param(
            POSITIONABLE_SCREEN_UNO,
            {OverkizState.CORE_TARGET_CLOSURE: 40},
            CoverState.OPEN,
            60,
            id="screen-uno-intermediate",
        ),
        pytest.param(
            POSITIONABLE_SCREEN_UNO,
            {OverkizState.CORE_TARGET_CLOSURE: 100},
            CoverState.CLOSED,
            0,
            id="screen-uno-closed",
        ),
        # TargetClosureState is both the position and the 124 fallback state
        pytest.param(
            POSITIONABLE_SCREEN_UNO,
            {OverkizState.CORE_TARGET_CLOSURE: 124},
            STATE_UNKNOWN,
            None,
            id="screen-uno-unknown",
        ),
        pytest.param(
            POSITIONABLE_ROLLER_SHUTTER_UNO,
            {OverkizState.CORE_CLOSURE: 124, OverkizState.CORE_TARGET_CLOSURE: 30},
            CoverState.OPEN,
            70,
            id="unknown-closure-falls-back-to-target-closure",
        ),
        pytest.param(
            POSITIONABLE_ROLLER_SHUTTER_UNO,
            {OverkizState.CORE_CLOSURE: 124, OverkizState.CORE_TARGET_CLOSURE: 124},
            STATE_UNKNOWN,
            None,
            id="unknown-closure-and-target-closure",
        ),
    ],
)
async def test_cover_position_from_closure_states(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    device: FixtureDevice,
    device_states: dict[OverkizState, int],
    expected_state: CoverState | str,
    expected_position: int | None,
) -> None:
    """Test position and state derived from (Target)ClosureState, including 124."""
    await setup_overkiz_integration(fixture=device.fixture)

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=device.device_url,
                device_states=[
                    {"name": name.value, "type": 1, "value": value}
                    for name, value in device_states.items()
                ],
            )
        ],
    )

    state = hass.states.get(device.entity_id)
    assert state.state == expected_state
    assert (
        state.attributes.get(CoverEntityStateAttribute.CURRENT_POSITION)
        == expected_position
    )


async def test_local_cover_flagged_unavailable_accepts_commands(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a cover flagged after a transient fault on the local API."""
    mock_client.server_config.api_type = APIType.LOCAL
    await setup_overkiz_integration(fixture=SHUTTER.fixture)

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=SHUTTER.device_url,
                device_states=[
                    {
                        "name": OverkizState.CORE_STATUS.value,
                        "type": 3,
                        "value": OverkizCommandParam.UNAVAILABLE.value,
                    }
                ],
            ),
            device_unavailable_event(device_url=SHUTTER.device_url),
        ],
    )
    assert hass.states.get(SHUTTER.entity_id).state != STATE_UNAVAILABLE

    await hass.services.async_call(
        COVER_DOMAIN,
        SERVICE_CLOSE_COVER,
        {ATTR_ENTITY_ID: SHUTTER.entity_id},
        blocking=True,
    )
    mock_client.execute_action_group.assert_called_once()


async def test_local_cover_unavailable_after_repeated_failures(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a flagged cover without retries is unavailable after failed commands."""
    mock_client.server_config.api_type = APIType.LOCAL
    await setup_overkiz_integration(fixture=GARAGE.fixture)

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=GARAGE.device_url,
                device_states=[
                    {
                        "name": OverkizState.CORE_STATUS.value,
                        "type": 3,
                        "value": OverkizCommandParam.UNAVAILABLE.value,
                    }
                ],
            ),
            device_unavailable_event(device_url=GARAGE.device_url),
        ],
    )

    # Cancelled commands don't count towards the limit
    failure_types = ["CMDCANCELLED"] * MAX_COMMAND_FAILURES
    failure_types += ["ACTUATORNOANSWER"] * MAX_COMMAND_FAILURES

    for attempt, failure_type in enumerate(failure_types, start=1):
        await hass.services.async_call(
            COVER_DOMAIN,
            SERVICE_CLOSE_COVER,
            {ATTR_ENTITY_ID: GARAGE.entity_id},
            blocking=True,
        )
        await async_deliver_events(
            hass,
            freezer,
            mock_client,
            [
                execution_state_changed_event(
                    exec_id=f"exec-{attempt}",
                    new_state=ExecutionState.FAILED,
                    old_state=ExecutionState.IN_PROGRESS,
                    failed_commands=[
                        {
                            "deviceUrl": GARAGE.device_url,
                            "failureType": failure_type,
                            "rank": 0,
                        }
                    ],
                )
            ],
        )
        state = hass.states.get(GARAGE.entity_id).state
        assert (state == STATE_UNAVAILABLE) is (attempt == len(failure_types))

    # Recovery resets the count, so the next fault is tolerated again
    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [device_available_event(device_url=GARAGE.device_url)],
    )
    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [device_unavailable_event(device_url=GARAGE.device_url)],
    )
    assert hass.states.get(GARAGE.entity_id).state != STATE_UNAVAILABLE


async def _async_close_local_shutter(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
) -> None:
    """Set up a shutter on the local API and close it."""
    mock_client.server_config.api_type = APIType.LOCAL
    await setup_overkiz_integration(fixture=SHUTTER.fixture)
    await hass.services.async_call(
        COVER_DOMAIN,
        SERVICE_CLOSE_COVER,
        {ATTR_ENTITY_ID: SHUTTER.entity_id},
        blocking=True,
    )


async def _async_close(hass: HomeAssistant) -> None:
    """Close the shutter."""
    await hass.services.async_call(
        COVER_DOMAIN,
        SERVICE_CLOSE_COVER,
        {ATTR_ENTITY_ID: SHUTTER.entity_id},
        blocking=True,
    )


async def _async_fail(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_client: MockOverkizClient,
    exec_id: str,
    failure_type: str = "ACTUATORNOANSWER",
) -> None:
    """Report an execution on the shutter as failed."""
    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            execution_state_changed_event(
                exec_id=exec_id,
                new_state=ExecutionState.FAILED,
                old_state=ExecutionState.IN_PROGRESS,
                failed_commands=[
                    {"deviceUrl": SHUTTER.device_url, "failureType": failure_type}
                ],
            )
        ],
        update_interval=timedelta(seconds=5),
    )


async def _async_wait(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: int
) -> None:
    """Let time pass."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_failed_command_is_retried(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a command is retried with back-off, then the cover is unavailable."""
    await _async_close_local_shutter(hass, setup_overkiz_integration, mock_client)
    send = mock_client.execute_action_group

    # Flag the cover, as TaHoma does when a command does not reach it
    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                device_url=SHUTTER.device_url,
                device_states=[
                    {
                        "name": OverkizState.CORE_STATUS.value,
                        "type": 3,
                        "value": OverkizCommandParam.UNAVAILABLE.value,
                    }
                ],
            ),
            device_unavailable_event(device_url=SHUTTER.device_url),
        ],
        update_interval=timedelta(seconds=5),
    )

    for attempt, delay in enumerate(COMMAND_RETRY_DELAYS, start=1):
        await _async_fail(hass, freezer, mock_client, f"exec-{attempt}")
        assert hass.states.get(SHUTTER.entity_id).state != STATE_UNAVAILABLE
        assert send.await_count == attempt
        await _async_wait(hass, freezer, int(delay * 1.2) + 1)
        assert send.await_count == attempt + 1
        assert send.await_args == send.await_args_list[0]

    await _async_fail(hass, freezer, mock_client, f"exec-{MAX_COMMAND_FAILURES}")
    await _async_wait(hass, freezer, 600)
    assert send.await_count == MAX_COMMAND_FAILURES
    assert hass.states.get(SHUTTER.entity_id).state == STATE_UNAVAILABLE


@pytest.mark.parametrize("spread", [0.8, 1.2])
async def test_retry_delay_is_spread(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    spread: float,
) -> None:
    """Test the wait before a retry is varied."""
    with patch(
        "homeassistant.components.overkiz.coordinator.random.uniform",
        return_value=spread,
    ):
        await _async_close_local_shutter(hass, setup_overkiz_integration, mock_client)
        await _async_fail(hass, freezer, mock_client, "exec-1")

    delay = COMMAND_RETRY_DELAYS[0] * spread
    await _async_wait(hass, freezer, int(delay) - 2)
    assert mock_client.execute_action_group.await_count == 1
    await _async_wait(hass, freezer, 4)
    assert mock_client.execute_action_group.await_count == 2


async def test_no_retry_after_timeout(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a command reported failed too late is not sent again."""
    await _async_close_local_shutter(hass, setup_overkiz_integration, mock_client)
    freezer.tick(timedelta(seconds=COMMAND_RETRY_TIMEOUT))
    await _async_fail(hass, freezer, mock_client, "exec-1")
    await _async_wait(hass, freezer, 600)
    assert mock_client.execute_action_group.await_count == 1


@pytest.mark.parametrize(
    ("interruption", "sent"),
    [
        ("new command", 2),
        ("external command", 1),
        ("moved", 1),
        ("rain lock", 1),
    ],
)
async def test_failed_command_is_not_retried(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    interruption: str,
    sent: int,
) -> None:
    """Test a replaced or declined command is not sent again."""
    await _async_close_local_shutter(hass, setup_overkiz_integration, mock_client)
    failure_type = (
        "PRIORITY_LOCK__RAIN" if interruption == "rain lock" else "ACTUATORNOANSWER"
    )
    with patch(
        "homeassistant.components.overkiz.coordinator.random.uniform",
        return_value=1.2,
    ):
        await _async_fail(hass, freezer, mock_client, "exec-1", failure_type)

    if interruption == "new command":
        await hass.services.async_call(
            COVER_DOMAIN,
            SERVICE_CLOSE_COVER,
            {ATTR_ENTITY_ID: SHUTTER.entity_id},
            blocking=True,
        )
    elif interruption == "external command":
        await async_deliver_events(
            hass,
            freezer,
            mock_client,
            [execution_registered_event("app", SHUTTER.device_url, "open")],
            update_interval=timedelta(seconds=2),
        )

    elif interruption == "moved":
        for position in (10, 60):
            await async_deliver_events(
                hass,
                freezer,
                mock_client,
                [
                    device_state_changed_event(
                        device_url=SHUTTER.device_url,
                        device_states=[
                            {
                                "name": OverkizState.CORE_CLOSURE.value,
                                "type": 1,
                                "value": position,
                            }
                        ],
                    )
                ],
                update_interval=timedelta(seconds=2),
            )

    await _async_wait(hass, freezer, 10)
    assert mock_client.execute_action_group.await_count == sent


async def test_new_command_gets_all_attempts(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test failures of earlier commands don't shorten a new one."""
    await _async_close_local_shutter(hass, setup_overkiz_integration, mock_client)
    send = mock_client.execute_action_group
    await _async_fail(hass, freezer, mock_client, "exec-1")

    await _async_close(hass)
    for attempt, delay in enumerate(COMMAND_RETRY_DELAYS, start=2):
        await _async_fail(hass, freezer, mock_client, f"exec-{attempt}")
        assert hass.states.get(SHUTTER.entity_id).state != STATE_UNAVAILABLE
        await _async_wait(hass, freezer, int(delay * 1.2) + 1)
        assert send.await_count == attempt + 1

    await _async_fail(hass, freezer, mock_client, f"exec-{MAX_COMMAND_FAILURES + 1}")
    assert hass.states.get(SHUTTER.entity_id).state == STATE_UNAVAILABLE


@pytest.mark.parametrize("key", ["deviceURL", "deviceUrl"])
async def test_failed_command_key_spellings(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    key: str,
) -> None:
    """Test the failed device is found however the API spells its key."""
    await _async_close_local_shutter(hass, setup_overkiz_integration, mock_client)
    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            execution_state_changed_event(
                "exec-1",
                ExecutionState.FAILED,
                ExecutionState.IN_PROGRESS,
                failed_commands=[
                    {key: SHUTTER.device_url, "failureType": "ACTUATORNOANSWER"}
                ],
            )
        ],
        update_interval=timedelta(seconds=5),
    )
    await _async_wait(hass, freezer, 10)
    assert mock_client.execute_action_group.await_count == 2


async def test_late_response_does_not_replace_newer_command(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a slow response to an old command is not retried."""
    await _async_close_local_shutter(hass, setup_overkiz_integration, mock_client)
    send = mock_client.execute_action_group
    release = asyncio.Event()

    async def _respond(**kwargs: Any) -> str:
        if send.await_count == 2:
            await release.wait()
            return "exec-slow"
        return "exec-stop"

    send.side_effect = _respond
    slow = hass.async_create_task(_async_close(hass))
    while send.await_count < 2:
        await asyncio.sleep(0)
    await hass.services.async_call(
        COVER_DOMAIN,
        SERVICE_STOP_COVER,
        {ATTR_ENTITY_ID: SHUTTER.entity_id},
        blocking=True,
    )
    release.set()
    await slow

    await _async_fail(hass, freezer, mock_client, "exec-slow")
    await _async_wait(hass, freezer, 10)
    assert send.await_count == 3


@pytest.mark.parametrize(
    ("early_exec_id", "sent"), [("exec-2", 3), ("app", 2)], ids=["own", "external"]
)
async def test_execution_registered_before_response(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    early_exec_id: str,
    sent: int,
) -> None:
    """Test only another execution stops the retries while a retry is sent."""
    await _async_close_local_shutter(hass, setup_overkiz_integration, mock_client)
    send = mock_client.execute_action_group
    release = asyncio.Event()

    async def _respond(**kwargs: Any) -> str:
        exec_id = f"exec-{send.await_count}"
        if send.await_count == 2:
            await release.wait()
        return exec_id

    send.side_effect = _respond
    await _async_fail(hass, freezer, mock_client, "exec-1")
    freezer.tick(timedelta(seconds=7))
    async_fire_time_changed(hass)
    while send.await_count < 2:
        await asyncio.sleep(0)
    mock_client.queue_events(
        [execution_registered_event(early_exec_id, SHUTTER.device_url, "close")]
    )
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    for _ in range(20):
        await asyncio.sleep(0)
    release.set()
    await hass.async_block_till_done()

    await _async_fail(hass, freezer, mock_client, "exec-2")
    await _async_wait(hass, freezer, 30)
    assert send.await_count == sent


async def test_identify_is_not_retried(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test only cover movements are sent again, not other commands."""
    with patch(
        "homeassistant.components.overkiz.PLATFORMS", [Platform.BUTTON, Platform.COVER]
    ):
        await _async_close_local_shutter(hass, setup_overkiz_integration, mock_client)
    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.office_garden_house_shutter_identify"},
        blocking=True,
    )
    assert mock_client.execute_action_group.await_count == 2

    await _async_fail(hass, freezer, mock_client, "exec-2")
    await _async_wait(hass, freezer, 10)
    assert mock_client.execute_action_group.await_count == 2


@pytest.mark.parametrize("position", [108, 124])
async def test_special_position_is_not_movement(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    position: int,
) -> None:
    """Test a "my position" or unknown value does not stop a retry."""
    await _async_close_local_shutter(hass, setup_overkiz_integration, mock_client)
    with patch(
        "homeassistant.components.overkiz.coordinator.random.uniform",
        return_value=1.2,
    ):
        await _async_fail(hass, freezer, mock_client, "exec-1")
    for value in (10, position):
        await async_deliver_events(
            hass,
            freezer,
            mock_client,
            [
                device_state_changed_event(
                    device_url=SHUTTER.device_url,
                    device_states=[
                        {
                            "name": OverkizState.CORE_CLOSURE.value,
                            "type": 1,
                            "value": value,
                        }
                    ],
                )
            ],
            update_interval=timedelta(seconds=2),
        )
    await _async_wait(hass, freezer, 10)
    assert mock_client.execute_action_group.await_count == 2


async def test_status_recovery_resets_failures(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a cover returns once its status is available again."""
    await _async_close_local_shutter(hass, setup_overkiz_integration, mock_client)
    for attempt, delay in enumerate(COMMAND_RETRY_DELAYS, start=1):
        await _async_fail(hass, freezer, mock_client, f"exec-{attempt}")
        await _async_wait(hass, freezer, int(delay * 1.2) + 1)
    await _async_fail(hass, freezer, mock_client, f"exec-{MAX_COMMAND_FAILURES}")
    # The status still says available, which does not outweigh the failures
    assert hass.states.get(SHUTTER.entity_id).state == STATE_UNAVAILABLE

    for value in (OverkizCommandParam.UNAVAILABLE, OverkizCommandParam.AVAILABLE):
        await async_deliver_events(
            hass,
            freezer,
            mock_client,
            [
                device_state_changed_event(
                    device_url=SHUTTER.device_url,
                    device_states=[
                        {
                            "name": OverkizState.CORE_STATUS.value,
                            "type": 3,
                            "value": value.value,
                        }
                    ],
                )
            ],
            update_interval=timedelta(seconds=60),
        )
    assert hass.states.get(SHUTTER.entity_id).state != STATE_UNAVAILABLE


async def test_overdue_retry_is_not_sent(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a retry which runs long after it was due is dropped."""
    await _async_close_local_shutter(hass, setup_overkiz_integration, mock_client)
    await _async_fail(hass, freezer, mock_client, "exec-1")
    await _async_wait(hass, freezer, COMMAND_RETRY_TIMEOUT + 10)
    assert mock_client.execute_action_group.await_count == 1


@pytest.mark.parametrize(
    ("device", "state_name", "service"),
    [
        (
            POSITIONABLE_DUAL_ROLLER_SHUTTER,
            OverkizState.CORE_UPPER_CLOSURE,
            CoverService.CLOSE,
        ),
        (
            POSITIONABLE_DUAL_ROLLER_SHUTTER,
            OverkizState.CORE_LOWER_CLOSURE,
            CoverService.CLOSE,
        ),
        (PERGOLA, OverkizState.CORE_SLATE_ORIENTATION, CoverService.CLOSE_TILT),
    ],
)
@pytest.mark.parametrize(("position", "sent"), [(10, 2), (60, 1)])
async def test_movement_in_other_states(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    device: FixtureDevice,
    state_name: OverkizState,
    service: CoverService,
    position: int,
    sent: int,
) -> None:
    """Test movement is noticed in the states a cover uses."""
    mock_client.server_config.api_type = APIType.LOCAL
    await setup_overkiz_integration(fixture=device.fixture)
    await hass.services.async_call(
        COVER_DOMAIN,
        service,
        {ATTR_ENTITY_ID: device.entity_id},
        blocking=True,
    )

    def _position_event(value: int) -> DeviceStateChangedEvent:
        return device_state_changed_event(
            device_url=device.device_url,
            device_states=[{"name": state_name.value, "type": 1, "value": value}],
        )

    with patch(
        "homeassistant.components.overkiz.coordinator.random.uniform",
        return_value=1.2,
    ):
        await async_deliver_events(
            hass,
            freezer,
            mock_client,
            [
                _position_event(10),
                execution_state_changed_event(
                    "exec-1",
                    ExecutionState.FAILED,
                    ExecutionState.IN_PROGRESS,
                    failed_commands=[
                        {
                            "deviceUrl": device.device_url,
                            "failureType": "ACTUATORNOANSWER",
                        }
                    ],
                ),
            ],
            update_interval=timedelta(seconds=5),
        )
    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [_position_event(position)],
        update_interval=timedelta(seconds=2),
    )
    await _async_wait(hass, freezer, 10)
    assert mock_client.execute_action_group.await_count == sent


@pytest.mark.parametrize(
    ("result", "sent"), [(ExecutionState.FAILED, 3), (ExecutionState.COMPLETED, 2)]
)
async def test_result_before_response(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    result: ExecutionState,
    sent: int,
) -> None:
    """Test a retry whose result arrives before the API returned its id."""
    await _async_close_local_shutter(hass, setup_overkiz_integration, mock_client)
    send = mock_client.execute_action_group
    release = asyncio.Event()

    async def _respond(**kwargs: Any) -> str:
        exec_id = f"exec-{send.await_count}"
        if send.await_count == 2:
            await release.wait()
        return exec_id

    send.side_effect = _respond
    await _async_fail(hass, freezer, mock_client, "exec-1")
    freezer.tick(timedelta(seconds=7))
    async_fire_time_changed(hass)
    while send.await_count < 2:
        await asyncio.sleep(0)
    mock_client.queue_events(
        [
            execution_registered_event("exec-2", SHUTTER.device_url, "close"),
            execution_state_changed_event(
                "exec-2",
                result,
                ExecutionState.IN_PROGRESS,
                failed_commands=[
                    {
                        "deviceUrl": SHUTTER.device_url,
                        "failureType": "ACTUATORNOANSWER",
                    }
                ]
                if result is ExecutionState.FAILED
                else None,
            ),
        ]
    )
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    for _ in range(20):
        await asyncio.sleep(0)
    release.set()
    await hass.async_block_till_done()

    # The finished execution does not leave the cover closing
    assert hass.states.get(SHUTTER.entity_id).state != CoverState.CLOSING
    await _async_wait(hass, freezer, 15)
    assert send.await_count == sent


async def _async_poll(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_client: MockOverkizClient,
    events: list[Event],
    update_interval: timedelta = timedelta(seconds=5),
) -> None:
    """Deliver events without waiting for a send which has no response yet."""
    mock_client.queue_events(events)
    freezer.tick(update_interval)
    async_fire_time_changed(hass)
    for _ in range(20):
        await asyncio.sleep(0)


def _failed_event(exec_id: str, *device_urls: str) -> ExecutionStateChangedEvent:
    """Create an event for an execution which did not reach its devices."""
    return execution_state_changed_event(
        exec_id,
        ExecutionState.FAILED,
        ExecutionState.IN_PROGRESS,
        failed_commands=[
            {"deviceUrl": device_url, "failureType": "ACTUATORNOANSWER"}
            for device_url in device_urls
        ],
    )


def _state_event(
    name: OverkizState, data_type: int, value: str | int
) -> DeviceStateChangedEvent:
    """Create an event for a state of the shutter."""
    return device_state_changed_event(
        device_url=SHUTTER.device_url,
        device_states=[{"name": name.value, "type": data_type, "value": value}],
    )


@pytest.mark.parametrize(("position", "sent"), [(0, 3), (50, 2)])
async def test_movement_after_early_failure(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    position: int,
    sent: int,
) -> None:
    """Test moving a cover after a retry failed before the API returned its id."""
    await _async_close_local_shutter(hass, setup_overkiz_integration, mock_client)
    await _async_poll(
        hass, freezer, mock_client, [_state_event(OverkizState.CORE_CLOSURE, 1, 0)]
    )
    send = mock_client.execute_action_group
    release = asyncio.Event()

    async def _respond(**kwargs: Any) -> str:
        exec_id = f"exec-{send.await_count}"
        if send.await_count == 2:
            await release.wait()
        return exec_id

    send.side_effect = _respond
    await _async_fail(hass, freezer, mock_client, "exec-1")
    freezer.tick(timedelta(seconds=7))
    async_fire_time_changed(hass)
    while send.await_count < 2:
        await asyncio.sleep(0)
    await _async_poll(
        hass, freezer, mock_client, [_failed_event("exec-2", SHUTTER.device_url)]
    )
    release.set()
    await hass.async_block_till_done()

    await _async_poll(
        hass,
        freezer,
        mock_client,
        [_state_event(OverkizState.CORE_CLOSURE, 1, position)],
    )
    await _async_wait(hass, freezer, 15)
    assert send.await_count == sent


@pytest.mark.parametrize("registered", [True, False])
@pytest.mark.parametrize("responses_before_result", [0, 1, 2])
@pytest.mark.parametrize(
    ("result", "sent"), [(ExecutionState.FAILED, 3), (ExecutionState.COMPLETED, 2)]
)
async def test_merged_result_before_response(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    result: ExecutionState,
    sent: int,
    responses_before_result: int,
    registered: bool,
) -> None:
    """Test covers sharing an execution each handle its early result."""
    mock_client.server_config.api_type = APIType.LOCAL
    await setup_overkiz_integration(fixture=SHUTTER.fixture)
    send = mock_client.execute_action_group
    responses = [asyncio.Event(), asyncio.Event()]

    async def _respond(**kwargs: Any) -> str:
        if (count := send.await_count) > 2:
            return "retry"
        await responses[count - 1].wait()
        return "merged"

    send.side_effect = _respond
    # The garage door is never retried, the shutter is
    covers = (GARAGE, SHUTTER)
    calls = []
    for count, cover in enumerate(covers, start=1):
        calls.append(
            hass.async_create_task(
                hass.services.async_call(
                    COVER_DOMAIN,
                    SERVICE_CLOSE_COVER,
                    {ATTR_ENTITY_ID: cover.entity_id},
                    blocking=True,
                )
            )
        )
        while send.await_count < count:
            await asyncio.sleep(0)

    for index in range(responses_before_result):
        responses[index].set()
        await calls[index]

    device_urls = [cover.device_url for cover in covers]
    events: list[Event] = []
    if registered:
        events = [
            execution_registered_event("merged", device_url, "close")
            for device_url in device_urls
        ]
    events.append(
        _failed_event("merged", *device_urls)
        if result is ExecutionState.FAILED
        else execution_state_changed_event("merged", result, ExecutionState.IN_PROGRESS)
    )
    await _async_poll(hass, freezer, mock_client, events, UPDATE_INTERVAL)
    for response in responses:
        response.set()
    await asyncio.gather(*calls)

    for cover in covers:
        assert hass.states.get(cover.entity_id).state != CoverState.CLOSING
    await _async_wait(hass, freezer, 10)
    assert send.await_count == sent


async def test_merged_failure_counts_once(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failure counts once for a cover which still waits for its response."""
    mock_client.server_config.api_type = APIType.LOCAL
    await setup_overkiz_integration(fixture=SHUTTER.fixture)
    send = mock_client.execute_action_group
    release = asyncio.Event()

    async def _async_command(cover: FixtureDevice) -> None:
        await hass.services.async_call(
            COVER_DOMAIN,
            SERVICE_CLOSE_COVER,
            {ATTR_ENTITY_ID: cover.entity_id},
            blocking=True,
        )

    # One failure is left before the limit after the merged one
    send.side_effect = lambda **kwargs: f"exec-{send.await_count}"
    for count in range(1, MAX_COMMAND_FAILURES - 1):
        await _async_command(GARAGE)
        await _async_poll(
            hass,
            freezer,
            mock_client,
            [_failed_event(f"exec-{count}", GARAGE.device_url)],
        )

    async def _respond(**kwargs: Any) -> str:
        if kwargs["actions"][0].device_url == GARAGE.device_url:
            await release.wait()
        return "merged"

    send.side_effect = _respond
    await _async_command(SHUTTER)
    call = hass.async_create_task(_async_command(GARAGE))
    while send.await_count < MAX_COMMAND_FAILURES:
        await asyncio.sleep(0)
    await _async_poll(
        hass,
        freezer,
        mock_client,
        [
            execution_registered_event("merged", GARAGE.device_url, "close"),
            _failed_event("merged", SHUTTER.device_url, GARAGE.device_url),
        ],
    )
    release.set()
    await call
    assert hass.states.get(GARAGE.entity_id).state != STATE_UNAVAILABLE

    send.side_effect = lambda **kwargs: "last"
    await _async_command(GARAGE)
    await _async_poll(
        hass, freezer, mock_client, [_failed_event("last", GARAGE.device_url)]
    )
    assert hass.states.get(GARAGE.entity_id).state == STATE_UNAVAILABLE


@patch("homeassistant.components.overkiz.coordinator.MAX_COMMAND_FAILURES", 2)
@patch("homeassistant.components.overkiz.cover.MAX_COMMAND_FAILURES", 2)
@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
@pytest.mark.parametrize("responses_before_result", [0, 1, 2])
@pytest.mark.parametrize(("cover", "retries"), [(GARAGE, 0), (SHUTTER, 1)])
async def test_merged_commands_of_one_cover(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    cover: FixtureDevice,
    retries: int,
    responses_before_result: int,
    order: tuple[int, int],
) -> None:
    """Test two commands merged for one cover fail, and are retried, only once."""
    mock_client.server_config.api_type = APIType.LOCAL
    await setup_overkiz_integration(fixture=SHUTTER.fixture)
    send = mock_client.execute_action_group
    responses = [asyncio.Event(), asyncio.Event()]

    async def _respond(**kwargs: Any) -> str:
        if (count := send.await_count) > 2:
            return f"exec-{count}"
        await responses[count - 1].wait()
        return "merged"

    async def _async_command() -> None:
        await hass.services.async_call(
            COVER_DOMAIN,
            SERVICE_CLOSE_COVER,
            {ATTR_ENTITY_ID: cover.entity_id},
            blocking=True,
        )

    send.side_effect = _respond
    calls = []
    for count in (1, 2):
        calls.append(hass.async_create_task(_async_command()))
        while send.await_count < count:
            await asyncio.sleep(0)

    for index in order[:responses_before_result]:
        responses[index].set()
        await calls[index]
    await _async_poll(
        hass,
        freezer,
        mock_client,
        [_failed_event("merged", cover.device_url)],
        UPDATE_INTERVAL,
    )
    for index in order[responses_before_result:]:
        responses[index].set()
        await calls[index]

    # Neither still closing, nor unavailable as it would be after two failures
    assert hass.states.get(cover.entity_id).state == CoverState.CLOSED
    await _async_wait(hass, freezer, 10)
    assert send.await_count == 2 + retries


async def test_available_report_resets_limit(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test recovery when the status stayed available while commands failed."""
    await _async_close_local_shutter(hass, setup_overkiz_integration, mock_client)
    send = mock_client.execute_action_group
    send.side_effect = lambda **kwargs: f"exec-{send.await_count}"
    available = _state_event(
        OverkizState.CORE_STATUS, 3, OverkizCommandParam.AVAILABLE.value
    )
    await _async_poll(hass, freezer, mock_client, [available])

    for attempt, wait in enumerate((7, 13, 25, 49, 109, 1), start=1):
        # Below the limit, an unchanged status does not reset the count
        await _async_poll(
            hass,
            freezer,
            mock_client,
            [_failed_event(f"exec-{attempt}", SHUTTER.device_url), available]
            if attempt < MAX_COMMAND_FAILURES
            else [_failed_event(f"exec-{attempt}", SHUTTER.device_url)],
        )
        await _async_wait(hass, freezer, wait)
    assert send.await_count == MAX_COMMAND_FAILURES
    assert hass.states.get(SHUTTER.entity_id).state == STATE_UNAVAILABLE

    await _async_poll(hass, freezer, mock_client, [available], UPDATE_INTERVAL)
    assert hass.states.get(SHUTTER.entity_id).state != STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("events", "sent"),
    [
        pytest.param([device_removed_event(SHUTTER.device_url)], 1, id="removed"),
        pytest.param([gateway_down_event("1234-1234-6233")], 1, id="gateway_down"),
        pytest.param(
            [
                gateway_down_event("1234-1234-6233"),
                gateway_alive_event("1234-1234-6233"),
            ],
            2,
            id="gateway_back",
        ),
    ],
)
async def test_retry_needs_reachable_device(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    events: list[Event],
    sent: int,
) -> None:
    """Test a retry is only sent to a known device on a reachable gateway."""
    await _async_close_local_shutter(hass, setup_overkiz_integration, mock_client)
    send = mock_client.execute_action_group
    send.side_effect = lambda **kwargs: f"exec-{send.await_count}"
    await _async_fail(hass, freezer, mock_client, "exec-1")

    await async_deliver_events(
        hass, freezer, mock_client, events, update_interval=timedelta(seconds=2)
    )
    await _async_wait(hass, freezer, 10)
    assert send.await_count == sent


@pytest.mark.parametrize(("position", "retries"), [(0, 1), (50, 0)])
async def test_movement_during_slow_response(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    position: int,
    retries: int,
) -> None:
    """Test moving a failed cover while another waits for a slow response."""
    await _async_close_local_shutter(hass, setup_overkiz_integration, mock_client)
    await _async_poll(
        hass, freezer, mock_client, [_state_event(OverkizState.CORE_CLOSURE, 1, 0)]
    )
    send = mock_client.execute_action_group
    release = asyncio.Event()

    async def _respond(**kwargs: Any) -> str:
        if kwargs["actions"][0].device_url == GARAGE.device_url:
            await release.wait()
            return "garage"
        return "retry"

    send.side_effect = _respond
    call = hass.async_create_task(
        hass.services.async_call(
            COVER_DOMAIN,
            SERVICE_CLOSE_COVER,
            {ATTR_ENTITY_ID: GARAGE.entity_id},
            blocking=True,
        )
    )
    while send.await_count < 2:
        await asyncio.sleep(0)

    for event in (
        _failed_event("exec-1", SHUTTER.device_url),
        _state_event(OverkizState.CORE_CLOSURE, 1, position),
    ):
        await _async_poll(hass, freezer, mock_client, [event], timedelta(seconds=2))
    release.set()
    await call
    await _async_wait(hass, freezer, 10)
    assert send.await_count == 2 + retries


async def test_external_result_during_send(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an app's command finishing while another cover waits for a response."""
    mock_client.server_config.api_type = APIType.LOCAL
    await setup_overkiz_integration(fixture=SHUTTER.fixture)
    send = mock_client.execute_action_group
    release = asyncio.Event()

    async def _respond(**kwargs: Any) -> str:
        await release.wait()
        return "garage"

    send.side_effect = _respond
    await _async_poll(
        hass,
        freezer,
        mock_client,
        [execution_registered_event("app", SHUTTER.device_url, "close")],
        UPDATE_INTERVAL,
    )
    assert hass.states.get(SHUTTER.entity_id).state == CoverState.CLOSING

    call = hass.async_create_task(
        hass.services.async_call(
            COVER_DOMAIN,
            SERVICE_CLOSE_COVER,
            {ATTR_ENTITY_ID: GARAGE.entity_id},
            blocking=True,
        )
    )
    while not send.await_count:
        await asyncio.sleep(0)
    await _async_poll(
        hass,
        freezer,
        mock_client,
        [
            execution_state_changed_event(
                "app", ExecutionState.COMPLETED, ExecutionState.IN_PROGRESS
            )
        ],
    )
    release.set()
    await call
    assert hass.states.get(SHUTTER.entity_id).state == CoverState.CLOSED


async def test_timeout_starts_when_sent(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a slow response does not extend the time to retry."""
    send = mock_client.execute_action_group

    async def _respond(**kwargs: Any) -> str:
        if send.await_count == 1:
            freezer.tick(timedelta(seconds=COMMAND_RETRY_TIMEOUT))
        return f"exec-{send.await_count}"

    send.side_effect = _respond
    await _async_close_local_shutter(hass, setup_overkiz_integration, mock_client)
    await _async_fail(hass, freezer, mock_client, "exec-1")
    await _async_wait(hass, freezer, 10)
    assert send.await_count == 1


async def test_unsent_command_cancels_retry(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a stop cancels a waiting retry even if the stop can't be sent."""
    await _async_close_local_shutter(hass, setup_overkiz_integration, mock_client)
    await _async_fail(hass, freezer, mock_client, "exec-1")

    mock_client.execute_action_group.side_effect = TimeoutError
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            COVER_DOMAIN,
            SERVICE_STOP_COVER,
            {TargetKey.ENTITY_ID: SHUTTER.entity_id},
            blocking=True,
        )
    mock_client.execute_action_group.side_effect = None

    await _async_wait(hass, freezer, 10)
    assert mock_client.execute_action_group.await_count == 2
