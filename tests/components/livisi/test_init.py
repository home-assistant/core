"""Test the LIVISI Smart Home integration setup."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import MagicMock, call, patch

from freezegun.api import FrozenDateTimeFactory
from livisi import (
    LIVISI_EVENT_STATE_CHANGED,
    LivisiConnection,
    LivisiController,
    LivisiDevice,
    LivisiException,
    LivisiWebsocketEvent,
    WrongCredentialException,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
)
from homeassistant.components.livisi.const import (
    DEVICE_POLLING_DELAY,
    DOMAIN,
    IS_OPEN,
    LIVISI_REACHABILITY_CHANGE,
    ON_STATE,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send

from . import CONTROLLER, VALID_CONFIG


def _device(
    device_id: str,
    device_type: str,
    name: str,
    capabilities: dict[str, str],
    *,
    tags: dict[str, str] | None = None,
    capability_config: dict[str, dict] | None = None,
) -> LivisiDevice:
    """Create a LIVISI device."""
    return LivisiDevice(
        id=device_id,
        type=device_type,
        tags=tags or {},
        config={"name": name},
        state={},
        manufacturer="LIVISI",
        version="1.0",
        cls="",
        product="",
        desc="",
        capabilities=capabilities,
        capability_config=capability_config or {},
        room="Living room",
        battery_low=False,
        update_available=False,
        updated=False,
        unreachable=False,
    )


DEVICES = [
    _device(
        "window-device",
        "WDS",
        "Window",
        {"WindowDoorSensor": "window-capability"},
        tags={"typeCategory": "TCDoorId"},
    ),
    _device(
        "switch-device",
        "PSS",
        "Socket",
        {"SwitchActuator": "switch-capability"},
    ),
    _device(
        "climate-device",
        "VRCC",
        "Climate",
        {
            "RoomSetpoint": "setpoint-capability",
            "RoomTemperature": "temperature-capability",
            "RoomHumidity": "humidity-capability",
        },
        capability_config={
            "RoomSetpoint": {"minTemperature": 6.0, "maxTemperature": 30.0}
        },
    ),
]

VALUES = {
    ("window-capability", "isOpen"): False,
    ("switch-capability", ON_STATE): True,
    ("setpoint-capability", "pointTemperature"): 21.0,
    ("setpoint-capability", "setpointTemperature"): 21.0,
    ("temperature-capability", "temperature"): 20.0,
    ("humidity-capability", "humidity"): 45,
}


def _fire_poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Start the next device poll."""
    freezer.tick(timedelta(seconds=DEVICE_POLLING_DELAY))
    async_fire_time_changed(hass)


