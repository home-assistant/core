"""Test how UniFi Protect offers new devices to its platforms."""

from unittest.mock import AsyncMock, Mock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from uiprotect.data import (
    Camera,
    Chime,
    Light,
    ProtectAdoptableDeviceModel,
    PTZPatrol,
    Sensor,
    WSAction,
)

from homeassistant.components.unifiprotect import SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import MockUFPFixture
from .utils import (
    add_device,
    adopt_devices,
    init_entry,
    make_public_light,
    make_public_sensor,
    public_device_ws_message,
)


@pytest.fixture(name="device", params=["light", "sensor_all", "doorbell", "chime"])
def device_fixture(
    request: pytest.FixtureRequest, ufp: MockUFPFixture
) -> ProtectAdoptableDeviceModel:
    """Return a device of each family that has entities on several platforms."""
    device: ProtectAdoptableDeviceModel = request.getfixturevalue(request.param)
    device._api = ufp.api
    if isinstance(device, Sensor):
        ufp.api.public_bootstrap.sensors[device.id] = make_public_sensor(device)
    return device


async def _refresh(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Let the periodic refresh run."""
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


def _unique_ids(
    entity_registry: er.EntityRegistry, device: ProtectAdoptableDeviceModel
) -> set[str]:
    """Return the unique ids of a device's entities."""
    return {
        entity.unique_id
        for entity in entity_registry.entities.values()
        if entity.unique_id.startswith(device.mac)
    }


async def test_devices_adopted_during_outage(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    light: Light,
    doorbell: Camera,
    chime: Chime,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The refresh adds the devices that no websocket message announced."""
    await init_entry(hass, ufp, [])
    for device in (light, doorbell, chime):
        add_device(ufp.api.bootstrap, device, False)

    await _refresh(hass, freezer)
    for device in (light, doorbell, chime):
        assert _unique_ids(entity_registry, device)


async def test_device_announced_again(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    device: ProtectAdoptableDeviceModel,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A restarted console announces its devices again, which adds nothing."""
    await init_entry(hass, ufp, [])
    await adopt_devices(hass, ufp, [device])
    unique_ids = _unique_ids(entity_registry, device)
    assert unique_ids

    await adopt_devices(hass, ufp, [device])
    assert _unique_ids(entity_registry, device) == unique_ids
    assert "does not generate unique IDs" not in caplog.text


@pytest.mark.parametrize("announced_by", ["add", "update", "resync"])
async def test_sensor_capabilities_arrive_later(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    sensor_all: Sensor,
    announced_by: str,
) -> None:
    """The entities of a capability are added once the public API reports it."""
    await init_entry(hass, ufp, [])
    sensor_all._api = ufp.api
    sensors = ufp.api.public_bootstrap.sensors
    sensors[sensor_all.id] = make_public_sensor(sensor_all, capabilities=set())
    await adopt_devices(hass, ufp, [sensor_all])
    unique_ids = _unique_ids(entity_registry, sensor_all)
    assert unique_ids
    assert f"{sensor_all.mac}_motion" not in unique_ids

    sensors[sensor_all.id] = public = make_public_sensor(sensor_all)
    if announced_by == "add":
        ufp.devices_ws_subscription(
            public_device_ws_message(public, action=WSAction.ADD)
        )
    elif announced_by == "update":
        ufp.devices_ws_subscription(
            public_device_ws_message(public, changed_data={"featureFlags": {}})
        )
    else:
        ufp.public_resync(success=True)
    await hass.async_block_till_done()
    assert _unique_ids(entity_registry, sensor_all) > unique_ids
    assert f"{sensor_all.mac}_motion" in _unique_ids(entity_registry, sensor_all)


async def test_sensor_adopted_before_public_api_has_it(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    sensor_all: Sensor,
) -> None:
    """Only the entities that depend on a capability wait for the public API."""
    await init_entry(hass, ufp, [])
    sensor_all._api = ufp.api
    sensor_all.is_adopted = False
    sensor_all.can_adopt = True
    ufp.ws_msg(Mock(changed_data={}, old_obj=None, new_obj=sensor_all))
    await hass.async_block_till_done()
    assert _unique_ids(entity_registry, sensor_all) == {f"{sensor_all.mac}_adopt"}

    await adopt_devices(hass, ufp, [sensor_all], fully_adopt=True)
    unique_ids = _unique_ids(entity_registry, sensor_all)
    assert f"{sensor_all.mac}_adopt" not in unique_ids
    assert f"{sensor_all.mac}_reboot" in unique_ids
    assert f"{sensor_all.mac}_motion" not in unique_ids
    assert f"{sensor_all.mac}_alarm" not in unique_ids


async def test_public_device_waits_for_adoption(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    light: Light,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A device that is announced before its adoption is added afterwards."""
    await init_entry(hass, ufp, [])
    light._api = ufp.api
    light.is_adopted = False
    light.can_adopt = True
    add_device(ufp.api.bootstrap, light, False)

    ufp.api.public_bootstrap.lights = {light.id: make_public_light(light)}
    ufp.devices_ws_subscription(
        public_device_ws_message(make_public_light(light), action=WSAction.ADD)
    )
    await _refresh(hass, freezer)
    assert not _unique_ids(entity_registry, light)

    light.is_adopted = True
    await _refresh(hass, freezer)
    assert _unique_ids(entity_registry, light)


async def test_adoptable_device_announced_again(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    light: Light,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The button to adopt a device is added once."""
    await init_entry(hass, ufp, [])
    light._api = ufp.api
    light.is_adopted = False
    light.can_adopt = True
    for _ in range(2):
        ufp.ws_msg(Mock(changed_data={}, old_obj=None, new_obj=light))
        await hass.async_block_till_done()

    assert _unique_ids(entity_registry, light) == {f"{light.mac}_adopt"}
    assert "does not generate unique IDs" not in caplog.text


@pytest.mark.parametrize("known_since_setup", [True, False])
async def test_device_removed_during_refresh(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    light: Light,
    freezer: FrozenDateTimeFactory,
    known_since_setup: bool,
) -> None:
    """A refresh does not bring back a device that was removed meanwhile."""
    await init_entry(
        hass, ufp, [light] if known_since_setup else [], regenerate_ids=False
    )
    if not known_since_setup:
        light._api = ufp.api
        await adopt_devices(hass, ufp, [light])
    assert _unique_ids(entity_registry, light)

    async def update() -> None:
        # The answer of the console is older than the message.
        ufp.ws_msg(Mock(changed_data={}, old_obj=light, new_obj=None))

    ufp.api.update = AsyncMock(side_effect=update)
    await _refresh(hass, freezer)
    assert not _unique_ids(entity_registry, light)

    # Neither does a late message of the public API.
    ufp.devices_ws_subscription(
        public_device_ws_message(make_public_light(light), action=WSAction.ADD)
    )
    await hass.async_block_till_done()
    assert not _unique_ids(entity_registry, light)

    await adopt_devices(hass, ufp, [light])
    assert _unique_ids(entity_registry, light)


async def test_removed_device_adopted_again_during_outage(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    light: Light,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A device that was removed before the refresh is added again by it."""
    await init_entry(hass, ufp, [light], regenerate_ids=False)
    del ufp.api.bootstrap.lights[light.id]
    ufp.ws_msg(Mock(changed_data={}, old_obj=light, new_obj=None))
    await hass.async_block_till_done()
    assert not _unique_ids(entity_registry, light)

    add_device(ufp.api.bootstrap, light, False)
    await _refresh(hass, freezer)
    assert _unique_ids(entity_registry, light)


async def test_refresh_does_not_offer_known_devices(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    ptz_camera: Camera,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The refresh does not request the patrols of a known PTZ camera again."""
    await init_entry(hass, ufp, [ptz_camera], regenerate_ids=False)
    ptz_camera.get_ptz_patrols.reset_mock()

    await _refresh(hass, freezer)
    ptz_camera.get_ptz_patrols.assert_not_awaited()


async def test_ptz_camera_removed_while_patrols_load(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    ptz_camera: Camera,
) -> None:
    """A PTZ camera is not added when it is gone once its patrols are loaded."""
    await init_entry(hass, ufp, [])
    ptz_camera._api = ufp.api

    async def get_ptz_patrols() -> list[PTZPatrol]:
        del ufp.api.bootstrap.cameras[ptz_camera.id]
        ufp.ws_msg(Mock(changed_data={}, old_obj=ptz_camera, new_obj=None))
        return []

    ptz_camera.get_ptz_patrols.side_effect = get_ptz_patrols
    await adopt_devices(hass, ufp, [ptz_camera])
    ptz_camera.get_ptz_patrols.assert_awaited_once_with()
    assert not _unique_ids(entity_registry, ptz_camera)
