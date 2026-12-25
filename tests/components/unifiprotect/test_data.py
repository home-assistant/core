"""Test how UniFi Protect finds devices that its websocket did not announce."""

from collections.abc import Callable
from unittest.mock import AsyncMock, Mock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator
from uiprotect.data import (
    Camera,
    DeviceState,
    Light,
    ProtectAdoptableDeviceModel,
    PTZPatrol,
    Sensor,
    SensorFeatureCapability,
)
from uiprotect.exceptions import ClientError

from homeassistant.components.unifiprotect import SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from .conftest import MockUFPFixture
from .utils import add_device, adopt_devices, init_entry, make_public_sensor


@pytest.fixture(
    name="device",
    params=["doorbell", "ptz_camera", "light", "chime", "sensor_all", "viewer"],
)
def device_fixture(request: pytest.FixtureRequest) -> ProtectAdoptableDeviceModel:
    """Return a device of each family."""
    device: ProtectAdoptableDeviceModel = request.getfixturevalue(request.param)
    return device


async def _poll(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    freezer: FrozenDateTimeFactory,
    during: Callable[[], None] | None = None,
    error: Exception | None = None,
) -> None:
    """Let the periodic refresh run, with something that happens meanwhile."""

    async def update() -> None:
        if during is not None:
            during()
        if error is not None:
            raise error

    ufp.api.update = AsyncMock(side_effect=update)
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    ufp.api.update.assert_awaited_once()


def _unique_ids(
    entity_registry: er.EntityRegistry, device: ProtectAdoptableDeviceModel
) -> set[str]:
    """Return the unique ids of a device's entities."""
    return {
        entity.unique_id
        for entity in entity_registry.entities.values()
        if entity.unique_id.startswith(device.mac)
    }


