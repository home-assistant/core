"""The tests for the group cover platform."""

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from pytest_homeassistant.common import (
    assert_setup_component,
    async_fire_time_changed,
    setup_test_component_platform,
)

from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverDeviceClass,
    CoverEntityCapabilityAttribute,
    CoverEntityFeature,
    CoverEntityStateAttribute,
    CoverService,
    CoverServiceArgument,
    CoverState,
)
from homeassistant.components.group.cover import DEFAULT_NAME
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_DEVICE_CLASS,
    CONF_ENTITIES,
    CONF_UNIQUE_ID,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from tests.components.cover.common import MockCover

COVER_GROUP = "cover.cover_group"
DEMO_COVER = "cover.kitchen_window"
DEMO_COVER_POS = "cover.hall_window"
DEMO_COVER_TILT = "cover.living_room_window"
DEMO_TILT = "cover.tilt_demo"
SLOW_FAST_COVER = "cover.slow_fast"
SILENT_FAST_COVER = "cover.silent_fast"
NO_SPEED_COVER = "cover.no_speed"
OUTER_GROUP = "cover.outer_group"

CONFIG_ALL = {
    COVER_DOMAIN: [
        {"platform": "demo"},
        {
            "platform": "group",
            CONF_ENTITIES: [DEMO_COVER, DEMO_COVER_POS, DEMO_COVER_TILT, DEMO_TILT],
        },
    ]
}

CONFIG_POS = {
    COVER_DOMAIN: [
        {"platform": "demo"},
        {
            "platform": "group",
            CONF_ENTITIES: [DEMO_COVER_POS, DEMO_COVER_TILT, DEMO_TILT],
        },
    ]
}

CONFIG_TILT_ONLY = {
    COVER_DOMAIN: [
        {"platform": "demo"},
        {
            "platform": "group",
            CONF_ENTITIES: [DEMO_COVER_TILT, DEMO_TILT],
        },
    ]
}

CONFIG_ATTRIBUTES = {
    COVER_DOMAIN: {
        "platform": "group",
        CONF_ENTITIES: [DEMO_COVER, DEMO_COVER_POS, DEMO_COVER_TILT, DEMO_TILT],
        CONF_UNIQUE_ID: "unique_identifier",
    }
}


@pytest.fixture
async def setup_comp(
    hass: HomeAssistant, config_count: tuple[dict[str, Any], int]
) -> None:
    """Set up group cover component."""
    config, count = config_count
    with assert_setup_component(count, COVER_DOMAIN):
        await async_setup_component(hass, COVER_DOMAIN, config)
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()