async def _async_poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Run the next device poll and wait for its updates."""
    _fire_poll(hass, freezer)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("controller", "target_temperature_property"),
    [
        pytest.param(CONTROLLER, "pointTemperature", id="classic"),
        pytest.param(
            replace(CONTROLLER, controller_type="Avatar", is_v1=False, is_v2=True),
            "setpointTemperature",
            id="avatar",
        ),
    ],
)
async def test_setup_entities_and_unload(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    controller: LivisiController,
    target_temperature_property: str,
) -> None:
    """Test setup with the LIVISI 1.0 API and unload cleanup."""
    listener_started = asyncio.Event()

    def get_value(capability: str, property_name: str) -> bool | float | int:
        return VALUES[(capability, property_name)]

    async def listen_for_events(*_args: object) -> None:
        listener_started.set()
        await asyncio.Future()

    connection = MagicMock(spec=LivisiConnection)
    connection.controller = controller
    connection.async_get_devices.return_value = DEVICES
    connection.async_get_value.side_effect = get_value
    connection.async_set_state.return_value = True
    connection.listen_for_events.side_effect = listen_for_events

    config_entry = MockConfigEntry(domain=DOMAIN, data=VALID_CONFIG)
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.livisi.coordinator.livisi_connect",
        return_value=connection,
    ) as connect:
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    connect.assert_awaited_once_with("1.1.1.1", "test")

    binary_sensor_id = entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, DOMAIN, "window-device"
    )
    switch_id = entity_registry.async_get_entity_id(
        Platform.SWITCH, DOMAIN, "switch-device"
    )
    climate_id = entity_registry.async_get_entity_id(
        Platform.CLIMATE, DOMAIN, "climate-device"
    )
    assert binary_sensor_id is not None
    assert switch_id is not None
    assert climate_id is not None
    assert hass.states.is_state(binary_sensor_id, STATE_OFF)
    assert hass.states.is_state(switch_id, STATE_ON)

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: switch_id},
        blocking=True,
    )
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: switch_id},
        blocking=True,
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: climate_id, ClimateServiceArgument.TEMPERATURE: 22.0},
        blocking=True,
    )
    connection.async_set_state.assert_has_awaits(
        [
            call("switch-capability", key=ON_STATE, value=False),
            call("switch-capability", key=ON_STATE, value=True),
            call(
                "setpoint-capability",
                key=target_temperature_property,
                value=22.0,
            ),
        ]
    )
    connection.async_set_state.return_value = False
    with pytest.raises(HomeAssistantError, match="Failed to set temperature"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: climate_id, ClimateServiceArgument.TEMPERATURE: 22.0},
            blocking=True,
        )
    connection.async_set_state.return_value = True

    async with asyncio.timeout(1):
        await listener_started.wait()
    on_data = connection.listen_for_events.await_args.args[0]

    on_data(
        LivisiWebsocketEvent(
            namespace="core.RWE",
            type=LIVISI_EVENT_STATE_CHANGED,
            source="switch-capability",
            timestamp=None,
            properties=None,
        )
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(switch_id, STATE_ON)

    connection.async_get_devices.return_value = [DEVICES[0], DEVICES[2]]
    await _async_poll(hass, freezer)
    assert hass.states.is_state(switch_id, STATE_UNAVAILABLE)

    connection.async_get_devices.return_value = DEVICES
    await _async_poll(hass, freezer)
    assert hass.states.is_state(switch_id, STATE_ON)

    on_data(
        LivisiWebsocketEvent(
            namespace="core.RWE",
            type=LIVISI_EVENT_STATE_CHANGED,
            source="switch-capability",
            timestamp=None,
            properties={ON_STATE: False},
        )
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(switch_id, STATE_OFF)

    on_data(
        LivisiWebsocketEvent(
            namespace="core.RWE",
            type=LIVISI_EVENT_STATE_CHANGED,
            source="window-device",
            timestamp=None,
            properties={"isReachable": False},
        )
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(binary_sensor_id, STATE_UNAVAILABLE)

    on_data(
        LivisiWebsocketEvent(
            namespace="core.RWE",
            type=LIVISI_EVENT_STATE_CHANGED,
            source="window-capability",
            timestamp=None,
            properties={IS_OPEN: True},
        )
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(binary_sensor_id, STATE_ON)

    on_close = connection.listen_for_events.await_args.args[1]
    await on_close()
    await hass.async_block_till_done()
    assert hass.states.is_state(binary_sensor_id, STATE_UNAVAILABLE)
    assert hass.states.is_state(switch_id, STATE_UNAVAILABLE)
    assert hass.states.is_state(climate_id, STATE_UNAVAILABLE)

    await _async_poll(hass, freezer)
    assert hass.states.is_state(binary_sensor_id, STATE_OFF)
    assert hass.states.is_state(switch_id, STATE_ON)
    assert not hass.states.is_state(climate_id, STATE_UNAVAILABLE)

    on_data(
        LivisiWebsocketEvent(
            namespace="core.RWE",
            type=LIVISI_EVENT_STATE_CHANGED,
            source="switch-device",
            timestamp=None,
            properties={"isReachable": False},
        )
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(switch_id, STATE_UNAVAILABLE)

    on_data(
        LivisiWebsocketEvent(
            namespace="core.RWE",
            type=LIVISI_EVENT_STATE_CHANGED,
            source="climate-device",
            timestamp=None,
            properties={"isReachable": False},
        )
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(climate_id, STATE_UNAVAILABLE)

    on_data(
        LivisiWebsocketEvent(
            namespace="core.RWE",
            type=LIVISI_EVENT_STATE_CHANGED,
            source="setpoint-capability",
            timestamp=None,
            properties={target_temperature_property: 23.0},
        )
    )
    await hass.async_block_till_done()
    climate_state = hass.states.get(climate_id)
    assert climate_state is not None
    assert (
        climate_state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 23.0
    )
    assert climate_state.state != STATE_UNAVAILABLE

    on_data(
        LivisiWebsocketEvent(
            namespace="core.RWE",
            type=LIVISI_EVENT_STATE_CHANGED,
            source="climate-device",
            timestamp=None,
            properties={"isReachable": False},
        )
    )
    await hass.async_block_till_done()

    on_data(
        LivisiWebsocketEvent(
            namespace="core.RWE",
            type=LIVISI_EVENT_STATE_CHANGED,
            source="humidity-capability",
            timestamp=None,
            properties={"humidity": 50},
        )
    )
    await hass.async_block_till_done()
    climate_state = hass.states.get(climate_id)
    assert climate_state is not None
    assert climate_state.attributes[ClimateEntityStateAttribute.CURRENT_HUMIDITY] == 50
    assert climate_state.state != STATE_UNAVAILABLE

    on_data(
        LivisiWebsocketEvent(
            namespace="core.RWE",
            type=LIVISI_EVENT_STATE_CHANGED,
            source="temperature-capability",
            timestamp=None,
            properties={"temperature": 20.5},
        )
    )
    await hass.async_block_till_done()
    assert not hass.states.is_state(climate_id, STATE_UNAVAILABLE)

    connection.async_get_devices.side_effect = LivisiException
    await _async_poll(hass, freezer)
    assert hass.states.is_state(binary_sensor_id, STATE_UNAVAILABLE)
    assert hass.states.is_state(climate_id, STATE_UNAVAILABLE)

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED
    connection.close.assert_awaited_once_with()


@pytest.mark.parametrize(
    ("device", "platform"),
    [
        pytest.param(DEVICES[0], Platform.BINARY_SENSOR, id="binary-sensor"),
        pytest.param(DEVICES[1], Platform.SWITCH, id="switch"),
        pytest.param(DEVICES[2], Platform.CLIMATE, id="climate"),
    ],
)
async def test_state_read_failure_recovery(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    device: LivisiDevice,
    platform: Platform,
) -> None:
    """Test recovery from state read failures."""
    connection = MagicMock(spec=LivisiConnection)
    connection.controller = CONTROLLER
    connection.async_get_devices.return_value = [device]
    connection.async_get_value.side_effect = LivisiException

    config_entry = MockConfigEntry(domain=DOMAIN, data=VALID_CONFIG)
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.livisi.coordinator.livisi_connect",
        return_value=connection,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(platform, DOMAIN, device.id)
    assert entity_id is not None
    assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)

    connection.async_get_value.side_effect = None
    connection.async_get_value.return_value = True
    await _async_poll(hass, freezer)
    assert not hass.states.is_state(entity_id, STATE_UNAVAILABLE)

    connection.async_get_devices.return_value = [replace(device, unreachable=True)]
    await _async_poll(hass, freezer)
    assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)

    connection.async_get_devices.return_value = [device]
    connection.async_get_value.side_effect = LivisiException
    await _async_poll(hass, freezer)
    assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)

    connection.async_get_value.side_effect = None
    connection.async_get_value.return_value = True
    await _async_poll(hass, freezer)
    assert not hass.states.is_state(entity_id, STATE_UNAVAILABLE)

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()


async def test_unreachable_event_during_refresh(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an unreachable event takes precedence over an older device poll."""
    refresh_started = asyncio.Event()
    finish_refresh = asyncio.Event()

    connection = MagicMock(spec=LivisiConnection)
    connection.controller = CONTROLLER
    connection.async_get_devices.return_value = [DEVICES[1]]
    connection.async_get_value.return_value = True

    config_entry = MockConfigEntry(domain=DOMAIN, data=VALID_CONFIG)
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.livisi.coordinator.livisi_connect",
        return_value=connection,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    switch_id = entity_registry.async_get_entity_id(
        Platform.SWITCH, DOMAIN, "switch-device"
    )
    assert switch_id is not None
    on_data = connection.listen_for_events.await_args.args[0]

    async def delayed_get_devices() -> list[LivisiDevice]:
        refresh_started.set()
        await finish_refresh.wait()
        return [DEVICES[1]]

    connection.async_get_devices.side_effect = delayed_get_devices
    _fire_poll(hass, freezer)
    await refresh_started.wait()

    on_data(
        LivisiWebsocketEvent(
            namespace="core.RWE",
            type=LIVISI_EVENT_STATE_CHANGED,
            source="switch-device",
            timestamp=None,
            properties={"isReachable": False},
        )
    )
    assert hass.states.is_state(switch_id, STATE_UNAVAILABLE)

    state_read_count = connection.async_get_value.await_count
    finish_refresh.set()
    await hass.async_block_till_done()

    assert connection.async_get_value.await_count == state_read_count
    assert hass.states.is_state(switch_id, STATE_UNAVAILABLE)

    connection.async_get_devices.side_effect = None
    connection.async_get_devices.return_value = [DEVICES[1]]
    await _async_poll(hass, freezer)

    assert connection.async_get_value.await_count == state_read_count + 1
    assert not hass.states.is_state(switch_id, STATE_UNAVAILABLE)

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()