async def test_device_adopted_during_outage(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    device: ProtectAdoptableDeviceModel,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The second poll that finds an unknown device adds it, once."""
    await init_entry(hass, ufp, [])
    add_device(ufp.api.bootstrap, device, False)
    if isinstance(device, Sensor):
        ufp.api.public_bootstrap.sensors[device.id] = make_public_sensor(device)

    await _poll(hass, ufp, freezer)
    assert not _unique_ids(entity_registry, device)
    await _poll(hass, ufp, freezer)
    unique_ids = _unique_ids(entity_registry, device)
    assert unique_ids

    await _poll(hass, ufp, freezer)
    assert _unique_ids(entity_registry, device) == unique_ids
    assert "does not generate unique IDs" not in caplog.text


async def test_sensor_waits_for_capabilities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    sensor_all: Sensor,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A sensor is added once the public API knows it and it is connected."""
    await init_entry(hass, ufp, [])
    add_device(ufp.api.bootstrap, sensor_all, False)
    await _poll(hass, ufp, freezer)
    await _poll(hass, ufp, freezer)
    assert not _unique_ids(entity_registry, sensor_all)

    sensors = ufp.api.public_bootstrap.sensors
    sensors[sensor_all.id] = make_public_sensor(
        sensor_all, state=DeviceState.DISCONNECTED, capabilities=set()
    )
    await _poll(hass, ufp, freezer)
    await _poll(hass, ufp, freezer)
    assert not _unique_ids(entity_registry, sensor_all)

    sensors[sensor_all.id] = make_public_sensor(
        sensor_all,
        state=DeviceState.CONNECTED,
        capabilities={SensorFeatureCapability.MOTION},
    )
    await _poll(hass, ufp, freezer)
    assert not _unique_ids(entity_registry, sensor_all)
    await _poll(hass, ufp, freezer)
    unique_ids = _unique_ids(entity_registry, sensor_all)
    assert f"{sensor_all.mac}_motion" in unique_ids
    assert f"{sensor_all.mac}_temperature" not in unique_ids


async def test_failed_poll_starts_over(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    light: Light,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Two polls in a row have to find a device."""
    await init_entry(hass, ufp, [])
    add_device(ufp.api.bootstrap, light, False)
    await _poll(hass, ufp, freezer)
    await _poll(hass, ufp, freezer, error=ClientError())
    await _poll(hass, ufp, freezer)
    assert not _unique_ids(entity_registry, light)
    await _poll(hass, ufp, freezer)
    assert _unique_ids(entity_registry, light)


async def test_known_device_is_not_added_again(
    hass: HomeAssistant,
    ufp: MockUFPFixture,
    light: Light,
    ptz_camera: Camera,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The devices of the setup and of the websocket are known."""
    await init_entry(hass, ufp, [light])
    add_device(ufp.api.bootstrap, ptz_camera, False)
    # The poll can run before the message that completes an adoption.
    await _poll(hass, ufp, freezer)
    await adopt_devices(hass, ufp, [ptz_camera])
    await _poll(hass, ufp, freezer)
    await _poll(hass, ufp, freezer)
    assert "does not generate unique IDs" not in caplog.text


async def test_device_removed_during_poll(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    light: Light,
    freezer: FrozenDateTimeFactory,
) -> None:
    """An outdated answer does not bring back a removed device."""
    await init_entry(hass, ufp, [light], regenerate_ids=False)
    removed = Mock(changed_data={}, old_obj=light, new_obj=None)
    added = Mock(changed_data={}, old_obj=None, new_obj=light)

    await _poll(hass, ufp, freezer, during=lambda: ufp.ws_msg(removed))
    assert not _unique_ids(entity_registry, light)

    def add_and_remove() -> None:
        ufp.ws_msg(added)
        ufp.ws_msg(removed)

    await _poll(hass, ufp, freezer, during=add_and_remove)
    assert not _unique_ids(entity_registry, light)

    # Only two polls in a row count.
    await _poll(hass, ufp, freezer, during=ufp.api.bootstrap.lights.clear)
    add_device(ufp.api.bootstrap, light, False)
    await _poll(hass, ufp, freezer)
    assert not _unique_ids(entity_registry, light)


async def test_removed_device_adopted_again_during_outage(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    light: Light,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A device that was removed before is found again."""
    await init_entry(hass, ufp, [light], regenerate_ids=False)
    ufp.ws_msg(Mock(changed_data={}, old_obj=light, new_obj=None))
    await hass.async_block_till_done()
    assert not _unique_ids(entity_registry, light)

    del ufp.api.bootstrap.lights[light.id]
    await _poll(hass, ufp, freezer)
    assert not _unique_ids(entity_registry, light)

    add_device(ufp.api.bootstrap, light, False)
    await _poll(hass, ufp, freezer)
    assert not _unique_ids(entity_registry, light)
    await _poll(hass, ufp, freezer)
    assert _unique_ids(entity_registry, light)


async def test_device_adopted_again_with_new_id_during_outage(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    light: Light,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The entities belong to the mac, so a new id does not add them again."""
    await init_entry(hass, ufp, [light])
    unique_ids = _unique_ids(entity_registry, light)
    del ufp.api.bootstrap.lights[light.id]
    new_light = light.model_copy(update={"id": "new_id"})
    add_device(ufp.api.bootstrap, new_light, False)

    await _poll(hass, ufp, freezer)
    await _poll(hass, ufp, freezer)
    assert _unique_ids(entity_registry, light) == unique_ids
    assert "does not generate unique IDs" not in caplog.text


async def test_deleted_device_adopted_again_during_outage(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    light: Light,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A device that the user deleted is found again."""
    await async_setup_component(hass, "config", {})
    await init_entry(hass, ufp, [light])
    del ufp.api.bootstrap.lights[light.id]
    device_entry = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, light.mac), ufp.entry.entry_id
    )
    assert device_entry
    client = await hass_ws_client(hass)
    response = await client.remove_device(device_entry.id)
    assert response["success"]
    assert not _unique_ids(entity_registry, light)

    add_device(ufp.api.bootstrap, light, False)
    await _poll(hass, ufp, freezer)
    await _poll(hass, ufp, freezer)
    assert _unique_ids(entity_registry, light)


async def test_ptz_camera_gone_while_patrols_load(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ufp: MockUFPFixture,
    ptz_camera: Camera,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A PTZ camera is not added when it is gone once its patrols are loaded."""
    await init_entry(hass, ufp, [])

    async def get_ptz_patrols() -> list[PTZPatrol]:
        # An outdated answer of a refresh replaces the bootstrap.
        del ufp.api.bootstrap.cameras[ptz_camera.id]
        return []

    ptz_camera._api = ufp.api
    ptz_camera.get_ptz_patrols.side_effect = get_ptz_patrols
    await adopt_devices(hass, ufp, [ptz_camera])
    ptz_camera.get_ptz_patrols.assert_awaited_once_with()
    assert not _unique_ids(entity_registry, ptz_camera)

    # It is found again when it was not removed.
    ptz_camera.get_ptz_patrols.side_effect = None
    add_device(ufp.api.bootstrap, ptz_camera, False)
    await _poll(hass, ufp, freezer)
    await _poll(hass, ufp, freezer)
    assert _unique_ids(entity_registry, ptz_camera)
