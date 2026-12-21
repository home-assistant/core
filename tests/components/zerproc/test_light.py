"""Test the zerproc lights."""

import asyncio
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
import pyzerproc
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.light import (
    SCAN_INTERVAL,
    ColorMode,
    LightEntityCapabilityAttribute,
    LightEntityStateAttribute,
    LightServiceArgument,
)
from homeassistant.components.zerproc.const import DOMAIN
from homeassistant.components.zerproc.light import DISCOVERY_INTERVAL
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util


@pytest.fixture
async def mock_entry() -> MockConfigEntry:
    """Create a mock light entity."""
    return MockConfigEntry(domain=DOMAIN)


@pytest.fixture
async def mock_light(hass: HomeAssistant, mock_entry: MockConfigEntry) -> MagicMock:
    """Create a mock light entity."""

    mock_entry.add_to_hass(hass)

    light = MagicMock(spec=pyzerproc.Light)
    light.address = "AA:BB:CC:DD:EE:FF"
    light.name = "LEDBlue-CCDDEEFF"
    light.is_connected.return_value = False

    mock_state = pyzerproc.LightState(False, (0, 0, 0))

    with (
        patch(
            "homeassistant.components.zerproc.light.pyzerproc.discover",
            return_value=[light],
        ),
        patch.object(light, "connect"),
        patch.object(light, "get_state", return_value=mock_state),
    ):
        await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

    light.is_connected.return_value = True

    return light


async def test_init(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_entry: MockConfigEntry,
) -> None:
    """Test platform setup."""

    mock_entry.add_to_hass(hass)

    mock_light_1 = MagicMock(spec=pyzerproc.Light)
    mock_light_1.address = "AA:BB:CC:DD:EE:FF"
    mock_light_1.name = "LEDBlue-CCDDEEFF"
    mock_light_1.is_connected.return_value = True

    mock_light_2 = MagicMock(spec=pyzerproc.Light)
    mock_light_2.address = "11:22:33:44:55:66"
    mock_light_2.name = "LEDBlue-33445566"
    mock_light_2.is_connected.return_value = True

    mock_state_1 = pyzerproc.LightState(False, (0, 0, 0))
    mock_state_2 = pyzerproc.LightState(True, (0, 80, 255))

    mock_light_1.get_state.return_value = mock_state_1
    mock_light_2.get_state.return_value = mock_state_2

    with patch(
        "homeassistant.components.zerproc.light.pyzerproc.discover",
        return_value=[mock_light_1, mock_light_2],
    ):
        await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_entry.entry_id)

    with patch.object(hass.loop, "stop"):
        await hass.async_stop()

    assert mock_light_1.disconnect.called
    assert mock_light_2.disconnect.called

    assert mock_entry.runtime_data == {"AA:BB:CC:DD:EE:FF", "11:22:33:44:55:66"}


async def test_discovery_exception(
    hass: HomeAssistant, mock_entry: MockConfigEntry
) -> None:
    """Test platform setup."""

    mock_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.zerproc.light.pyzerproc.discover",
        side_effect=pyzerproc.ZerprocException("TEST"),
    ):
        await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

    # The exception should be captured and no entities should be added
    assert mock_entry.runtime_data == set()


async def test_remove_entry(
    hass: HomeAssistant, mock_light: MagicMock, mock_entry: MockConfigEntry
) -> None:
    """Test platform setup."""
    assert mock_entry.runtime_data == {"AA:BB:CC:DD:EE:FF"}

    with patch.object(mock_light, "disconnect") as mock_disconnect:
        await hass.config_entries.async_remove(mock_entry.entry_id)

    assert mock_disconnect.called
    assert not hasattr(mock_entry, "runtime_data")

    with patch(
        "homeassistant.components.zerproc.light.pyzerproc.discover"
    ) as mock_discover:
        async_fire_time_changed(hass, dt_util.utcnow() + DISCOVERY_INTERVAL)
        await hass.async_block_till_done()

    mock_discover.assert_not_called()