async def test_climate_target_temperature_read_failure_recovery(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failed target temperature read keeps recovery pending."""
    values = VALUES.copy()
    del values[("setpoint-capability", "pointTemperature")]

    def get_value(capability: str, property_name: str) -> bool | float | int:
        if (capability, property_name) not in values:
            raise LivisiException
        return values[(capability, property_name)]

    connection = MagicMock(spec=LivisiConnection)
    connection.controller = CONTROLLER
    connection.async_get_devices.return_value = [DEVICES[2]]
    connection.async_get_value.side_effect = get_value

    config_entry = MockConfigEntry(domain=DOMAIN, data=VALID_CONFIG)
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.livisi.coordinator.livisi_connect",
        return_value=connection,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    climate_id = entity_registry.async_get_entity_id(
        Platform.CLIMATE, DOMAIN, "climate-device"
    )
    assert climate_id is not None
    assert hass.states.is_state(climate_id, STATE_UNAVAILABLE)

    await _async_poll(hass, freezer)
    assert hass.states.is_state(climate_id, STATE_UNAVAILABLE)

    values[("setpoint-capability", "pointTemperature")] = 21.0
    await _async_poll(hass, freezer)
    climate_state = hass.states.get(climate_id)
    assert climate_state is not None
    assert climate_state.state != STATE_UNAVAILABLE
    assert (
        climate_state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 21.0
    )

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("device", "platform", "domain", "service", "service_data"),
    [
        pytest.param(
            DEVICES[1],
            Platform.SWITCH,
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {},
            id="on",
        ),
        pytest.param(
            DEVICES[1],
            Platform.SWITCH,
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {},
            id="off",
        ),
        pytest.param(
            DEVICES[2],
            Platform.CLIMATE,
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 22.0},
            id="set-temperature",
        ),
    ],
)
async def test_failed_command_recovery(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    device: LivisiDevice,
    platform: Platform,
    domain: str,
    service: str,
    service_data: dict[str, float],
) -> None:
    """Test a poll restores availability after a rejected command."""

    def get_value(capability: str, property_name: str) -> bool | float | int:
        return VALUES[(capability, property_name)]

    connection = MagicMock(spec=LivisiConnection)
    connection.controller = CONTROLLER
    connection.async_get_devices.return_value = [device]
    connection.async_get_value.side_effect = get_value
    connection.async_set_state.return_value = False

    config_entry = MockConfigEntry(domain=DOMAIN, data=VALID_CONFIG)
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.livisi.coordinator.livisi_connect",
        return_value=connection,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(platform, DOMAIN, device.id)
    assert entity_id is not None

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            domain,
            service,
            {TargetKey.ENTITY_ID: entity_id, **service_data},
            blocking=True,
        )

    await _async_poll(hass, freezer)
    assert not hass.states.is_state(entity_id, STATE_UNAVAILABLE)

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()


async def test_new_unreachable_event_wins_over_recovery(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a stale recovery cannot override a newer unreachable event."""
    recovery_started = asyncio.Event()
    finish_recovery = asyncio.Event()
    recovery_finished = asyncio.Event()

    connection = MagicMock(spec=LivisiConnection)
    connection.controller = CONTROLLER
    connection.async_get_devices.return_value = [DEVICES[1]]
    connection.async_get_value.return_value = True

    config_entry = MockConfigEntry(domain=DOMAIN, data=VALID_CONFIG)
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.livisi.coordinator.livisi_connect",
        return_value=connection,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    switch_id = entity_registry.async_get_entity_id(
        Platform.SWITCH, DOMAIN, "switch-device"
    )
    assert switch_id is not None
    on_data = connection.listen_for_events.await_args.args[0]

    connection.async_get_devices.return_value = [replace(DEVICES[1], unreachable=True)]
    await _async_poll(hass, freezer)
    assert hass.states.is_state(switch_id, STATE_UNAVAILABLE)

    async def delayed_get_value(capability: str, property_name: str) -> bool:
        recovery_started.set()
        try:
            await finish_recovery.wait()
        except asyncio.CancelledError:
            return True
        finally:
            recovery_finished.set()
        return True

    connection.async_get_value.side_effect = delayed_get_value
    connection.async_get_devices.return_value = [DEVICES[1]]
    _fire_poll(hass, freezer)
    await recovery_started.wait()

    poll_count = connection.async_get_devices.await_count
    recovery_call_count = connection.async_get_value.await_count
    _fire_poll(hass, freezer)
    assert connection.async_get_devices.await_count == poll_count + 1
    assert connection.async_get_value.await_count == recovery_call_count

    on_data(
        LivisiWebsocketEvent(
            namespace="core.RWE",
            type=LIVISI_EVENT_STATE_CHANGED,
            source="switch-device",
            timestamp=None,
            properties={"isReachable": False},
        )
    )
    async with asyncio.timeout(1):
        await recovery_finished.wait()
    await hass.async_block_till_done()
    assert hass.states.is_state(switch_id, STATE_UNAVAILABLE)

    recovery_call_count = connection.async_get_value.await_count
    async_dispatcher_send(
        hass,
        f"{LIVISI_REACHABILITY_CHANGE}_switch-device",
        True,
        0,
    )
    await hass.async_block_till_done()
    assert connection.async_get_value.await_count == recovery_call_count
    assert hass.states.is_state(switch_id, STATE_UNAVAILABLE)

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("exception", "expected_state", "expected_reauth_flows"),
    [
        pytest.param(
            WrongCredentialException(),
            ConfigEntryState.SETUP_ERROR,
            1,
            id="wrong-credentials",
        ),
        pytest.param(
            LivisiException(),
            ConfigEntryState.SETUP_RETRY,
            0,
            id="connection-error",
        ),
    ],
)
async def test_setup_error(
    hass: HomeAssistant,
    exception: LivisiException,
    expected_state: ConfigEntryState,
    expected_reauth_flows: int,
) -> None:
    """Test setup errors."""
    config_entry = MockConfigEntry(domain=DOMAIN, data=VALID_CONFIG)
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.livisi.coordinator.livisi_connect",
        side_effect=exception,
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is expected_state
    assert (
        len(list(config_entry.async_get_active_flows(hass, {SOURCE_REAUTH})))
        == expected_reauth_flows
    )


async def test_unreachable_devices_ignore_cached_state(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test cached state does not make unreachable devices available."""
    connection = MagicMock(spec=LivisiConnection)
    connection.controller = CONTROLLER
    connection.async_get_devices.return_value = [
        replace(device, unreachable=True) for device in DEVICES
    ]

    def get_value(capability: str, property_name: str) -> bool | float | int:
        return VALUES[(capability, property_name)]

    connection.async_get_value.side_effect = get_value

    config_entry = MockConfigEntry(domain=DOMAIN, data=VALID_CONFIG)
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.livisi.coordinator.livisi_connect",
        return_value=connection,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    for platform, unique_id in (
        (Platform.BINARY_SENSOR, "window-device"),
        (Platform.SWITCH, "switch-device"),
        (Platform.CLIMATE, "climate-device"),
    ):
        entity_id = entity_registry.async_get_entity_id(platform, DOMAIN, unique_id)
        assert entity_id is not None
        assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