@pytest.mark.parametrize("config_count", [(CONFIG_ATTRIBUTES, 1)])
@pytest.mark.usefixtures("setup_comp")
async def test_state(hass: HomeAssistant) -> None:
    """Test handling of state.

    The group state is unknown if all group members are unknown or unavailable.
    Otherwise, the group state is opening if at least one group member is opening.
    Otherwise, the group state is closing if at least one group member is closing.
    Otherwise, the group state is open if at least one group member is open.
    Otherwise, the group state is closed.
    """
    state = hass.states.get(COVER_GROUP)
    # No entity has a valid state -> group state unavailable
    assert state.state == STATE_UNAVAILABLE
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == DEFAULT_NAME
    assert ATTR_ENTITY_ID not in state.attributes
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    assert CoverEntityStateAttribute.CURRENT_POSITION not in state.attributes
    assert CoverEntityStateAttribute.CURRENT_TILT_POSITION not in state.attributes

    # Test group members exposed as attribute
    hass.states.async_set(DEMO_COVER, STATE_UNKNOWN, {})
    await hass.async_block_till_done()
    state = hass.states.get(COVER_GROUP)
    assert state.attributes[ATTR_ENTITY_ID] == [
        DEMO_COVER,
        DEMO_COVER_POS,
        DEMO_COVER_TILT,
        DEMO_TILT,
    ]

    # The group state is unavailable if all group members are unavailable.
    hass.states.async_set(DEMO_COVER, STATE_UNAVAILABLE, {})
    hass.states.async_set(DEMO_COVER_POS, STATE_UNAVAILABLE, {})
    hass.states.async_set(DEMO_COVER_TILT, STATE_UNAVAILABLE, {})
    hass.states.async_set(DEMO_TILT, STATE_UNAVAILABLE, {})
    await hass.async_block_till_done()
    state = hass.states.get(COVER_GROUP)
    assert state.state == STATE_UNAVAILABLE

    # The group state is unknown if all group members are unknown or unavailable.
    for state_1 in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        for state_2 in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            for state_3 in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                hass.states.async_set(DEMO_COVER, state_1, {})
                hass.states.async_set(DEMO_COVER_POS, state_2, {})
                hass.states.async_set(DEMO_COVER_TILT, state_3, {})
                hass.states.async_set(DEMO_TILT, STATE_UNKNOWN, {})
                await hass.async_block_till_done()
                state = hass.states.get(COVER_GROUP)
                assert state.state == STATE_UNKNOWN

    # At least one member opening -> group opening
    for state_1 in (
        CoverState.CLOSED,
        CoverState.CLOSING,
        CoverState.OPEN,
        CoverState.OPENING,
        STATE_UNAVAILABLE,
        STATE_UNKNOWN,
    ):
        for state_2 in (
            CoverState.CLOSED,
            CoverState.CLOSING,
            CoverState.OPEN,
            CoverState.OPENING,
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
        ):
            for state_3 in (
                CoverState.CLOSED,
                CoverState.CLOSING,
                CoverState.OPEN,
                CoverState.OPENING,
                STATE_UNAVAILABLE,
                STATE_UNKNOWN,
            ):
                hass.states.async_set(DEMO_COVER, state_1, {})
                hass.states.async_set(DEMO_COVER_POS, state_2, {})
                hass.states.async_set(DEMO_COVER_TILT, state_3, {})
                hass.states.async_set(DEMO_TILT, CoverState.OPENING, {})
                await hass.async_block_till_done()
                state = hass.states.get(COVER_GROUP)
                assert state.state == CoverState.OPENING

    # At least one member closing -> group closing
    for state_1 in (
        CoverState.CLOSED,
        CoverState.CLOSING,
        CoverState.OPEN,
        STATE_UNAVAILABLE,
        STATE_UNKNOWN,
    ):
        for state_2 in (
            CoverState.CLOSED,
            CoverState.CLOSING,
            CoverState.OPEN,
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
        ):
            for state_3 in (
                CoverState.CLOSED,
                CoverState.CLOSING,
                CoverState.OPEN,
                STATE_UNAVAILABLE,
                STATE_UNKNOWN,
            ):
                hass.states.async_set(DEMO_COVER, state_1, {})
                hass.states.async_set(DEMO_COVER_POS, state_2, {})
                hass.states.async_set(DEMO_COVER_TILT, state_3, {})
                hass.states.async_set(DEMO_TILT, CoverState.CLOSING, {})
                await hass.async_block_till_done()
                state = hass.states.get(COVER_GROUP)
                assert state.state == CoverState.CLOSING

    # At least one member open -> group open
    for state_1 in (
        CoverState.CLOSED,
        CoverState.OPEN,
        STATE_UNAVAILABLE,
        STATE_UNKNOWN,
    ):
        for state_2 in (
            CoverState.CLOSED,
            CoverState.OPEN,
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
        ):
            for state_3 in (
                CoverState.CLOSED,
                CoverState.OPEN,
                STATE_UNAVAILABLE,
                STATE_UNKNOWN,
            ):
                hass.states.async_set(DEMO_COVER, state_1, {})
                hass.states.async_set(DEMO_COVER_POS, state_2, {})
                hass.states.async_set(DEMO_COVER_TILT, state_3, {})
                hass.states.async_set(DEMO_TILT, CoverState.OPEN, {})
                await hass.async_block_till_done()
                state = hass.states.get(COVER_GROUP)
                assert state.state == CoverState.OPEN

    # At least one member closed -> group closed
    for state_1 in (CoverState.CLOSED, STATE_UNAVAILABLE, STATE_UNKNOWN):
        for state_2 in (CoverState.CLOSED, STATE_UNAVAILABLE, STATE_UNKNOWN):
            for state_3 in (CoverState.CLOSED, STATE_UNAVAILABLE, STATE_UNKNOWN):
                hass.states.async_set(DEMO_COVER, state_1, {})
                hass.states.async_set(DEMO_COVER_POS, state_2, {})
                hass.states.async_set(DEMO_COVER_TILT, state_3, {})
                hass.states.async_set(DEMO_TILT, CoverState.CLOSED, {})
                await hass.async_block_till_done()
                state = hass.states.get(COVER_GROUP)
                assert state.state == CoverState.CLOSED

    # All group members removed from the state machine -> unavailable
    hass.states.async_remove(DEMO_COVER)
    hass.states.async_remove(DEMO_COVER_POS)
    hass.states.async_remove(DEMO_COVER_TILT)
    hass.states.async_remove(DEMO_TILT)
    await hass.async_block_till_done()
    state = hass.states.get(COVER_GROUP)
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize("config_count", [(CONFIG_ATTRIBUTES, 1)])
@pytest.mark.usefixtures("setup_comp")
async def test_attributes(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test handling of state attributes."""
    state = hass.states.get(COVER_GROUP)
    assert state.state == STATE_UNAVAILABLE
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == DEFAULT_NAME
    assert ATTR_ENTITY_ID not in state.attributes
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    assert CoverEntityStateAttribute.CURRENT_POSITION not in state.attributes
    assert CoverEntityStateAttribute.CURRENT_TILT_POSITION not in state.attributes

    # Set entity as closed
    hass.states.async_set(DEMO_COVER, CoverState.CLOSED, {})
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.CLOSED
    assert state.attributes[ATTR_ENTITY_ID] == [
        DEMO_COVER,
        DEMO_COVER_POS,
        DEMO_COVER_TILT,
        DEMO_TILT,
    ]

    # Set entity as opening
    hass.states.async_set(DEMO_COVER, CoverState.OPENING, {})
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPENING

    # Set entity as closing
    hass.states.async_set(DEMO_COVER, CoverState.CLOSING, {})
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.CLOSING

    # Set entity as unknown again
    hass.states.async_set(DEMO_COVER, STATE_UNKNOWN, {})
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == STATE_UNKNOWN

    # Add Entity that supports open / close / stop
    hass.states.async_set(
        DEMO_COVER, CoverState.OPEN, {EntityStateAttribute.SUPPORTED_FEATURES: 11}
    )
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPEN
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 11
    assert CoverEntityStateAttribute.CURRENT_POSITION not in state.attributes
    assert CoverEntityStateAttribute.CURRENT_TILT_POSITION not in state.attributes

    # Add Entity that supports set_cover_position
    hass.states.async_set(
        DEMO_COVER_POS,
        CoverState.OPEN,
        {
            EntityStateAttribute.SUPPORTED_FEATURES: 4,
            CoverEntityStateAttribute.CURRENT_POSITION: 70,
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPEN
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 15
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 70
    assert CoverEntityStateAttribute.CURRENT_TILT_POSITION not in state.attributes

    # Add Entity that supports open tilt / close tilt / stop tilt
    hass.states.async_set(
        DEMO_TILT, CoverState.OPEN, {EntityStateAttribute.SUPPORTED_FEATURES: 112}
    )
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPEN
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 127
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 70
    assert CoverEntityStateAttribute.CURRENT_TILT_POSITION not in state.attributes

    # Add Entity that supports set_tilt_position
    hass.states.async_set(
        DEMO_COVER_TILT,
        CoverState.OPEN,
        {
            EntityStateAttribute.SUPPORTED_FEATURES: 128,
            CoverEntityStateAttribute.CURRENT_TILT_POSITION: 60,
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPEN
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 255
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 70
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 60

    # ### Test state when group members have different states ###
    # ##########################

    # Covers
    hass.states.async_set(
        DEMO_COVER,
        CoverState.OPEN,
        {
            EntityStateAttribute.SUPPORTED_FEATURES: 4,
            CoverEntityStateAttribute.CURRENT_POSITION: 100,
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPEN
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 244
    assert (
        state.attributes[CoverEntityStateAttribute.CURRENT_POSITION]
        == 85  # (70 + 100) / 2
    )
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 60

    hass.states.async_remove(DEMO_COVER)
    hass.states.async_remove(DEMO_COVER_POS)
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPEN
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 240
    assert CoverEntityStateAttribute.CURRENT_POSITION not in state.attributes
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 60

    # Tilts
    hass.states.async_set(
        DEMO_TILT,
        CoverState.OPEN,
        {
            EntityStateAttribute.SUPPORTED_FEATURES: 128,
            CoverEntityStateAttribute.CURRENT_TILT_POSITION: 100,
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPEN
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 128
    assert CoverEntityStateAttribute.CURRENT_POSITION not in state.attributes
    assert (
        state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION]
        == 80  # (60 + 100) / 2
    )

    hass.states.async_remove(DEMO_COVER_TILT)
    hass.states.async_set(DEMO_TILT, CoverState.CLOSED)
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.CLOSED
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    assert CoverEntityStateAttribute.CURRENT_POSITION not in state.attributes
    assert CoverEntityStateAttribute.CURRENT_TILT_POSITION not in state.attributes

    # Test entity registry integration
    entry = entity_registry.async_get(COVER_GROUP)
    assert entry
    assert entry.unique_id == "unique_identifier"


@pytest.mark.parametrize("config_count", [(CONFIG_ATTRIBUTES, 1)])
@pytest.mark.parametrize(
    ("positions", "expected"),
    [
        pytest.param((0, 0, 0, 0), 0, id="all_closed"),
        pytest.param((2, 0, 0, 0), 1, id="one_slightly_open"),
        pytest.param((100, 100, 100, 98), 99, id="one_not_fully_open"),
        pytest.param((100, 100, 100, 100), 100, id="all_open"),
    ],
)
@pytest.mark.usefixtures("setup_comp")
async def test_position_mean(
    hass: HomeAssistant, positions: tuple[int, ...], expected: int
) -> None:
    """Test the group position is 0 or 100 only when every member is."""
    for entity_id, position in zip(
        CONFIG_ATTRIBUTES[COVER_DOMAIN][CONF_ENTITIES], positions, strict=True
    ):
        hass.states.async_set(
            entity_id,
            CoverState.OPEN,
            {
                EntityStateAttribute.SUPPORTED_FEATURES: 132,
                CoverEntityStateAttribute.CURRENT_POSITION: position,
                CoverEntityStateAttribute.CURRENT_TILT_POSITION: position,
            },
        )
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == expected
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == expected


@pytest.mark.parametrize("config_count", [(CONFIG_TILT_ONLY, 2)])
@pytest.mark.usefixtures("setup_comp")
async def test_cover_that_only_supports_tilt_removed(hass: HomeAssistant) -> None:
    """Test removing a cover that support tilt."""
    hass.states.async_set(
        DEMO_COVER_TILT,
        CoverState.OPEN,
        {
            EntityStateAttribute.SUPPORTED_FEATURES: 128,
            CoverEntityStateAttribute.CURRENT_TILT_POSITION: 60,
        },
    )
    hass.states.async_set(
        DEMO_TILT,
        CoverState.OPEN,
        {
            EntityStateAttribute.SUPPORTED_FEATURES: 128,
            CoverEntityStateAttribute.CURRENT_TILT_POSITION: 60,
        },
    )
    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPEN
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == DEFAULT_NAME
    assert state.attributes[ATTR_ENTITY_ID] == [
        DEMO_COVER_TILT,
        DEMO_TILT,
    ]
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes
    assert CoverEntityStateAttribute.CURRENT_TILT_POSITION in state.attributes

    hass.states.async_remove(DEMO_COVER_TILT)
    hass.states.async_set(DEMO_TILT, CoverState.CLOSED)
    await hass.async_block_till_done()


@pytest.mark.parametrize("config_count", [(CONFIG_ALL, 2)])
@pytest.mark.usefixtures("setup_comp")
async def test_open_covers(hass: HomeAssistant) -> None:
    """Test open cover function."""
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: COVER_GROUP},
        blocking=True,
    )

    for _ in range(10):
        future = dt_util.utcnow() + timedelta(seconds=1)
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPEN
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 100

    assert hass.states.get(DEMO_COVER).state == CoverState.OPEN
    assert (
        hass.states.get(DEMO_COVER_POS).attributes[
            CoverEntityStateAttribute.CURRENT_POSITION
        ]
        == 100
    )
    assert (
        hass.states.get(DEMO_COVER_TILT).attributes[
            CoverEntityStateAttribute.CURRENT_POSITION
        ]
        == 100
    )


@pytest.mark.parametrize("config_count", [(CONFIG_ALL, 2)])
@pytest.mark.usefixtures("setup_comp")
async def test_close_covers(hass: HomeAssistant) -> None:
    """Test close cover function."""
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: COVER_GROUP},
        blocking=True,
    )

    for _ in range(10):
        future = dt_util.utcnow() + timedelta(seconds=1)
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.CLOSED
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0

    assert hass.states.get(DEMO_COVER).state == CoverState.CLOSED
    assert (
        hass.states.get(DEMO_COVER_POS).attributes[
            CoverEntityStateAttribute.CURRENT_POSITION
        ]
        == 0
    )
    assert (
        hass.states.get(DEMO_COVER_TILT).attributes[
            CoverEntityStateAttribute.CURRENT_POSITION
        ]
        == 0
    )


@pytest.mark.parametrize("config_count", [(CONFIG_ALL, 2)])
@pytest.mark.usefixtures("setup_comp")
async def test_toggle_covers(hass: HomeAssistant) -> None:
    """Test toggle cover function."""
    # Start covers in open state
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: COVER_GROUP},
        blocking=True,
    )
    for _ in range(10):
        future = dt_util.utcnow() + timedelta(seconds=1)
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPEN

    # Toggle will close covers
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.TOGGLE,
        {TargetKey.ENTITY_ID: COVER_GROUP},
        blocking=True,
    )
    for _ in range(10):
        future = dt_util.utcnow() + timedelta(seconds=1)
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.CLOSED
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0

    assert hass.states.get(DEMO_COVER).state == CoverState.CLOSED
    assert (
        hass.states.get(DEMO_COVER_POS).attributes[
            CoverEntityStateAttribute.CURRENT_POSITION
        ]
        == 0
    )
    assert (
        hass.states.get(DEMO_COVER_TILT).attributes[
            CoverEntityStateAttribute.CURRENT_POSITION
        ]
        == 0
    )

    # Toggle again will open covers
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.TOGGLE,
        {TargetKey.ENTITY_ID: COVER_GROUP},
        blocking=True,
    )
    for _ in range(10):
        future = dt_util.utcnow() + timedelta(seconds=1)
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPEN
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 100

    assert hass.states.get(DEMO_COVER).state == CoverState.OPEN
    assert (
        hass.states.get(DEMO_COVER_POS).attributes[
            CoverEntityStateAttribute.CURRENT_POSITION
        ]
        == 100
    )
    assert (
        hass.states.get(DEMO_COVER_TILT).attributes[
            CoverEntityStateAttribute.CURRENT_POSITION
        ]
        == 100
    )


@pytest.mark.parametrize("config_count", [(CONFIG_ALL, 2)])
@pytest.mark.usefixtures("setup_comp")
async def test_stop_covers(hass: HomeAssistant) -> None:
    """Test stop cover function."""
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: COVER_GROUP},
        blocking=True,
    )
    future = dt_util.utcnow() + timedelta(seconds=1)
    async_fire_time_changed(hass, future)
    await hass.async_block_till_done()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP,
        {TargetKey.ENTITY_ID: COVER_GROUP},
        blocking=True,
    )
    future = dt_util.utcnow() + timedelta(seconds=1)
    async_fire_time_changed(hass, future)
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPEN
    assert (
        state.attributes[CoverEntityStateAttribute.CURRENT_POSITION]
        == 50  # (20 + 80) / 2
    )

    assert hass.states.get(DEMO_COVER).state == CoverState.OPEN
    assert (
        hass.states.get(DEMO_COVER_POS).attributes[
            CoverEntityStateAttribute.CURRENT_POSITION
        ]
        == 20
    )
    assert (
        hass.states.get(DEMO_COVER_TILT).attributes[
            CoverEntityStateAttribute.CURRENT_POSITION
        ]
        == 80
    )


@pytest.mark.parametrize("config_count", [(CONFIG_ALL, 2)])
@pytest.mark.usefixtures("setup_comp")
async def test_set_cover_position(hass: HomeAssistant) -> None:
    """Test set cover position function."""
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {TargetKey.ENTITY_ID: COVER_GROUP, CoverServiceArgument.POSITION: 50},
        blocking=True,
    )
    for _ in range(4):
        future = dt_util.utcnow() + timedelta(seconds=1)
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPEN
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 50

    assert hass.states.get(DEMO_COVER).state == CoverState.CLOSED
    assert (
        hass.states.get(DEMO_COVER_POS).attributes[
            CoverEntityStateAttribute.CURRENT_POSITION
        ]
        == 50
    )
    assert (
        hass.states.get(DEMO_COVER_TILT).attributes[
            CoverEntityStateAttribute.CURRENT_POSITION
        ]
        == 50
    )


@pytest.mark.parametrize("config_count", [(CONFIG_ALL, 2)])
@pytest.mark.usefixtures("setup_comp")
async def test_open_tilts(hass: HomeAssistant) -> None:
    """Test open tilt function."""
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN_TILT,
        {TargetKey.ENTITY_ID: COVER_GROUP},
        blocking=True,
    )
    for _ in range(5):
        future = dt_util.utcnow() + timedelta(seconds=1)
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPEN
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 100

    assert (
        hass.states.get(DEMO_COVER_TILT).attributes[
            CoverEntityStateAttribute.CURRENT_TILT_POSITION
        ]
        == 100
    )


@pytest.mark.parametrize("config_count", [(CONFIG_ALL, 2)])
@pytest.mark.usefixtures("setup_comp")
async def test_close_tilts(hass: HomeAssistant) -> None:
    """Test close tilt function."""
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE_TILT,
        {TargetKey.ENTITY_ID: COVER_GROUP},
        blocking=True,
    )
    for _ in range(5):
        future = dt_util.utcnow() + timedelta(seconds=1)
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPEN
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 0

    assert (
        hass.states.get(DEMO_COVER_TILT).attributes[
            CoverEntityStateAttribute.CURRENT_TILT_POSITION
        ]
        == 0
    )


@pytest.mark.parametrize("config_count", [(CONFIG_ALL, 2)])
@pytest.mark.usefixtures("setup_comp")
async def test_toggle_tilts(hass: HomeAssistant) -> None:
    """Test toggle tilt function."""
    # Start tilted open
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN_TILT,
        {TargetKey.ENTITY_ID: COVER_GROUP},
        blocking=True,
    )
    for _ in range(10):
        future = dt_util.utcnow() + timedelta(seconds=1)
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPEN
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 100

    assert (
        hass.states.get(DEMO_COVER_TILT).attributes[
            CoverEntityStateAttribute.CURRENT_TILT_POSITION
        ]
        == 100
    )

    # Toggle will tilt closed
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.TOGGLE_TILT,
        {TargetKey.ENTITY_ID: COVER_GROUP},
        blocking=True,
    )
    for _ in range(10):
        future = dt_util.utcnow() + timedelta(seconds=1)
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPEN
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 0

    assert (
        hass.states.get(DEMO_COVER_TILT).attributes[
            CoverEntityStateAttribute.CURRENT_TILT_POSITION
        ]
        == 0
    )

    # Toggle again will tilt open
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.TOGGLE_TILT,
        {TargetKey.ENTITY_ID: COVER_GROUP},
        blocking=True,
    )
    for _ in range(10):
        future = dt_util.utcnow() + timedelta(seconds=1)
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPEN
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 100

    assert (
        hass.states.get(DEMO_COVER_TILT).attributes[
            CoverEntityStateAttribute.CURRENT_TILT_POSITION
        ]
        == 100
    )


@pytest.mark.parametrize("config_count", [(CONFIG_ALL, 2)])
@pytest.mark.usefixtures("setup_comp")
async def test_stop_tilts(hass: HomeAssistant) -> None:
    """Test stop tilts function."""
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN_TILT,
        {TargetKey.ENTITY_ID: COVER_GROUP},
        blocking=True,
    )
    future = dt_util.utcnow() + timedelta(seconds=1)
    async_fire_time_changed(hass, future)
    await hass.async_block_till_done()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP_TILT,
        {TargetKey.ENTITY_ID: COVER_GROUP},
        blocking=True,
    )
    future = dt_util.utcnow() + timedelta(seconds=1)
    async_fire_time_changed(hass, future)
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPEN
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 60

    assert (
        hass.states.get(DEMO_COVER_TILT).attributes[
            CoverEntityStateAttribute.CURRENT_TILT_POSITION
        ]
        == 60
    )


@pytest.mark.parametrize("config_count", [(CONFIG_ALL, 2)])
@pytest.mark.usefixtures("setup_comp")
async def test_set_tilt_positions(hass: HomeAssistant) -> None:
    """Test set tilt position function."""
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_TILT_POSITION,
        {TargetKey.ENTITY_ID: COVER_GROUP, CoverServiceArgument.TILT_POSITION: 80},
        blocking=True,
    )
    for _ in range(3):
        future = dt_util.utcnow() + timedelta(seconds=1)
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.state == CoverState.OPEN
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 80

    assert (
        hass.states.get(DEMO_COVER_TILT).attributes[
            CoverEntityStateAttribute.CURRENT_TILT_POSITION
        ]
        == 80
    )


@pytest.mark.parametrize("config_count", [(CONFIG_POS, 2)])
@pytest.mark.usefixtures("setup_comp")
async def test_is_opening_closing(hass: HomeAssistant) -> None:
    """Test is_opening property."""
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: COVER_GROUP},
        blocking=True,
    )
    await hass.async_block_till_done()

    # Both covers opening -> opening
    assert hass.states.get(DEMO_COVER_POS).state == CoverState.OPENING
    assert hass.states.get(DEMO_COVER_TILT).state == CoverState.OPENING
    assert hass.states.get(COVER_GROUP).state == CoverState.OPENING

    for _ in range(10):
        future = dt_util.utcnow() + timedelta(seconds=1)
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: COVER_GROUP},
        blocking=True,
    )

    # Both covers closing -> closing
    assert hass.states.get(DEMO_COVER_POS).state == CoverState.CLOSING
    assert hass.states.get(DEMO_COVER_TILT).state == CoverState.CLOSING
    assert hass.states.get(COVER_GROUP).state == CoverState.CLOSING

    hass.states.async_set(
        DEMO_COVER_POS,
        CoverState.OPENING,
        {EntityStateAttribute.SUPPORTED_FEATURES: 11},
    )
    await hass.async_block_till_done()

    # Closing + Opening -> Opening
    assert hass.states.get(DEMO_COVER_TILT).state == CoverState.CLOSING
    assert hass.states.get(DEMO_COVER_POS).state == CoverState.OPENING
    assert hass.states.get(COVER_GROUP).state == CoverState.OPENING

    hass.states.async_set(
        DEMO_COVER_POS,
        CoverState.CLOSING,
        {EntityStateAttribute.SUPPORTED_FEATURES: 11},
    )
    await hass.async_block_till_done()

    # Both covers closing -> closing
    assert hass.states.get(DEMO_COVER_TILT).state == CoverState.CLOSING
    assert hass.states.get(DEMO_COVER_POS).state == CoverState.CLOSING
    assert hass.states.get(COVER_GROUP).state == CoverState.CLOSING

    # Closed + Closing -> Closing
    hass.states.async_set(
        DEMO_COVER_POS, CoverState.CLOSED, {EntityStateAttribute.SUPPORTED_FEATURES: 11}
    )
    await hass.async_block_till_done()
    assert hass.states.get(DEMO_COVER_TILT).state == CoverState.CLOSING
    assert hass.states.get(DEMO_COVER_POS).state == CoverState.CLOSED
    assert hass.states.get(COVER_GROUP).state == CoverState.CLOSING

    # Open + Closing -> Closing
    hass.states.async_set(
        DEMO_COVER_POS, CoverState.OPEN, {EntityStateAttribute.SUPPORTED_FEATURES: 11}
    )
    await hass.async_block_till_done()
    assert hass.states.get(DEMO_COVER_TILT).state == CoverState.CLOSING
    assert hass.states.get(DEMO_COVER_POS).state == CoverState.OPEN
    assert hass.states.get(COVER_GROUP).state == CoverState.CLOSING

    # Closed + Opening -> Closing
    hass.states.async_set(
        DEMO_COVER_TILT,
        CoverState.OPENING,
        {EntityStateAttribute.SUPPORTED_FEATURES: 11},
    )
    hass.states.async_set(
        DEMO_COVER_POS, CoverState.CLOSED, {EntityStateAttribute.SUPPORTED_FEATURES: 11}
    )
    await hass.async_block_till_done()
    assert hass.states.get(DEMO_COVER_TILT).state == CoverState.OPENING
    assert hass.states.get(DEMO_COVER_POS).state == CoverState.CLOSED
    assert hass.states.get(COVER_GROUP).state == CoverState.OPENING

    # Open + Opening -> Closing
    hass.states.async_set(
        DEMO_COVER_POS, CoverState.OPEN, {EntityStateAttribute.SUPPORTED_FEATURES: 11}
    )
    await hass.async_block_till_done()
    assert hass.states.get(DEMO_COVER_TILT).state == CoverState.OPENING
    assert hass.states.get(DEMO_COVER_POS).state == CoverState.OPEN
    assert hass.states.get(COVER_GROUP).state == CoverState.OPENING


@pytest.mark.parametrize("config_count", [(CONFIG_ATTRIBUTES, 1)])
@pytest.mark.usefixtures("setup_comp")
async def test_assumed_state(hass: HomeAssistant) -> None:
    """Test assumed_state attribute behavior."""
    # No members with assumed_state -> group doesn't have assumed_state in attributes
    hass.states.async_set(DEMO_COVER, CoverState.OPEN, {})
    hass.states.async_set(DEMO_COVER_POS, CoverState.OPEN, {})
    hass.states.async_set(DEMO_COVER_TILT, CoverState.CLOSED, {})
    hass.states.async_set(DEMO_TILT, CoverState.CLOSED, {})
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes

    # One member with assumed_state=True -> group has assumed_state=True
    hass.states.async_set(
        DEMO_COVER, CoverState.OPEN, {EntityStateAttribute.ASSUMED_STATE: True}
    )
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.attributes.get(EntityStateAttribute.ASSUMED_STATE) is True

    # Multiple members with assumed_state=True -> group has assumed_state=True
    hass.states.async_set(
        DEMO_COVER_TILT, CoverState.CLOSED, {EntityStateAttribute.ASSUMED_STATE: True}
    )
    hass.states.async_set(
        DEMO_TILT, CoverState.CLOSED, {EntityStateAttribute.ASSUMED_STATE: True}
    )
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.attributes.get(EntityStateAttribute.ASSUMED_STATE) is True

    # Unavailable member with assumed_state=True -> group has assumed_state=True
    hass.states.async_set(DEMO_COVER, CoverState.OPEN, {})
    hass.states.async_set(DEMO_COVER_TILT, CoverState.CLOSED, {})
    hass.states.async_set(
        DEMO_TILT, STATE_UNAVAILABLE, {EntityStateAttribute.ASSUMED_STATE: True}
    )
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.attributes.get(EntityStateAttribute.ASSUMED_STATE) is True

    # Unknown member with assumed_state=True -> group has assumed_state=True
    hass.states.async_set(
        DEMO_TILT, STATE_UNKNOWN, {EntityStateAttribute.ASSUMED_STATE: True}
    )
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.attributes.get(EntityStateAttribute.ASSUMED_STATE) is True

    # All members without assumed_state -> group doesn't have
    # assumed_state in attributes
    hass.states.async_set(DEMO_TILT, CoverState.CLOSED, {})
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes


async def test_nested_group(hass: HomeAssistant) -> None:
    """Test nested cover group."""
    await async_setup_component(
        hass,
        COVER_DOMAIN,
        {
            COVER_DOMAIN: [
                {"platform": "demo"},
                {
                    "platform": "group",
                    "entities": ["cover.bedroom_group"],
                    "name": "Nested Group",
                },
                {
                    "platform": "group",
                    CONF_ENTITIES: [DEMO_COVER_POS, DEMO_COVER_TILT],
                    "name": "Bedroom Group",
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    state = hass.states.get("cover.bedroom_group")
    assert state is not None
    assert state.state == CoverState.OPEN
    assert state.attributes.get(ATTR_ENTITY_ID) == [DEMO_COVER_POS, DEMO_COVER_TILT]

    state = hass.states.get("cover.nested_group")
    assert state is not None
    assert state.state == CoverState.OPEN
    assert state.attributes.get(ATTR_ENTITY_ID) == ["cover.bedroom_group"]

    # Test controlling the nested group
    async with asyncio.timeout(0.5):
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.CLOSE,
            {TargetKey.ENTITY_ID: "cover.nested_group"},
            blocking=True,
        )
    assert hass.states.get(DEMO_COVER_POS).state == CoverState.CLOSING
    assert hass.states.get(DEMO_COVER_TILT).state == CoverState.CLOSING
    assert hass.states.get("cover.bedroom_group").state == CoverState.CLOSING
    assert hass.states.get("cover.nested_group").state == CoverState.CLOSING


@pytest.mark.parametrize(
    ("extra_config", "expected_device_class"),
    [
        pytest.param({}, None, id="no_device_class"),
        pytest.param(
            {CONF_DEVICE_CLASS: CoverDeviceClass.GARAGE},
            CoverDeviceClass.GARAGE,
            id="garage",
        ),
    ],
)
async def test_device_class(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    extra_config: dict[str, Any],
    expected_device_class: CoverDeviceClass | None,
) -> None:
    """Test the device class can be configured in YAML."""
    config = {
        COVER_DOMAIN: {
            **CONFIG_ATTRIBUTES[COVER_DOMAIN],
            **extra_config,
        }
    }
    with assert_setup_component(1, COVER_DOMAIN):
        await async_setup_component(hass, COVER_DOMAIN, config)
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS) == expected_device_class
    )

    entry = entity_registry.async_get(COVER_GROUP)
    assert entry
    assert entry.original_device_class == expected_device_class


async def test_invalid_device_class(hass: HomeAssistant) -> None:
    """Test an invalid device class is rejected."""
    config = {
        COVER_DOMAIN: {
            **CONFIG_ATTRIBUTES[COVER_DOMAIN],
            CONF_DEVICE_CLASS: "not_a_device_class",
        }
    }
    with assert_setup_component(0, COVER_DOMAIN):
        await async_setup_component(hass, COVER_DOMAIN, config)
    await hass.async_block_till_done()

    assert hass.states.get(COVER_GROUP) is None


@pytest.mark.parametrize("config_count", [(CONFIG_ATTRIBUTES, 1)])
@pytest.mark.usefixtures("setup_comp")
async def test_speeds(hass: HomeAssistant) -> None:
    """Test the group merges the speeds of its members."""
    speed_features = (
        CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.SPEED
    )
    # A member with the speed feature but without speeds adds nothing
    hass.states.async_set(
        DEMO_TILT,
        CoverState.OPEN,
        {EntityStateAttribute.SUPPORTED_FEATURES: speed_features},
    )
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert CoverEntityCapabilityAttribute.SUPPORTED_SPEEDS not in state.attributes
    assert (
        not state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & CoverEntityFeature.SPEED
    )

    # The speeds keep the order of the members
    hass.states.async_set(
        DEMO_COVER_TILT,
        CoverState.OPEN,
        {
            EntityStateAttribute.SUPPORTED_FEATURES: speed_features,
            CoverEntityCapabilityAttribute.SUPPORTED_SPEEDS: ["silent", "fast"],
        },
    )
    hass.states.async_set(
        DEMO_COVER_POS,
        CoverState.OPEN,
        {
            EntityStateAttribute.SUPPORTED_FEATURES: speed_features,
            CoverEntityCapabilityAttribute.SUPPORTED_SPEEDS: ["slow", "fast"],
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.attributes[CoverEntityCapabilityAttribute.SUPPORTED_SPEEDS] == [
        "slow",
        "fast",
        "silent",
    ]
    assert (
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & CoverEntityFeature.SPEED
    )

    # The hall window drops its speeds, so "slow" is gone
    hass.states.async_set(
        DEMO_COVER_POS, CoverState.OPEN, {EntityStateAttribute.SUPPORTED_FEATURES: 11}
    )
    # The speeds count even without the speed feature, like the cover entity,
    # which checks the list, not the feature
    hass.states.async_set(
        DEMO_COVER,
        CoverState.OPEN,
        {
            EntityStateAttribute.SUPPORTED_FEATURES: CoverEntityFeature.OPEN
            | CoverEntityFeature.CLOSE,
            CoverEntityCapabilityAttribute.SUPPORTED_SPEEDS: ["quiet"],
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert state.attributes[CoverEntityCapabilityAttribute.SUPPORTED_SPEEDS] == [
        "quiet",
        "silent",
        "fast",
    ]

    hass.states.async_remove(DEMO_COVER)
    hass.states.async_remove(DEMO_COVER_TILT)
    await hass.async_block_till_done()

    state = hass.states.get(COVER_GROUP)
    assert CoverEntityCapabilityAttribute.SUPPORTED_SPEEDS not in state.attributes
    assert (
        not state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & CoverEntityFeature.SPEED
    )


@pytest.fixture
async def mock_speed_covers(hass: HomeAssistant) -> list[MockCover]:
    """Set up covers with different speeds and a group of them."""
    features = (
        CoverEntityFeature.OPEN
        | CoverEntityFeature.CLOSE
        | CoverEntityFeature.SET_POSITION
    )
    entities = [
        MockCover(
            name="Slow fast",
            unique_id="slow_fast",
            supported_features=features | CoverEntityFeature.SPEED,
            supported_speeds=["slow", "fast"],
            current_cover_position=50,
        ),
        MockCover(
            name="Silent fast",
            unique_id="silent_fast",
            supported_features=features | CoverEntityFeature.SPEED,
            supported_speeds=["silent", "fast"],
            current_cover_position=50,
        ),
        MockCover(
            name="No speed",
            unique_id="no_speed",
            supported_features=features,
            current_cover_position=50,
        ),
    ]
    setup_test_component_platform(hass, COVER_DOMAIN, entities)
    assert await async_setup_component(
        hass,
        COVER_DOMAIN,
        {
            COVER_DOMAIN: [
                {"platform": "test"},
                {
                    "platform": "group",
                    CONF_ENTITIES: [SLOW_FAST_COVER, SILENT_FAST_COVER, NO_SPEED_COVER],
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()
    return entities


@pytest.mark.parametrize(
    ("service", "data", "expected_kwargs"),
    [
        pytest.param(
            CoverService.OPEN,
            {CoverServiceArgument.SPEED: "fast"},
            [
                {CoverServiceArgument.SPEED: "fast"},
                {CoverServiceArgument.SPEED: "fast"},
                {},
            ],
            id="open_speed_of_two_members",
        ),
        pytest.param(
            CoverService.SET_POSITION,
            {CoverServiceArgument.POSITION: 30, CoverServiceArgument.SPEED: "fast"},
            [
                {CoverServiceArgument.POSITION: 30, CoverServiceArgument.SPEED: "fast"},
                {CoverServiceArgument.POSITION: 30, CoverServiceArgument.SPEED: "fast"},
                {CoverServiceArgument.POSITION: 30},
            ],
            id="set_position_speed_of_two_members",
        ),
        pytest.param(
            CoverService.CLOSE,
            {CoverServiceArgument.SPEED: "slow"},
            [{CoverServiceArgument.SPEED: "slow"}, {}, {}],
            id="close_speed_of_one_member",
        ),
        pytest.param(
            CoverService.SET_POSITION,
            {CoverServiceArgument.POSITION: 30, CoverServiceArgument.SPEED: "silent"},
            [
                {CoverServiceArgument.POSITION: 30},
                {
                    CoverServiceArgument.POSITION: 30,
                    CoverServiceArgument.SPEED: "silent",
                },
                {CoverServiceArgument.POSITION: 30},
            ],
            id="set_position_speed_of_one_member",
        ),
        pytest.param(
            CoverService.OPEN,
            {CoverServiceArgument.SPEED: "turbo"},
            [{}, {}, {}],
            id="open_speed_of_no_member",
        ),
        pytest.param(CoverService.OPEN, {}, [{}, {}, {}], id="open_without_speed"),
        pytest.param(
            CoverService.SET_POSITION,
            {CoverServiceArgument.POSITION: 30},
            [
                {CoverServiceArgument.POSITION: 30},
                {CoverServiceArgument.POSITION: 30},
                {CoverServiceArgument.POSITION: 30},
            ],
            id="set_position_without_speed",
        ),
    ],
)
async def test_speed_forwarded(
    hass: HomeAssistant,
    mock_speed_covers: list[MockCover],
    service: str,
    data: dict[str, Any],
    expected_kwargs: list[dict[str, Any]],
) -> None:
    """Test the speed reaches the members that list it, the others move without it."""
    state = hass.states.get(COVER_GROUP)
    assert state.attributes[CoverEntityCapabilityAttribute.SUPPORTED_SPEEDS] == [
        "slow",
        "fast",
        "silent",
    ]

    await hass.services.async_call(
        COVER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: COVER_GROUP, **data},
        blocking=True,
    )

    assert [entity.last_kwargs for entity in mock_speed_covers] == expected_kwargs


async def test_nested_group_speed(hass: HomeAssistant) -> None:
    """Test a nested group forwards the speed."""
    entity = MockCover(
        name="Slow fast",
        unique_id="slow_fast",
        supported_features=CoverEntityFeature.OPEN
        | CoverEntityFeature.CLOSE
        | CoverEntityFeature.SPEED,
        supported_speeds=["slow", "fast"],
    )
    setup_test_component_platform(hass, COVER_DOMAIN, [entity])
    assert await async_setup_component(
        hass,
        COVER_DOMAIN,
        {
            COVER_DOMAIN: [
                {"platform": "test"},
                {
                    "platform": "group",
                    CONF_ENTITIES: ["cover.inner_group"],
                    "name": "Outer Group",
                },
                {
                    "platform": "group",
                    CONF_ENTITIES: [SLOW_FAST_COVER],
                    "name": "Inner Group",
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    state = hass.states.get(OUTER_GROUP)
    assert state.attributes[CoverEntityCapabilityAttribute.SUPPORTED_SPEEDS] == [
        "slow",
        "fast",
    ]

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: OUTER_GROUP, CoverServiceArgument.SPEED: "slow"},
        blocking=True,
    )

    assert entity.last_kwargs == {CoverServiceArgument.SPEED: "slow"}
