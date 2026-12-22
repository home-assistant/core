"""Test how UniFi Protect offers new devices to its platforms."""

from datetime import timedelta
from unittest.mock import AsyncMock, Mock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from uiprotect.data import (
    Camera,
    Chime,
    Light,
    ProtectAdoptableDeviceModel,
    Sensor,
    StateType,
    WSAction,
)

from homeassistant.components.unifiprotect import (
    SCAN_INTERVAL,
    async_remove_config_entry_device,
)
from homeassistant.components.unifiprotect.const import PUBLIC_DEVICE_TIMEOUT
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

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


@pytest.fixture(name="new_device", params=["light", "sensor_all", "camera", "chime"])
def new_device_fixture(
    request: pytest.FixtureRequest, ufp: MockUFPFixture
) -> ProtectAdoptableDeviceModel:
    """Return a device of each family that both APIs announce."""
    device: Light | Sensor | Camera | Chime = request.getfixturevalue(request.param)
    device._api = ufp.api
    return device


def _add_private_device(
    ufp: MockUFPFixture, device: ProtectAdoptableDeviceModel
) -> None:
    """Add a device to the private bootstrap without any message."""
    add_device(ufp.api.bootstrap, device, False)
    add_device_ref(ufp.api.bootstrap, device)


async def _send_public(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    device: ProtectAdoptableDeviceModel,
    action: WSAction = WSAction.ADD,
) -> None:
    """Send a frame of the public device."""
    ufp.devices_ws_subscription(
        public_device_ws_message(add_public_device(ufp, device), action=action)
    )
    await hass.async_block_till_done()


async def _pass_time(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, delta: timedelta
) -> None:
    """Let the periodic refresh of the private API or a timeout run."""
    freezer.tick(delta)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


def _has_entities(
    entity_registry: er.EntityRegistry, device: ProtectAdoptableDeviceModel
) -> bool:
    """Return whether a device has entities."""
    return any(
        entity.unique_id.startswith(f"{device.mac}_")
        for entity in entity_registry.entities.values()
    )


