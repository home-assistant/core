"""Test how UniFi Protect offers new devices to its platforms."""

from unittest.mock import Mock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from uiprotect.data import Camera, Light, StateType, WSAction
from uiprotect.websocket import WebsocketState

from homeassistant.components.unifiprotect import (
    SCAN_INTERVAL,
    async_remove_config_entry_device,
)
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .conftest import MockUFPFixture
from .utils import (
    add_device,
    add_device_ref,
    add_public_device,
    adopt_devices,
    assert_entity_counts,
    init_entry,
    public_device_ws_message,
    remove_entities,
)


def _add_private_device(ufp: MockUFPFixture, light: Light) -> None:
    """Add a light to the private bootstrap without any message."""
    add_device(ufp.api.bootstrap, light, False)
    add_device_ref(ufp.api.bootstrap, light)


async def _send_public_add(
    hass: HomeAssistant, ufp: MockUFPFixture, light: Light
) -> None:
    """Send the add frame of the public light."""
    ufp.devices_ws_subscription(
        public_device_ws_message(add_public_device(ufp, light), action=WSAction.ADD)
    )
    await hass.async_block_till_done()


async def _refresh(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Run the periodic refresh of the private API."""
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_adopted_during_outage_private_last(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    light: Light,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The private refresh offers a device that the public API announced before."""
    await init_entry(hass, ufp, [])
    await _send_public_add(hass, ufp, light)
    assert_entity_counts(hass, Platform.LIGHT, 0, 0)

    _add_private_device(ufp, light)
    await _refresh(hass, freezer)
    assert_entity_counts(hass, Platform.LIGHT, 1, 1)


async def test_adopted_during_outage_public_last(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    light: Light,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A device found by the private refresh waits for the public websocket."""
    await init_entry(hass, ufp, [])
    ufp.devices_ws_state_subscription(WebsocketState.DISCONNECTED)
    _add_private_device(ufp, light)
    await _refresh(hass, freezer)
    assert_entity_counts(hass, Platform.LIGHT, 0, 0)

    ufp.devices_ws_state_subscription(WebsocketState.CONNECTED)
    await _send_public_add(hass, ufp, light)
    assert_entity_counts(hass, Platform.LIGHT, 1, 1)


async def test_device_missing_in_public_api(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    light: Light,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A device the public API does not serve is offered by the next refresh."""
    await init_entry(hass, ufp, [])
    light._api = ufp.api
    await adopt_devices(hass, ufp, [light], known_publicly=False)
    assert_entity_counts(hass, Platform.LIGHT, 0, 0)

    await _refresh(hass, freezer)
    assert_entity_counts(hass, Platform.LIGHT, 1, 1)


async def test_unadopted_device_not_offered(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    light: Light,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A device waiting for adoption gets no entities from either API."""
    await init_entry(hass, ufp, [])
    light.is_adopted = False
    _add_private_device(ufp, light)
    await _send_public_add(hass, ufp, light)
    await _refresh(hass, freezer)
    assert_entity_counts(hass, Platform.LIGHT, 0, 0)


async def test_known_device_announced_again(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    camera: Camera,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A restarted console announces its devices again, which only updates them."""
    await init_entry(hass, ufp, [camera], regenerate_ids=False)
    entity_ids = hass.states.async_entity_ids()
    renewed = camera.model_copy()
    renewed.state = StateType.DISCONNECTED
    ufp.api.bootstrap.cameras[renewed.id] = renewed

    ufp.ws_msg(Mock(changed_data={}, old_obj=None, new_obj=renewed))
    await adopt_devices(hass, ufp, [renewed])

    assert hass.states.async_entity_ids() == entity_ids
    assert "does not generate unique IDs" not in caplog.text
    # The entities took over the new object.
    state = hass.states.get("select.test_camera_recording_mode")
    assert state
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize("removed_by_user", [False, True])
async def test_removed_device_is_offered_again(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    ufp: MockUFPFixture,
    light: Light,
    removed_by_user: bool,
) -> None:
    """A device that was removed gets its entities back when it is adopted again."""
    await init_entry(hass, ufp, [light], regenerate_ids=False)
    if removed_by_user:
        del ufp.api.bootstrap.lights[light.id]
        ufp.api.public_bootstrap.lights = {}
        device = device_registry.async_get_device_by_connection(
            (dr.CONNECTION_NETWORK_MAC, light.mac), ufp.entry.entry_id
        )
        assert device
        assert await async_remove_config_entry_device(hass, ufp.entry, device)
        device_registry.async_remove_device(device.id)
        await hass.async_block_till_done()
    else:
        await remove_entities(hass, ufp, [light])
    assert_entity_counts(hass, Platform.LIGHT, 0, 0)

    await adopt_devices(hass, ufp, [light])
    assert_entity_counts(hass, Platform.LIGHT, 1, 1)
