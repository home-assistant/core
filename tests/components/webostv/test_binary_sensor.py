"""Test binary sensors of the LG webOS TV integration."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

from aiowebostv import WebOsTvConnectionError
import pytest
from pytest_homeassistant.common import async_fire_time_changed, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.webostv.coordinator import SCAN_INTERVAL
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util.dt import utcnow

from . import setup_webostv
from .const import MOCK_HDMI_SIGNAL_INFO

pytestmark = pytest.mark.usefixtures("entity_registry_enabled_by_default")

HDMI1_SIGNAL_ENTITY_ID = f"{BINARY_SENSOR_DOMAIN}.lg_webos_tv_model_hdmi1_signal"
HDMI1_5V_ENTITY_ID = f"{BINARY_SENSOR_DOMAIN}.lg_webos_tv_model_hdmi1_5v"
HDMI2_SIGNAL_ENTITY_ID = f"{BINARY_SENSOR_DOMAIN}.lg_webos_tv_model_hdmi2_signal"


@pytest.fixture(autouse=True)
def override_platforms() -> Generator[None]:
    """Only load the binary sensor platform."""
    with patch("homeassistant.components.webostv.PLATFORMS", [Platform.BINARY_SENSOR]):
        yield


@pytest.mark.usefixtures("client")
async def test_binary_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the states and registry entries of the HDMI binary sensors."""
    entry = await setup_webostv(hass)

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


async def test_tv_off_at_setup(hass: HomeAssistant, client: MagicMock) -> None:
    """Test HDMI sensor discovery when the TV first connects."""
    # With the TV off, ports are unknown and we should not create binary sensors (yet).
    client.is_connected.return_value = False
    client.connect.side_effect = WebOsTvConnectionError
    client.tv_state.clear()
    await setup_webostv(hass)
    assert not hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)

    # Simulate the TV turning on so the next connection attempt succeeds.
    async def connect() -> bool:
        client.tv_state.is_on = True
        client.tv_state.hdmi_signal_info = MOCK_HDMI_SIGNAL_INFO
        # aiowebostv delivers the initial state before connect() completes.
        await client.mock_state_update()
        client.is_connected.return_value = True
        return True

    client.connect.side_effect = connect
    async_fire_time_changed(hass, utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done()
    assert hass.states.is_state(HDMI1_SIGNAL_ENTITY_ID, STATE_OFF)


async def test_state_update(hass: HomeAssistant, client: MagicMock) -> None:
    """Test binary sensor updates and availability across a TV power cycle."""
    await setup_webostv(hass)

    client.tv_state.hdmi_signal_info |= {"HDMI1": {"5v": "false", "signal": "True"}}
    await client.mock_state_update()
    assert hass.states.is_state(HDMI1_SIGNAL_ENTITY_ID, STATE_ON)
    assert hass.states.is_state(HDMI1_5V_ENTITY_ID, STATE_OFF)
    assert hass.states.is_state(HDMI2_SIGNAL_ENTITY_ID, STATE_ON)

    client.tv_state.is_on = False
    await client.mock_state_update()
    assert hass.states.is_state(HDMI1_SIGNAL_ENTITY_ID, STATE_UNAVAILABLE)
    assert hass.states.is_state(HDMI1_5V_ENTITY_ID, STATE_UNAVAILABLE)
    assert hass.states.is_state(HDMI2_SIGNAL_ENTITY_ID, STATE_UNAVAILABLE)

    client.tv_state.is_on = True
    client.tv_state.hdmi_signal_info = MOCK_HDMI_SIGNAL_INFO
    await client.mock_state_update()
    assert hass.states.is_state(HDMI1_SIGNAL_ENTITY_ID, STATE_OFF)
    assert hass.states.is_state(HDMI1_5V_ENTITY_ID, STATE_ON)
    assert hass.states.is_state(HDMI2_SIGNAL_ENTITY_ID, STATE_ON)