async def test_adopted_during_outage_private_last(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    new_device: ProtectAdoptableDeviceModel,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The private refresh offers a device that the public API announced before."""
    await init_entry(hass, ufp, [])
    await _send_public(hass, ufp, new_device)
    assert not _has_entities(entity_registry, new_device)

    _add_private_device(ufp, new_device)
    await _pass_time(hass, freezer, SCAN_INTERVAL)
    assert _has_entities(entity_registry, new_device)


async def test_adopted_during_outage_public_last(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    new_device: ProtectAdoptableDeviceModel,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A device found by the private refresh waits for the public API."""
    await init_entry(hass, ufp, [])
    _add_private_device(ufp, new_device)
    await _pass_time(hass, freezer, SCAN_INTERVAL)
    assert not _has_entities(entity_registry, new_device)

    await _send_public(hass, ufp, new_device)
    assert _has_entities(entity_registry, new_device)


async def test_device_missing_in_public_api(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    new_device: ProtectAdoptableDeviceModel,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A device does not wait forever for the public API."""
    await init_entry(hass, ufp, [])
    await adopt_devices(hass, ufp, [new_device], known_publicly=False)
    assert not _has_entities(entity_registry, new_device)

    await _pass_time(hass, freezer, timedelta(seconds=PUBLIC_DEVICE_TIMEOUT + 1))
    assert _has_entities(entity_registry, new_device)

    # Too late to matter.
    await _send_public(hass, ufp, new_device)
    assert "does not generate unique IDs" not in caplog.text


async def test_sensor_not_announced_yet(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    sensor_all: Sensor,
) -> None:
    """A sensor waits while the library knows it but still lacks its capabilities."""
    await init_entry(hass, ufp, [])
    sensor_all._api = ufp.api
    add_public_device(ufp, sensor_all)
    await adopt_devices(hass, ufp, [sensor_all], known_publicly=False)
    assert not _has_entities(entity_registry, sensor_all)

    await _send_public(hass, ufp, sensor_all)
    assert _has_entities(entity_registry, sensor_all)


async def test_public_device_removed_before_adoption(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    light: Light,
) -> None:
    """A device that the public API removed again does not count as announced."""
    await init_entry(hass, ufp, [])
    light._api = ufp.api
    await _send_public(hass, ufp, light)
    public = ufp.api.public_bootstrap.lights.pop(light.id)
    ufp.devices_ws_subscription(
        Mock(action=WSAction.REMOVE, changed_data={}, new_obj=None, old_obj=public)
    )

    await adopt_devices(hass, ufp, [light], known_publicly=False)
    assert not _has_entities(entity_registry, light)


async def test_unadopted_device_not_offered(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    light: Light,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A device waiting for adoption gets no entities from either API."""
    await init_entry(hass, ufp, [])
    light.is_adopted = False
    _add_private_device(ufp, light)
    await _send_public(hass, ufp, light)
    await _pass_time(hass, freezer, SCAN_INTERVAL)
    await _pass_time(hass, freezer, timedelta(seconds=PUBLIC_DEVICE_TIMEOUT + 1))
    assert not _has_entities(entity_registry, light)


@pytest.mark.parametrize("removed", [False, True])
async def test_device_gone_while_waiting(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    light: Light,
    freezer: FrozenDateTimeFactory,
    removed: bool,
) -> None:
    """A device removed or unadopted while it waits is not offered."""
    await init_entry(hass, ufp, [])
    light._api = ufp.api
    await adopt_devices(hass, ufp, [light], known_publicly=False)
    if removed:
        await remove_entities(hass, ufp, [light])
    else:
        light.is_adopted = False

    await _pass_time(hass, freezer, timedelta(seconds=PUBLIC_DEVICE_TIMEOUT + 1))
    assert not _has_entities(entity_registry, light)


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


async def test_known_devices_not_offered_by_refresh(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    new_device: ProtectAdoptableDeviceModel,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The periodic refresh adds nothing for the devices known since setup."""
    await init_entry(hass, ufp, [new_device], regenerate_ids=False)
    entity_ids = hass.states.async_entity_ids()

    await _pass_time(hass, freezer, SCAN_INTERVAL)
    await _pass_time(hass, freezer, timedelta(seconds=PUBLIC_DEVICE_TIMEOUT + 1))
    assert hass.states.async_entity_ids() == entity_ids
    assert "does not generate unique IDs" not in caplog.text


async def test_device_announced_during_setup(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    light: Light,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A device adopted before the platforms are set up is added once."""
    prime = ufp.api.update_public.side_effect

    async def update_public() -> None:
        _add_private_device(ufp, light)
        ufp.ws_msg(Mock(changed_data={}, old_obj=None, new_obj=light))
        await prime()

    ufp.api.update_public = AsyncMock(side_effect=update_public)
    await init_entry(hass, ufp, [])
    assert_entity_counts(hass, Platform.LIGHT, 1, 1)

    await _send_public(hass, ufp, light)
    assert_entity_counts(hass, Platform.LIGHT, 1, 1)
    assert "does not generate unique IDs" not in caplog.text


async def test_adopt_button_removed_on_readoption(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    light: Light,
) -> None:
    """A known device that was unadopted loses its adopt button on adoption."""
    await init_entry(hass, ufp, [light], regenerate_ids=False)
    light.is_adopted = False
    light.can_adopt = True
    ufp.ws_msg(Mock(changed_data={}, old_obj=None, new_obj=light))
    await hass.async_block_till_done()
    assert entity_registry.async_get_entity_id(
        "button", "unifiprotect", f"{light.mac}_adopt"
    )

    await adopt_devices(hass, ufp, [light], fully_adopt=True)
    assert not entity_registry.async_get_entity_id(
        "button", "unifiprotect", f"{light.mac}_adopt"
    )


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