async def test_discovery_in_flight_across_unload(
    hass: HomeAssistant, mock_entry: MockConfigEntry
) -> None:
    """Test that an in-flight discovery finishing after unload adds no entities."""
    mock_entry.add_to_hass(hass)

    light = MagicMock(spec=pyzerproc.Light)
    light.address = "AA:BB:CC:DD:EE:FF"
    light.name = "LEDBlue-CCDDEEFF"
    light.is_connected.return_value = True
    light.get_state.return_value = pyzerproc.LightState(False, (0, 0, 0))

    discovery_started = asyncio.Event()
    allow_discovery_finish = asyncio.Event()

    async def slow_discover() -> list[MagicMock]:
        discovery_started.set()
        await allow_discovery_finish.wait()
        return [light]

    with patch(
        "homeassistant.components.zerproc.light.pyzerproc.discover",
        side_effect=slow_discover,
    ):
        assert await hass.config_entries.async_setup(mock_entry.entry_id)
        await discovery_started.wait()

        assert await hass.config_entries.async_unload(mock_entry.entry_id)
        allow_discovery_finish.set()
        await hass.async_block_till_done()

    assert hass.states.get("light.ledblue_ccddeeff") is None
    assert not hasattr(mock_entry, "runtime_data")
    light.get_state.assert_not_called()


async def test_remove_entry_exceptions_caught(
    hass: HomeAssistant, mock_light, mock_entry
) -> None:
    """Assert that disconnect exceptions are caught."""
    with patch.object(
        mock_light, "disconnect", side_effect=pyzerproc.ZerprocException("Mock error")
    ) as mock_disconnect:
        await hass.config_entries.async_remove(mock_entry.entry_id)

    assert mock_disconnect.called


async def test_light_turn_on(hass: HomeAssistant, mock_light) -> None:
    """Test ZerprocLight turn_on."""
    utcnow = dt_util.utcnow()
    with patch.object(mock_light, "turn_on") as mock_turn_on:
        await hass.services.async_call(
            "light",
            "turn_on",
            {TargetKey.ENTITY_ID: "light.ledblue_ccddeeff"},
            blocking=True,
        )
        await hass.async_block_till_done()
    mock_turn_on.assert_called()

    with patch.object(mock_light, "set_color") as mock_set_color:
        await hass.services.async_call(
            "light",
            "turn_on",
            {
                TargetKey.ENTITY_ID: "light.ledblue_ccddeeff",
                LightServiceArgument.BRIGHTNESS: 25,
            },
            blocking=True,
        )
        await hass.async_block_till_done()
    mock_set_color.assert_called_with(25, 25, 25)

    # Make sure no discovery calls are made while we emulate time passing
    with patch("homeassistant.components.zerproc.light.pyzerproc.discover"):
        with patch.object(
            mock_light,
            "get_state",
            return_value=pyzerproc.LightState(True, (175, 150, 220)),
        ):
            utcnow = utcnow + SCAN_INTERVAL
            async_fire_time_changed(hass, utcnow)
            await hass.async_block_till_done()

        with patch.object(mock_light, "set_color") as mock_set_color:
            await hass.services.async_call(
                "light",
                "turn_on",
                {
                    TargetKey.ENTITY_ID: "light.ledblue_ccddeeff",
                    LightServiceArgument.BRIGHTNESS: 25,
                },
                blocking=True,
            )
            await hass.async_block_till_done()

        mock_set_color.assert_called_with(20, 17, 25)

        with patch.object(mock_light, "set_color") as mock_set_color:
            await hass.services.async_call(
                "light",
                "turn_on",
                {
                    TargetKey.ENTITY_ID: "light.ledblue_ccddeeff",
                    LightServiceArgument.HS_COLOR: (50, 50),
                },
                blocking=True,
            )
            await hass.async_block_till_done()

        mock_set_color.assert_called_with(220, 202, 110)

        with patch.object(
            mock_light,
            "get_state",
            return_value=pyzerproc.LightState(True, (75, 75, 75)),
        ):
            utcnow = utcnow + SCAN_INTERVAL
            async_fire_time_changed(hass, utcnow)
            await hass.async_block_till_done()

        with patch.object(mock_light, "set_color") as mock_set_color:
            await hass.services.async_call(
                "light",
                "turn_on",
                {
                    TargetKey.ENTITY_ID: "light.ledblue_ccddeeff",
                    LightServiceArgument.HS_COLOR: (50, 50),
                },
                blocking=True,
            )
            await hass.async_block_till_done()

        mock_set_color.assert_called_with(75, 69, 38)

        with patch.object(mock_light, "set_color") as mock_set_color:
            await hass.services.async_call(
                "light",
                "turn_on",
                {
                    TargetKey.ENTITY_ID: "light.ledblue_ccddeeff",
                    LightServiceArgument.BRIGHTNESS: 200,
                    LightServiceArgument.HS_COLOR: (75, 75),
                },
                blocking=True,
            )
            await hass.async_block_till_done()

        mock_set_color.assert_called_with(163, 200, 50)


async def test_light_turn_off(hass: HomeAssistant, mock_light) -> None:
    """Test ZerprocLight turn_on."""
    with patch.object(mock_light, "turn_off") as mock_turn_off:
        await hass.services.async_call(
            "light",
            "turn_off",
            {TargetKey.ENTITY_ID: "light.ledblue_ccddeeff"},
            blocking=True,
        )
        await hass.async_block_till_done()
    mock_turn_off.assert_called()


async def test_light_update(hass: HomeAssistant, mock_light) -> None:
    """Test ZerprocLight update."""
    utcnow = dt_util.utcnow()

    state = hass.states.get("light.ledblue_ccddeeff")
    assert state.state == STATE_OFF
    assert state.attributes == {
        EntityStateAttribute.FRIENDLY_NAME: "LEDBlue-CCDDEEFF",
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.HS],
        EntityStateAttribute.SUPPORTED_FEATURES: 0,
        LightEntityStateAttribute.COLOR_MODE: None,
        LightEntityStateAttribute.BRIGHTNESS: None,
        LightEntityStateAttribute.HS_COLOR: None,
        LightEntityStateAttribute.RGB_COLOR: None,
        LightEntityStateAttribute.XY_COLOR: None,
    }

    # Make sure no discovery calls are made while we emulate time passing
    with patch("homeassistant.components.zerproc.light.pyzerproc.discover"):
        # Test an exception during discovery
        with patch.object(
            mock_light, "get_state", side_effect=pyzerproc.ZerprocException("TEST")
        ):
            utcnow = utcnow + SCAN_INTERVAL
            async_fire_time_changed(hass, utcnow)
            await hass.async_block_till_done()

        state = hass.states.get("light.ledblue_ccddeeff")
        assert state.state == STATE_UNAVAILABLE
        assert state.attributes == {
            EntityStateAttribute.FRIENDLY_NAME: "LEDBlue-CCDDEEFF",
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.HS],
            EntityStateAttribute.SUPPORTED_FEATURES: 0,
        }

        with patch.object(
            mock_light,
            "get_state",
            return_value=pyzerproc.LightState(False, (200, 128, 100)),
        ):
            utcnow = utcnow + SCAN_INTERVAL
            async_fire_time_changed(hass, utcnow)
            await hass.async_block_till_done()

        state = hass.states.get("light.ledblue_ccddeeff")
        assert state.state == STATE_OFF
        assert state.attributes == {
            EntityStateAttribute.FRIENDLY_NAME: "LEDBlue-CCDDEEFF",
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.HS],
            EntityStateAttribute.SUPPORTED_FEATURES: 0,
            LightEntityStateAttribute.COLOR_MODE: None,
            LightEntityStateAttribute.BRIGHTNESS: None,
            LightEntityStateAttribute.HS_COLOR: None,
            LightEntityStateAttribute.RGB_COLOR: None,
            LightEntityStateAttribute.XY_COLOR: None,
        }

        with patch.object(
            mock_light,
            "get_state",
            return_value=pyzerproc.LightState(True, (175, 150, 220)),
        ):
            utcnow = utcnow + SCAN_INTERVAL
            async_fire_time_changed(hass, utcnow)
            await hass.async_block_till_done()

        state = hass.states.get("light.ledblue_ccddeeff")
        assert state.state == STATE_ON
        assert state.attributes == {
            EntityStateAttribute.FRIENDLY_NAME: "LEDBlue-CCDDEEFF",
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.HS],
            EntityStateAttribute.SUPPORTED_FEATURES: 0,
            LightEntityStateAttribute.COLOR_MODE: ColorMode.HS,
            LightEntityStateAttribute.BRIGHTNESS: 220,
            LightEntityStateAttribute.HS_COLOR: (261.429, 31.818),
            LightEntityStateAttribute.RGB_COLOR: (203, 174, 255),
            LightEntityStateAttribute.XY_COLOR: (0.292, 0.234),
        }
