"""Test the Z-Wave JS update entities."""

import asyncio
from copy import deepcopy
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    load_json_object_fixture,
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
)
from pytest_homeassistant.typing import WebSocketGenerator
from zwave_js_server.event import Event
from zwave_js_server.exceptions import FailedZWaveCommand
from zwave_js_server.model.driver.firmware import DriverFirmwareUpdateStatus
from zwave_js_server.model.node import Node
from zwave_js_server.model.node.firmware import NodeFirmwareUpdateStatus

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.components.update import (
    DOMAIN as UPDATE_DOMAIN,
    UpdateEntityStateAttribute,
    UpdateService,
)
from homeassistant.components.zwave_js.const import DOMAIN, ZWaveJSService
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
    CommonServiceArgument,
    EntityCategory,
    Platform,
    TargetKey,
)
from homeassistant.core import CoreState, HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

NODE_UPDATE_ENTITY = "update.z_wave_thermostat_firmware"
CONTROLLER_UPDATE_ENTITY = "update.z_stick_gen5_usb_controller_firmware"
SLEEPING_NODE_UPDATE_ENTITY = "update.tilt_shock_xs_sensor_firmware"
NODE_BETA_FIRMWARE_SWITCH = "switch.z_wave_thermostat_beta_firmware_updates"
CONTROLLER_BETA_FIRMWARE_SWITCH = (
    "switch.z_stick_gen5_usb_controller_beta_firmware_updates"
)
LATEST_VERSION_FIRMWARE = {
    "version": "11.2.4",
    "changelog": "blah 2",
    "channel": "stable",
    "files": [{"target": 0, "url": "https://example2.com", "integrity": "sha2"}],
    "downgrade": True,
    "normalizedVersion": "11.2.4",
    "device": {
        "manufacturerId": 1,
        "productType": 2,
        "productId": 3,
        "firmwareVersion": "0.4.4",
        "rfRegion": 1,
    },
}
FIRMWARE_UPDATES = {
    "updates": [
        {
            "version": "10.11.1",
            "changelog": "blah 1",
            "channel": "stable",
            "files": [
                {"target": 0, "url": "https://example1.com", "integrity": "sha1"}
            ],
            "downgrade": True,
            "normalizedVersion": "10.11.1",
            "device": {
                "manufacturerId": 1,
                "productType": 2,
                "productId": 3,
                "firmwareVersion": "0.4.4",
                "rfRegion": 1,
            },
        },
        LATEST_VERSION_FIRMWARE,
        {
            "version": "11.1.5",
            "changelog": "blah 3",
            "channel": "stable",
            "files": [
                {"target": 0, "url": "https://example3.com", "integrity": "sha3"}
            ],
            "downgrade": True,
            "normalizedVersion": "11.1.5",
            "device": {
                "manufacturerId": 1,
                "productType": 2,
                "productId": 3,
                "firmwareVersion": "0.4.4",
                "rfRegion": 1,
            },
        },
        # This firmware update only shows when the beta firmware switch is on
        {
            "version": "999.999.999",
            "changelog": "blah 3",
            "channel": "beta",
            "files": [
                {"target": 0, "url": "https://example3.com", "integrity": "sha3"}
            ],
            "downgrade": True,
            "normalizedVersion": "999.999.999",
            "device": {
                "manufacturerId": 1,
                "productType": 2,
                "productId": 3,
                "firmwareVersion": "0.4.4",
                "rfRegion": 1,
            },
        },
    ]
}


def _mock_install_command(
    client: MagicMock, install_result: dict[str, Any]
) -> asyncio.Event:
    """Mock the install command and return an event set once it is sent.

    Firmware update checks still get the return value of the mock.
    """
    install_started = asyncio.Event()

    async def send_command(
        message: dict[str, Any], *args: Any, **kwargs: Any
    ) -> dict[str, Any]:
        if message["command"] == "controller.get_available_firmware_updates":
            return client.async_send_command.return_value
        install_started.set()
        return {"result": install_result}

    client.async_send_command.side_effect = send_command
    return install_started


@pytest.fixture
def platforms() -> list[str]:
    """Fixture to specify platforms to test."""
    return [Platform.UPDATE]


@pytest.fixture(name="controller_state", autouse=True)
def controller_state_fixture(
    controller_state: dict[str, Any],
) -> dict[str, Any]:
    """Load the controller state fixture data."""
    controller_state = deepcopy(controller_state)
    # Set the minimum SDK version that supports firmware updates for controllers.
    controller_state["controller"]["sdkVersion"] = "6.50.0"
    return controller_state


@pytest.mark.parametrize(
    ("entity_id", "installed_version"),
    [(CONTROLLER_UPDATE_ENTITY, "1.2"), (NODE_UPDATE_ENTITY, "10.7")],
)
async def test_update_entity_states(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_different_endpoints: Node,
    integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    hass_ws_client: WebSocketGenerator,
    entity_id: str,
    installed_version: str,
) -> None:
    """Test update entity states."""
    ws_client = await hass_ws_client(hass)

    assert client.driver.controller.sdk_version == "6.50.0"

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF

    client.async_send_command.return_value = {"updates": []}

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15, days=1))
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF

    await ws_client.send_json(
        {
            "id": 1,
            "type": "update/release_notes",
            "entity_id": entity_id,
        }
    )
    result = await ws_client.receive_json()
    assert result["result"] == {"release_notes": None, "messages": []}

    client.async_send_command.return_value = FIRMWARE_UPDATES

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15, days=2))
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_ON
    attrs = state.attributes
    assert not attrs[UpdateEntityStateAttribute.AUTO_UPDATE]
    assert attrs[UpdateEntityStateAttribute.INSTALLED_VERSION] == installed_version
    assert attrs[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert attrs[UpdateEntityStateAttribute.LATEST_VERSION] == "11.2.4"
    assert attrs[UpdateEntityStateAttribute.RELEASE_URL] is None
    assert attrs[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None

    await ws_client.send_json(
        {
            "id": 2,
            "type": "update/release_notes",
            "entity_id": entity_id,
        }
    )
    result = await ws_client.receive_json()
    assert result["result"] == {"release_notes": "blah 2", "messages": []}

    # Refresh value should not be supported by this entity
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.REFRESH_VALUE,
        {
            CommonServiceArgument.ENTITY_ID: entity_id,
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert f"There is no value to refresh for {entity_id}" in caplog.text

    client.async_send_command.return_value = {"updates": []}

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15, days=3))
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF


@pytest.fixture
def sleeping_node(
    client: MagicMock, zooz_zse43_state: dict[str, Any], metadata: dict[str, str]
) -> Node:
    """Mock a sleeping node with the given device config metadata."""
    state = deepcopy(zooz_zse43_state)
    state["deviceConfig"]["metadata"] = metadata
    node = Node(client, state)
    client.driver.controller.nodes[node.node_id] = node
    return node


@pytest.mark.parametrize(
    ("metadata", "expected_message"),
    [
        pytest.param(
            {"wakeup": "Click the Z-Wave button 4 times quickly.\n"},
            "This is a battery powered sleeping device. You may need to wake it up"
            " manually for the update to begin. To wake up this device:\n\n"
            "Click the Z-Wave button 4 times quickly.",
            id="wakeup_instructions",
        ),
        pytest.param(
            {},
            "This is a battery powered sleeping device. You may need to wake it up"
            " manually for the update to begin.",
            id="no_wakeup_instructions",
        ),
        pytest.param(
            {"wakeup": "  \n"},
            "This is a battery powered sleeping device. You may need to wake it up"
            " manually for the update to begin.",
            id="blank_wakeup_instructions",
        ),
    ],
)
@pytest.mark.usefixtures("sleeping_node", "integration")
async def test_update_entity_release_notes_sleeping_device(
    hass: HomeAssistant,
    client: MagicMock,
    hass_ws_client: WebSocketGenerator,
    expected_message: str,
) -> None:
    """Test release notes of a sleeping device come with a wake-up message."""
    ws_client = await hass_ws_client(hass)

    # No messages while no update is available
    await ws_client.send_json(
        {
            "id": 1,
            "type": "update/release_notes",
            "entity_id": SLEEPING_NODE_UPDATE_ENTITY,
        }
    )
    result = await ws_client.receive_json()
    assert result["result"] == {"release_notes": None, "messages": []}

    client.async_send_command.return_value = FIRMWARE_UPDATES

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15, days=1))
    await hass.async_block_till_done()

    state = hass.states.get(SLEEPING_NODE_UPDATE_ENTITY)
    assert state
    assert state.state == STATE_ON

    await ws_client.send_json(
        {
            "id": 2,
            "type": "update/release_notes",
            "entity_id": SLEEPING_NODE_UPDATE_ENTITY,
        }
    )
    result = await ws_client.receive_json()
    assert result["result"] == {
        "release_notes": "blah 2",
        "messages": [{"severity": "info", "message": expected_message}],
    }


@pytest.mark.parametrize(
    "entity_id",
    [CONTROLLER_UPDATE_ENTITY, NODE_UPDATE_ENTITY],
)
async def test_update_entity_install_raises(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_different_endpoints: Node,
    integration: MockConfigEntry,
    entity_id: str,
) -> None:
    """Test update entity install raises exception."""
    client.async_send_command.return_value = FIRMWARE_UPDATES

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15, days=1))
    await hass.async_block_till_done()

    # Test failed installation by driver
    client.async_send_command.side_effect = FailedZWaveCommand("test", 12, "test")

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {
                TargetKey.ENTITY_ID: entity_id,
            },
            blocking=True,
        )


async def test_update_entity_sleep(
    hass: HomeAssistant,
    client: MagicMock,
    zen_31: Node,
    integration: MockConfigEntry,
) -> None:
    """Test update occurs when device is asleep."""
    event = Event(
        "sleep",
        data={"source": "node", "event": "sleep", "nodeId": zen_31.node_id},
    )
    zen_31.receive_event(event)
    client.async_send_command.reset_mock()

    client.async_send_command.return_value = FIRMWARE_UPDATES

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15, days=1))
    await hass.async_block_till_done()

    # Two nodes in total, the controller node and the zen_31 node.
    # We should check for updates for both nodes, including the sleeping one
    # since the firmware check no longer requires device communication first.
    assert client.async_send_command.call_count == 2
    # Check calls were made for both nodes
    call_args = [call[0][0] for call in client.async_send_command.call_args_list]
    assert any(args["nodeId"] == 1 for args in call_args)  # Controller node
    assert any(args["nodeId"] == 94 for args in call_args)  # zen_31 node


async def test_update_entity_dead(
    hass: HomeAssistant,
    client: MagicMock,
    zen_31: Node,
    integration: MockConfigEntry,
) -> None:
    """Test update occurs even when device is dead."""
    event = Event(
        "dead",
        data={"source": "node", "event": "dead", "nodeId": zen_31.node_id},
    )
    zen_31.receive_event(event)
    client.async_send_command.reset_mock()

    client.async_send_command.return_value = FIRMWARE_UPDATES

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15, days=1))
    await hass.async_block_till_done()

    # Two nodes in total, the controller node and the zen_31 node.
    # Checking for firmware updates should proceed even for dead nodes.
    assert client.async_send_command.call_count == 2
    calls = sorted(
        client.async_send_command.call_args_list, key=lambda call: call[0][0]["nodeId"]
    )

    node_ids = (1, 94)
    for node_id, call in zip(node_ids, calls, strict=True):
        args = call[0][0]
        assert args["command"] == "controller.get_available_firmware_updates"
        assert args["nodeId"] == node_id


async def test_update_entity_ha_not_running(
    hass: HomeAssistant,
    client: MagicMock,
    zen_31: Node,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test update occurs only after HA is running."""
    hass.set_state(CoreState.not_running)

    client.async_send_command.return_value = {"updates": []}

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    client.async_send_command.reset_mock()
    assert client.async_send_command.call_count == 0

    await hass.async_start()
    await hass.async_block_till_done()

    assert client.async_send_command.call_count == 0

    # Update should be delayed by a day because Home Assistant is not running
    hass.set_state(CoreState.starting)

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15))
    await hass.async_block_till_done()

    assert client.async_send_command.call_count == 0

    hass.set_state(CoreState.running)

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15, days=1))
    await hass.async_block_till_done()

    # Two nodes in total, the controller node and the zen_31 node.
    assert client.async_send_command.call_count == 2
    calls = sorted(
        client.async_send_command.call_args_list, key=lambda call: call[0][0]["nodeId"]
    )

    node_ids = (1, 94)
    for node_id, call in zip(node_ids, calls, strict=True):
        args = call[0][0]
        assert args["command"] == "controller.get_available_firmware_updates"
        assert args["nodeId"] == node_id


async def test_update_entity_update_failure(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_different_endpoints: Node,
    integration: MockConfigEntry,
) -> None:
    """Test update entity update failed."""
    assert client.async_send_command.call_count == 0
    client.async_send_command.side_effect = FailedZWaveCommand("test", 260, "test")

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15, days=1))
    await hass.async_block_till_done()

    entity_ids = (CONTROLLER_UPDATE_ENTITY, NODE_UPDATE_ENTITY)
    for entity_id in entity_ids:
        state = hass.states.get(entity_id)
        assert state
        assert state.state == STATE_OFF

    assert client.async_send_command.call_count == 2
    calls = sorted(
        client.async_send_command.call_args_list, key=lambda call: call[0][0]["nodeId"]
    )

    node_ids = (1, 26)
    for node_id, call in zip(node_ids, calls, strict=True):
        args = call[0][0]
        assert args["command"] == "controller.get_available_firmware_updates"
        assert args["nodeId"] == node_id


@pytest.mark.parametrize(
    (
        "entity_id",
        "installed_version",
        "install_result",
        "progress_event",
        "finished_event",
    ),
    [
        (
            CONTROLLER_UPDATE_ENTITY,
            "1.2",
            {"status": 255, "success": True},
            Event(
                type="firmware update progress",
                data={
                    "source": "driver",
                    "event": "firmware update progress",
                    "progress": {
                        "sentFragments": 1,
                        "totalFragments": 20,
                        "progress": 5.0,
                    },
                },
            ),
            Event(
                type="firmware update finished",
                data={
                    "source": "driver",
                    "event": "firmware update finished",
                    "result": {
                        "status": DriverFirmwareUpdateStatus.OK,
                        "success": True,
                    },
                },
            ),
        ),
        (
            NODE_UPDATE_ENTITY,
            "10.7",
            {"status": 254, "success": True, "reInterview": False},
            Event(
                type="firmware update progress",
                data={
                    "source": "node",
                    "event": "firmware update progress",
                    "nodeId": 26,
                    "progress": {
                        "currentFile": 1,
                        "totalFiles": 1,
                        "sentFragments": 1,
                        "totalFragments": 20,
                        "progress": 5.0,
                    },
                },
            ),
            Event(
                type="firmware update finished",
                data={
                    "source": "node",
                    "event": "firmware update finished",
                    "nodeId": 26,
                    "result": {
                        "status": NodeFirmwareUpdateStatus.OK_NO_RESTART,
                        "success": True,
                        "reInterview": False,
                    },
                },
            ),
        ),
    ],
)
async def test_update_entity_progress(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_different_endpoints: Node,
    integration: MockConfigEntry,
    entity_id: str,
    installed_version: str,
    install_result: dict[str, Any],
    progress_event: Event,
    finished_event: Event,
) -> None:
    """Test update entity progress."""
    client.async_send_command.return_value = FIRMWARE_UPDATES
    driver = client.driver

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15, days=1))
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_ON
    attrs = state.attributes
    assert attrs[UpdateEntityStateAttribute.INSTALLED_VERSION] == installed_version
    assert attrs[UpdateEntityStateAttribute.LATEST_VERSION] == "11.2.4"

    client.async_send_command.reset_mock()
    install_started = _mock_install_command(client, install_result)

    # Test successful install call without a version
    install_task = hass.async_create_task(
        hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {
                TargetKey.ENTITY_ID: entity_id,
            },
            blocking=True,
        )
    )

    await install_started.wait()

    state = hass.states.get(entity_id)
    assert state
    attrs = state.attributes
    assert attrs[UpdateEntityStateAttribute.IN_PROGRESS] is True
    assert attrs[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None

    driver.receive_event(progress_event)

    # Validate that the progress is updated
    state = hass.states.get(entity_id)
    assert state
    attrs = state.attributes
    assert attrs[UpdateEntityStateAttribute.IN_PROGRESS] is True
    assert attrs[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] == 5

    driver.receive_event(finished_event)
    await hass.async_block_till_done()

    # Validate that progress is reset and entity reflects new version
    state = hass.states.get(entity_id)
    assert state
    attrs = state.attributes
    assert attrs[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert attrs[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None
    assert attrs[UpdateEntityStateAttribute.INSTALLED_VERSION] == "11.2.4"
    assert attrs[UpdateEntityStateAttribute.LATEST_VERSION] == "11.2.4"
    assert state.state == STATE_OFF

    await install_task


async def test_update_entity_install_multiple_nodes_in_parallel(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_different_endpoints: Node,
    zooz_zse43: Node,
    integration: MockConfigEntry,
) -> None:
    """Test installs on different nodes run at the same time."""
    client.async_send_command.return_value = FIRMWARE_UPDATES

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15, days=1))
    await hass.async_block_till_done()

    entity_ids = (NODE_UPDATE_ENTITY, SLEEPING_NODE_UPDATE_ENTITY)
    for entity_id in entity_ids:
        state = hass.states.get(entity_id)
        assert state
        assert state.state == STATE_ON

    installing_node_ids: set[int] = set()
    both_installs_started = asyncio.Event()

    async def send_command(message: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        installing_node_ids.add(message["nodeId"])
        if len(installing_node_ids) == 2:
            both_installs_started.set()
        return {"result": {"status": 254, "success": True, "reInterview": False}}

    client.async_send_command.reset_mock()
    client.async_send_command.side_effect = send_command

    install_task = hass.async_create_task(
        hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: list(entity_ids)},
            blocking=True,
        )
    )

    # Both install commands must be sent before either node reports the update as
    # finished
    async with asyncio.timeout(5):
        await both_installs_started.wait()

    assert installing_node_ids == {
        climate_radio_thermostat_ct100_plus_different_endpoints.node_id,
        zooz_zse43.node_id,
    }
    for entity_id in entity_ids:
        state = hass.states.get(entity_id)
        assert state
        assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is True

    def finished_event(node: Node) -> Event:
        return Event(
            type="firmware update finished",
            data={
                "source": "node",
                "event": "firmware update finished",
                "nodeId": node.node_id,
                "result": {
                    "status": NodeFirmwareUpdateStatus.OK_NO_RESTART,
                    "success": True,
                    "reInterview": False,
                },
            },
        )

    client.driver.receive_event(
        finished_event(climate_radio_thermostat_ct100_plus_different_endpoints)
    )
    # Let the thermostat's install task finish
    await asyncio.sleep(0)

    state = hass.states.get(NODE_UPDATE_ENTITY)
    assert state
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "11.2.4"

    state = hass.states.get(SLEEPING_NODE_UPDATE_ENTITY)
    assert state
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is True

    client.driver.receive_event(finished_event(zooz_zse43))
    await install_task

    state = hass.states.get(SLEEPING_NODE_UPDATE_ENTITY)
    assert state
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "11.2.4"


CONTROLLER_UPDATE_FINISHED_EVENT = Event(
    type="firmware update finished",
    data={
        "source": "driver",
        "event": "firmware update finished",
        "result": {"status": DriverFirmwareUpdateStatus.OK, "success": True},
    },
)


async def test_update_entity_controller_install_waits_for_node_installs(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_different_endpoints: Node,
    integration: MockConfigEntry,
) -> None:
    """Test the controller install starts after the node installs of the same call."""
    client.async_send_command.return_value = FIRMWARE_UPDATES

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15, days=1))
    await hass.async_block_till_done()

    sent_commands: list[str] = []
    command_sent = asyncio.Event()

    async def send_command(
        message: dict[str, Any], *args: Any, **kwargs: Any
    ) -> dict[str, Any]:
        sent_commands.append(message["command"])
        command_sent.set()
        if message["command"] == "driver.firmware_update_otw":
            return {
                "result": {"status": DriverFirmwareUpdateStatus.OK, "success": True}
            }
        return {"result": {"status": 254, "success": True, "reInterview": False}}

    client.async_send_command.reset_mock()
    client.async_send_command.side_effect = send_command

    # The controller comes first in the call, but must still wait for the node
    install_task = hass.async_create_task(
        hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {
                TargetKey.ENTITY_ID: [
                    CONTROLLER_UPDATE_ENTITY,
                    NODE_UPDATE_ENTITY,
                ]
            },
            blocking=True,
        )
    )
    async with asyncio.timeout(5):
        await command_sent.wait()

    assert sent_commands == ["controller.firmware_update_ota"]
    for entity_id in (CONTROLLER_UPDATE_ENTITY, NODE_UPDATE_ENTITY):
        state = hass.states.get(entity_id)
        assert state
        assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is True

    command_sent.clear()
    client.driver.receive_event(
        Event(
            type="firmware update finished",
            data={
                "source": "node",
                "event": "firmware update finished",
                "nodeId": climate_radio_thermostat_ct100_plus_different_endpoints.node_id,
                "result": {
                    "status": NodeFirmwareUpdateStatus.OK_NO_RESTART,
                    "success": True,
                    "reInterview": False,
                },
            },
        )
    )
    async with asyncio.timeout(5):
        await command_sent.wait()

    assert sent_commands == [
        "controller.firmware_update_ota",
        "driver.firmware_update_otw",
    ]

    client.driver.receive_event(CONTROLLER_UPDATE_FINISHED_EVENT)
    await install_task

    for entity_id in (CONTROLLER_UPDATE_ENTITY, NODE_UPDATE_ENTITY):
        state = hass.states.get(entity_id)
        assert state
        assert state.state == STATE_OFF
        assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
        assert (
            state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "11.2.4"
        )


async def test_update_entity_node_install_during_controller_install_raises(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_different_endpoints: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a node install fails while the controller firmware is being updated."""
    client.async_send_command.return_value = FIRMWARE_UPDATES

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15, days=1))
    await hass.async_block_till_done()

    client.async_send_command.reset_mock()
    install_started = _mock_install_command(
        client, {"status": DriverFirmwareUpdateStatus.OK, "success": True}
    )

    install_task = hass.async_create_task(
        hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: CONTROLLER_UPDATE_ENTITY},
            blocking=True,
        )
    )
    async with asyncio.timeout(5):
        await install_started.wait()

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: NODE_UPDATE_ENTITY},
            blocking=True,
        )
    assert exc_info.value.translation_key == "controller_firmware_update_in_progress"
    # The node update entity checks for updates again and sends no install command
    assert [
        call.args[0]["command"] for call in client.async_send_command.call_args_list
    ] == ["driver.firmware_update_otw", "controller.get_available_firmware_updates"]

    state = hass.states.get(NODE_UPDATE_ENTITY)
    assert state
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False

    client.driver.receive_event(CONTROLLER_UPDATE_FINISHED_EVENT)
    await install_task

    state = hass.states.get(CONTROLLER_UPDATE_ENTITY)
    assert state
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "11.2.4"


@pytest.mark.parametrize(
    (
        "entity_id",
        "installed_version",
        "install_result",
        "progress_event",
        "finished_event",
    ),
    [
        (
            CONTROLLER_UPDATE_ENTITY,
            "1.2",
            {"status": 0, "success": False},
            Event(
                type="firmware update progress",
                data={
                    "source": "driver",
                    "event": "firmware update progress",
                    "progress": {
                        "sentFragments": 1,
                        "totalFragments": 20,
                        "progress": 5.0,
                    },
                },
            ),
            Event(
                type="firmware update finished",
                data={
                    "source": "driver",
                    "event": "firmware update finished",
                    "result": {
                        "status": DriverFirmwareUpdateStatus.ERROR_TIMEOUT,
                        "success": False,
                    },
                },
            ),
        ),
        (
            NODE_UPDATE_ENTITY,
            "10.7",
            {"status": -1, "success": False, "reInterview": False},
            Event(
                type="firmware update progress",
                data={
                    "source": "node",
                    "event": "firmware update progress",
                    "nodeId": 26,
                    "progress": {
                        "currentFile": 1,
                        "totalFiles": 1,
                        "sentFragments": 1,
                        "totalFragments": 20,
                        "progress": 5.0,
                    },
                },
            ),
            Event(
                type="firmware update finished",
                data={
                    "source": "node",
                    "event": "firmware update finished",
                    "nodeId": 26,
                    "result": {
                        "status": NodeFirmwareUpdateStatus.ERROR_TIMEOUT,
                        "success": False,
                        "reInterview": False,
                    },
                },
            ),
        ),
    ],
)
async def test_update_entity_install_failed(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_different_endpoints: Node,
    integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    entity_id: str,
    installed_version: str,
    install_result: dict[str, Any],
    progress_event: Event,
    finished_event: Event,
) -> None:
    """Test update entity install returns error status."""
    driver = client.driver
    client.async_send_command.return_value = FIRMWARE_UPDATES

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15, days=1))
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_ON
    attrs = state.attributes
    assert attrs[UpdateEntityStateAttribute.INSTALLED_VERSION] == installed_version
    assert attrs[UpdateEntityStateAttribute.LATEST_VERSION] == "11.2.4"

    client.async_send_command.reset_mock()
    install_started = _mock_install_command(client, install_result)

    # Test install call - we expect it to finish fail
    install_task = hass.async_create_task(
        hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {
                TargetKey.ENTITY_ID: entity_id,
            },
            blocking=True,
        )
    )

    await install_started.wait()

    driver.receive_event(progress_event)

    # Validate that the progress is updated
    state = hass.states.get(entity_id)
    assert state
    attrs = state.attributes
    assert attrs[UpdateEntityStateAttribute.IN_PROGRESS] is True
    assert attrs[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] == 5

    driver.receive_event(finished_event)
    await hass.async_block_till_done()

    # Validate that the entity checks for updates again
    assert client.async_send_command.call_args[0][0]["command"] == (
        "controller.get_available_firmware_updates"
    )

    # Validate that progress is reset and entity reflects old version
    state = hass.states.get(entity_id)
    assert state
    attrs = state.attributes
    assert attrs[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert attrs[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None
    assert attrs[UpdateEntityStateAttribute.INSTALLED_VERSION] == installed_version
    assert attrs[UpdateEntityStateAttribute.LATEST_VERSION] == "11.2.4"
    assert state.state == STATE_ON

    # validate that the install task failed
    with pytest.raises(HomeAssistantError):
        await install_task


@pytest.mark.parametrize(
    ("entity_id", "installed_version"),
    [(CONTROLLER_UPDATE_ENTITY, "1.2"), (NODE_UPDATE_ENTITY, "10.7")],
)
async def test_update_entity_reload(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_different_endpoints: Node,
    integration: MockConfigEntry,
    entity_id: str,
    installed_version: str,
) -> None:
    """Test update entity maintains state after reload."""
    config_entry = integration
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF

    client.async_send_command.return_value = {"updates": []}

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15, days=1))
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF

    client.async_send_command.return_value = FIRMWARE_UPDATES

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15, days=2))
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_ON
    attrs = state.attributes
    assert not attrs[UpdateEntityStateAttribute.AUTO_UPDATE]
    assert attrs[UpdateEntityStateAttribute.INSTALLED_VERSION] == installed_version
    assert attrs[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert attrs[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None
    assert attrs[UpdateEntityStateAttribute.LATEST_VERSION] == "11.2.4"
    assert attrs[UpdateEntityStateAttribute.RELEASE_URL] is None

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.SKIP,
        {
            TargetKey.ENTITY_ID: entity_id,
        },
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.SKIPPED_VERSION] == "11.2.4"

    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    # Trigger another update and make sure the skipped version is still skipped
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15, days=4))
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.SKIPPED_VERSION] == "11.2.4"


async def test_update_entity_delay(
    hass: HomeAssistant,
    client: MagicMock,
    ge_in_wall_dimmer_switch: Node,
    zen_31: Node,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test update occurs on a delay after HA starts."""
    client.async_send_command.reset_mock()
    client.async_send_command.return_value = {"updates": []}
    hass.set_state(CoreState.not_running)

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    client.async_send_command.reset_mock()
    assert client.async_send_command.call_count == 0

    await hass.async_start()
    await hass.async_block_till_done()

    assert client.async_send_command.call_count == 0

    update_interval = timedelta(seconds=15)
    freezer.tick(update_interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    nodes: set[int] = set()

    assert client.async_send_command.call_count == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "controller.get_available_firmware_updates"
    nodes.add(args["nodeId"])

    freezer.tick(update_interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert client.async_send_command.call_count == 2
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "controller.get_available_firmware_updates"
    nodes.add(args["nodeId"])

    freezer.tick(update_interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert client.async_send_command.call_count == 3
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "controller.get_available_firmware_updates"
    nodes.add(args["nodeId"])

    assert len(nodes) == 3
    assert nodes == {1, ge_in_wall_dimmer_switch.node_id, zen_31.node_id}


@pytest.mark.parametrize(
    ("entity_id", "installed_version"),
    [(CONTROLLER_UPDATE_ENTITY, "1.2"), (NODE_UPDATE_ENTITY, "10.7")],
)
async def test_update_entity_partial_restore_data(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_different_endpoints: Node,
    hass_ws_client: WebSocketGenerator,
    entity_id: str,
    installed_version: str,
) -> None:
    """Test update entity with partial restore data resets state."""
    mock_restore_cache(
        hass,
        [
            State(
                entity_id,
                STATE_OFF,
                {
                    UpdateEntityStateAttribute.INSTALLED_VERSION: installed_version,
                    UpdateEntityStateAttribute.LATEST_VERSION: "11.2.4",
                    UpdateEntityStateAttribute.SKIPPED_VERSION: "11.2.4",
                },
            )
        ],
    )
    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("entity_id", "installed_version"),
    [(CONTROLLER_UPDATE_ENTITY, "1.2"), (NODE_UPDATE_ENTITY, "10.7")],
)
async def test_update_entity_partial_restore_data_2(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_different_endpoints: Node,
    hass_ws_client: WebSocketGenerator,
    entity_id: str,
    installed_version: str,
) -> None:
    """Test second scenario where update entity has partial restore data."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    entity_id,
                    STATE_ON,
                    {
                        UpdateEntityStateAttribute.INSTALLED_VERSION: installed_version,
                        UpdateEntityStateAttribute.LATEST_VERSION: "10.8",
                        UpdateEntityStateAttribute.SKIPPED_VERSION: None,
                    },
                ),
                {"latest_version_firmware": None},
            )
        ],
    )
    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNKNOWN
    assert state.attributes[UpdateEntityStateAttribute.SKIPPED_VERSION] is None
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] is None


@pytest.mark.parametrize(
    ("entity_id", "installed_version"),
    [(CONTROLLER_UPDATE_ENTITY, "1.2"), (NODE_UPDATE_ENTITY, "10.7")],
)
async def test_update_entity_full_restore_data_skipped_version(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_different_endpoints: Node,
    hass_ws_client: WebSocketGenerator,
    entity_id: str,
    installed_version: str,
) -> None:
    """Test update entity with full restore data (skipped version) restores state."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    entity_id,
                    STATE_OFF,
                    {
                        UpdateEntityStateAttribute.INSTALLED_VERSION: installed_version,
                        UpdateEntityStateAttribute.LATEST_VERSION: "11.2.4",
                        UpdateEntityStateAttribute.SKIPPED_VERSION: "11.2.4",
                    },
                ),
                {"latest_version_firmware": LATEST_VERSION_FIRMWARE},
            )
        ],
    )
    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.SKIPPED_VERSION] == "11.2.4"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "11.2.4"


@pytest.mark.parametrize(
    ("entity_id", "installed_version", "install_result", "install_command_params"),
    [
        (
            CONTROLLER_UPDATE_ENTITY,
            "1.2",
            {"status": 255, "success": True},
            {
                "command": "driver.firmware_update_otw",
            },
        ),
        (
            NODE_UPDATE_ENTITY,
            "10.7",
            {"status": 255, "success": True, "reInterview": False},
            {
                "command": "controller.firmware_update_ota",
                "nodeId": 26,
            },
        ),
    ],
)
async def test_update_entity_full_restore_data_update_available(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_different_endpoints: Node,
    hass_ws_client: WebSocketGenerator,
    entity_id: str,
    installed_version: str,
    install_result: dict[str, Any],
    install_command_params: dict[str, Any],
) -> None:
    """Test update entity with full restore data (update available) restores state."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    entity_id,
                    STATE_OFF,
                    {
                        UpdateEntityStateAttribute.INSTALLED_VERSION: installed_version,
                        UpdateEntityStateAttribute.LATEST_VERSION: "11.2.4",
                        UpdateEntityStateAttribute.SKIPPED_VERSION: None,
                    },
                ),
                {"latest_version_firmware": LATEST_VERSION_FIRMWARE},
            )
        ],
    )
    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.SKIPPED_VERSION] is None
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "11.2.4"

    client.async_send_command.reset_mock()
    install_started = _mock_install_command(client, install_result)

    # Test successful install call without a version
    install_task = hass.async_create_task(
        hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {
                TargetKey.ENTITY_ID: entity_id,
            },
            blocking=True,
        )
    )

    await install_started.wait()

    state = hass.states.get(entity_id)
    assert state
    attrs = state.attributes
    assert attrs[UpdateEntityStateAttribute.IN_PROGRESS] is True
    assert attrs[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None

    assert client.async_send_command.call_count == 1
    assert client.async_send_command.call_args[0][0] == {
        **install_command_params,
        "updateInfo": {
            "version": "11.2.4",
            "changelog": "blah 2",
            "channel": "stable",
            "files": [
                {"target": 0, "url": "https://example2.com", "integrity": "sha2"}
            ],
            "downgrade": True,
            "normalizedVersion": "11.2.4",
            "device": {
                "manufacturerId": 1,
                "productType": 2,
                "productId": 3,
                "firmwareVersion": "0.4.4",
                "rfRegion": 1,
            },
        },
    }

    install_task.cancel()


@pytest.mark.parametrize(
    ("entity_id", "installed_version", "latest_version"),
    [(CONTROLLER_UPDATE_ENTITY, "1.2", "1.2"), (NODE_UPDATE_ENTITY, "10.7", "10.7")],
)
async def test_update_entity_full_restore_data_no_update_available(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_different_endpoints: Node,
    hass_ws_client: WebSocketGenerator,
    entity_id: str,
    installed_version: str,
    latest_version: str,
) -> None:
    """Test entity with full restore data (no update available) restores state."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    entity_id,
                    STATE_OFF,
                    {
                        UpdateEntityStateAttribute.INSTALLED_VERSION: installed_version,
                        UpdateEntityStateAttribute.LATEST_VERSION: latest_version,
                        UpdateEntityStateAttribute.SKIPPED_VERSION: None,
                    },
                ),
                {"latest_version_firmware": None},
            )
        ],
    )
    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.SKIPPED_VERSION] is None
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == latest_version


async def test_update_entity_restored_installed_firmware_cleared(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_different_endpoints: Node,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test a check without updates clears restored info for the installed firmware."""
    # Restore an offer for the firmware that is already installed
    installed_firmware = deepcopy(FIRMWARE_UPDATES["updates"][0])
    installed_firmware["version"] = installed_firmware["normalizedVersion"] = "10.7"
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    NODE_UPDATE_ENTITY,
                    STATE_OFF,
                    {
                        UpdateEntityStateAttribute.INSTALLED_VERSION: "10.7",
                        UpdateEntityStateAttribute.LATEST_VERSION: "10.7",
                        UpdateEntityStateAttribute.SKIPPED_VERSION: None,
                    },
                ),
                {"latest_version_firmware": installed_firmware},
            )
        ],
    )
    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Run a check that finds no updates
    client.async_send_command.return_value = {"updates": []}
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
    await hass.async_block_till_done()

    state = hass.states.get(NODE_UPDATE_ENTITY)
    assert state
    assert state.state == STATE_OFF

    # The restored changelog is gone
    ws_client = await hass_ws_client(hass)
    await ws_client.send_json(
        {
            "id": 1,
            "type": "update/release_notes",
            "entity_id": NODE_UPDATE_ENTITY,
        }
    )
    result = await ws_client.receive_json()
    assert result["result"] == {"release_notes": None, "messages": []}


@pytest.mark.parametrize(
    ("entity_id", "installed_version", "latest_version"),
    [(CONTROLLER_UPDATE_ENTITY, "1.2", "1.2"), (NODE_UPDATE_ENTITY, "10.7", "10.7")],
)
async def test_update_entity_no_latest_version(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_different_endpoints: Node,
    hass_ws_client: WebSocketGenerator,
    entity_id: str,
    installed_version: str,
    latest_version: str,
) -> None:
    """Test entity with no `latest_version` attr restores state."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    entity_id,
                    STATE_OFF,
                    {
                        UpdateEntityStateAttribute.INSTALLED_VERSION: installed_version,
                        UpdateEntityStateAttribute.LATEST_VERSION: None,
                        UpdateEntityStateAttribute.SKIPPED_VERSION: None,
                    },
                ),
                {"latest_version_firmware": None},
            )
        ],
    )
    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.SKIPPED_VERSION] is None
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == latest_version


@pytest.mark.parametrize("platforms", [[Platform.SWITCH, Platform.UPDATE]])
@pytest.mark.usefixtures(
    "climate_radio_thermostat_ct100_plus_different_endpoints", "integration"
)
@pytest.mark.parametrize(
    "switch_entity_id", [CONTROLLER_BETA_FIRMWARE_SWITCH, NODE_BETA_FIRMWARE_SWITCH]
)
async def test_beta_firmware_switch_disabled_by_default(
    entity_registry: er.EntityRegistry,
    switch_entity_id: str,
) -> None:
    """Test the beta firmware switch is a disabled config entity."""
    entry = entity_registry.async_get(switch_entity_id)
    assert entry
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert entry.entity_category is EntityCategory.CONFIG


@pytest.mark.parametrize("platforms", [[Platform.SWITCH, Platform.UPDATE]])
@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "climate_radio_thermostat_ct100_plus_different_endpoints",
    "integration",
)
@pytest.mark.parametrize(
    ("update_entity_id", "switch_entity_id", "node_id"),
    [
        (CONTROLLER_UPDATE_ENTITY, CONTROLLER_BETA_FIRMWARE_SWITCH, 1),
        (NODE_UPDATE_ENTITY, NODE_BETA_FIRMWARE_SWITCH, 26),
    ],
)
async def test_beta_firmware_switch(
    hass: HomeAssistant,
    client: MagicMock,
    hass_ws_client: WebSocketGenerator,
    update_entity_id: str,
    switch_entity_id: str,
    node_id: int,
) -> None:
    """Test the beta firmware switch adds beta firmware to the update entity."""
    ws_client = await hass_ws_client(hass)

    # The switch starts off
    state = hass.states.get(switch_entity_id)
    assert state
    assert state.state == STATE_OFF

    # The first check offers only stable firmware
    client.async_send_command.return_value = FIRMWARE_UPDATES
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
    await hass.async_block_till_done()

    state = hass.states.get(update_entity_id)
    assert state
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "11.2.4"

    # Turning the switch on checks for updates right away
    client.async_send_command.reset_mock()
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: switch_entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert client.async_send_command.call_count == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "controller.get_available_firmware_updates"
    assert args["nodeId"] == node_id
    assert args["includePrereleases"] is True

    # The update entity offers the beta firmware
    state = hass.states.get(switch_entity_id)
    assert state
    assert state.state == STATE_ON
    state = hass.states.get(update_entity_id)
    assert state
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == (
        "999.999.999"
    )

    # The beta firmware stays available in the daily check
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(days=1, minutes=5))
    await hass.async_block_till_done()

    state = hass.states.get(update_entity_id)
    assert state
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == (
        "999.999.999"
    )

    # Turning the switch off offers the stable firmware again
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: switch_entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(switch_entity_id)
    assert state
    assert state.state == STATE_OFF
    state = hass.states.get(update_entity_id)
    assert state
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "11.2.4"

    # Turning the switch off drops a beta firmware that was the only update
    client.async_send_command.return_value = {
        "updates": [FIRMWARE_UPDATES["updates"][3]]
    }
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: switch_entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(update_entity_id)
    assert state
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == (
        "999.999.999"
    )

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: switch_entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    # The update entity offers no update
    state = hass.states.get(update_entity_id)
    assert state
    assert state.state == STATE_OFF
    installed_version = state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION]
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == (
        installed_version
    )

    # The dropped beta firmware leaves no release notes
    await ws_client.send_json(
        {
            "id": 1,
            "type": "update/release_notes",
            "entity_id": update_entity_id,
        }
    )
    result = await ws_client.receive_json()
    assert result["result"] == {"release_notes": None, "messages": []}


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "climate_radio_thermostat_ct100_plus_different_endpoints",
)
@pytest.mark.parametrize(
    ("update_entity_id", "switch_entity_id"),
    [
        (CONTROLLER_UPDATE_ENTITY, CONTROLLER_BETA_FIRMWARE_SWITCH),
        (NODE_UPDATE_ENTITY, NODE_BETA_FIRMWARE_SWITCH),
    ],
)
async def test_beta_firmware_switch_restore_state(
    hass: HomeAssistant,
    client: MagicMock,
    update_entity_id: str,
    switch_entity_id: str,
) -> None:
    """Test the restored beta firmware switch state applies to the first check."""
    # Set up the integration with the switch restored as on
    mock_restore_cache(hass, [State(switch_entity_id, STATE_ON)])
    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(switch_entity_id)
    assert state
    assert state.state == STATE_ON

    # The first check offers the beta firmware
    client.async_send_command.return_value = FIRMWARE_UPDATES
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
    await hass.async_block_till_done()

    state = hass.states.get(update_entity_id)
    assert state
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == (
        "999.999.999"
    )


@pytest.mark.parametrize("platforms", [[Platform.SWITCH, Platform.UPDATE]])
@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "climate_radio_thermostat_ct100_plus_different_endpoints",
    "integration",
)
async def test_beta_firmware_switch_disabled_while_on(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test disabling the beta firmware switch while on drops beta firmware."""
    # Turn the switch on
    client.async_send_command.return_value = FIRMWARE_UPDATES
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: NODE_BETA_FIRMWARE_SWITCH},
        blocking=True,
    )
    await hass.async_block_till_done()

    # The update entity offers the beta firmware
    state = hass.states.get(NODE_UPDATE_ENTITY)
    assert state
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == (
        "999.999.999"
    )

    # Disable the switch
    entity_registry.async_update_entity(
        NODE_BETA_FIRMWARE_SWITCH, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()

    # The update entity offers the stable firmware again
    assert hass.states.get(NODE_BETA_FIRMWARE_SWITCH) is None
    state = hass.states.get(NODE_UPDATE_ENTITY)
    assert state
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "11.2.4"


@pytest.mark.parametrize("platforms", [[Platform.SWITCH, Platform.UPDATE]])
@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "climate_radio_thermostat_ct100_plus_different_endpoints",
    "integration",
)
async def test_beta_firmware_switch_checks_run_one_at_a_time(
    hass: HomeAssistant,
    client: MagicMock,
) -> None:
    """Test checks started by the beta firmware switch do not overlap."""
    # Run the first check
    client.async_send_command.return_value = FIRMWARE_UPDATES
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
    await hass.async_block_till_done()

    # Hold the checks for the node until release_check is set
    release_check = asyncio.Event()
    check_count = 0

    async def send_command(message: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        nonlocal check_count
        if message["nodeId"] == 26:
            check_count += 1
            await release_check.wait()
        return FIRMWARE_UPDATES

    client.async_send_command.side_effect = send_command

    # Toggle the switch quickly, which starts two checks
    for service in (SwitchService.TURN_ON, SwitchService.TURN_OFF):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: NODE_BETA_FIRMWARE_SWITCH},
            blocking=True,
        )
    await asyncio.sleep(0)

    # The second check waits until the first one is done
    assert check_count == 1

    # The second check runs once the first one is done
    release_check.set()
    await hass.async_block_till_done()

    assert check_count == 2
    state = hass.states.get(NODE_UPDATE_ENTITY)
    assert state
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "11.2.4"

    # Only one daily check is scheduled
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(days=1, minutes=10))
    await hass.async_block_till_done()

    assert check_count == 3


@pytest.mark.parametrize("platforms", [[Platform.SWITCH, Platform.UPDATE]])
@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "climate_radio_thermostat_ct100_plus_different_endpoints",
    "integration",
)
async def test_beta_firmware_switch_off_failed_check(
    hass: HomeAssistant,
    client: MagicMock,
) -> None:
    """Test turning the switch off drops beta firmware when the check fails."""
    # Turn the switch on
    client.async_send_command.return_value = FIRMWARE_UPDATES
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: NODE_BETA_FIRMWARE_SWITCH},
        blocking=True,
    )
    await hass.async_block_till_done()

    # The update entity offers the beta firmware
    state = hass.states.get(NODE_UPDATE_ENTITY)
    assert state
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == (
        "999.999.999"
    )

    # Turn the switch off while the check fails
    client.async_send_command.side_effect = FailedZWaveCommand("test", 12, "test")
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: NODE_BETA_FIRMWARE_SWITCH},
        blocking=True,
    )
    await hass.async_block_till_done()

    # The update entity offers no update
    state = hass.states.get(NODE_UPDATE_ENTITY)
    assert state
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "10.7"


@pytest.mark.parametrize("platforms", [[Platform.SWITCH, Platform.UPDATE]])
@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "climate_radio_thermostat_ct100_plus_different_endpoints",
    "integration",
)
async def test_beta_firmware_switch_off_during_install(
    hass: HomeAssistant,
    client: MagicMock,
) -> None:
    """Test turning the switch off during a beta install keeps the install going."""
    # Turn the switch on with only beta firmware available
    client.async_send_command.return_value = {
        "updates": [FIRMWARE_UPDATES["updates"][3]]
    }
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: NODE_BETA_FIRMWARE_SWITCH},
        blocking=True,
    )
    await hass.async_block_till_done()

    # Start installing the beta firmware
    install_started = _mock_install_command(
        client, {"status": 254, "success": True, "reInterview": False}
    )
    install_task = hass.async_create_task(
        hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: NODE_UPDATE_ENTITY},
            blocking=True,
        )
    )
    await install_started.wait()

    # Turn the switch off during the install
    client.async_send_command.reset_mock()
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: NODE_BETA_FIRMWARE_SWITCH},
        blocking=True,
    )
    await asyncio.sleep(0)

    # The check is skipped during the install
    client.async_send_command.assert_not_called()

    # Send a progress event
    client.driver.receive_event(
        Event(
            type="firmware update progress",
            data={
                "source": "node",
                "event": "firmware update progress",
                "nodeId": 26,
                "progress": {
                    "currentFile": 1,
                    "totalFiles": 1,
                    "sentFragments": 1,
                    "totalFragments": 20,
                    "progress": 5.0,
                },
            },
        )
    )

    # The install goes on with the beta firmware
    state = hass.states.get(NODE_UPDATE_ENTITY)
    assert state
    attrs = state.attributes
    assert attrs[UpdateEntityStateAttribute.IN_PROGRESS] is True
    assert attrs[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] == 5
    assert attrs[UpdateEntityStateAttribute.LATEST_VERSION] == "999.999.999"

    # Finish the install
    client.driver.receive_event(
        Event(
            type="firmware update finished",
            data={
                "source": "node",
                "event": "firmware update finished",
                "nodeId": 26,
                "result": {
                    "status": NodeFirmwareUpdateStatus.OK_NO_RESTART,
                    "success": True,
                    "reInterview": False,
                },
            },
        )
    )
    await install_task

    # The beta firmware is installed
    state = hass.states.get(NODE_UPDATE_ENTITY)
    assert state
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == (
        "999.999.999"
    )


@pytest.mark.parametrize("platforms", [[Platform.SWITCH, Platform.UPDATE]])
@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "climate_radio_thermostat_ct100_plus_different_endpoints",
    "integration",
)
async def test_beta_firmware_switch_on_device_deleted(
    hass: HomeAssistant,
    client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test deleting the device skips the check for the deleted update entity."""
    # Turn the switch on
    client.async_send_command.return_value = FIRMWARE_UPDATES
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: NODE_BETA_FIRMWARE_SWITCH},
        blocking=True,
    )
    await hass.async_block_till_done()

    # Delete the device of the switch
    switch_entry = entity_registry.async_get(NODE_BETA_FIRMWARE_SWITCH)
    assert switch_entry
    assert switch_entry.device_id
    client.async_send_command.reset_mock()
    device_registry.async_remove_device(switch_entry.device_id)
    await hass.async_block_till_done()

    # Both entities are gone and no check ran
    assert hass.states.get(NODE_BETA_FIRMWARE_SWITCH) is None
    assert hass.states.get(NODE_UPDATE_ENTITY) is None
    client.async_send_command.assert_not_called()


@pytest.mark.parametrize("platforms", [[Platform.SWITCH, Platform.UPDATE]])
@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "climate_radio_thermostat_ct100_plus_different_endpoints",
    "integration",
)
async def test_beta_firmware_switch_off_during_failed_install(
    hass: HomeAssistant,
    client: MagicMock,
) -> None:
    """Test a failed install runs the check skipped during the install."""
    # Turn the switch on with only beta firmware available
    client.async_send_command.return_value = {
        "updates": [FIRMWARE_UPDATES["updates"][3]]
    }
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: NODE_BETA_FIRMWARE_SWITCH},
        blocking=True,
    )
    await hass.async_block_till_done()

    # Start installing the beta firmware
    install_started = _mock_install_command(
        client, {"status": 254, "success": True, "reInterview": False}
    )
    install_task = hass.async_create_task(
        hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: NODE_UPDATE_ENTITY},
            blocking=True,
        )
    )
    await install_started.wait()

    # Turn the switch off during the install
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: NODE_BETA_FIRMWARE_SWITCH},
        blocking=True,
    )
    await asyncio.sleep(0)

    # Fail the install
    client.driver.receive_event(
        Event(
            type="firmware update finished",
            data={
                "source": "node",
                "event": "firmware update finished",
                "nodeId": 26,
                "result": {
                    "status": NodeFirmwareUpdateStatus.ERROR_TIMEOUT,
                    "success": False,
                    "reInterview": False,
                },
            },
        )
    )
    with pytest.raises(HomeAssistantError):
        await install_task
    await hass.async_block_till_done()

    # The check after the failed install drops the beta firmware
    state = hass.states.get(NODE_UPDATE_ENTITY)
    assert state
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "10.7"


@pytest.mark.parametrize("platforms", [[Platform.SWITCH, Platform.UPDATE]])
@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "climate_radio_thermostat_ct100_plus_different_endpoints",
    "integration",
)
async def test_beta_firmware_switch_off_check_during_install_start(
    hass: HomeAssistant,
    client: MagicMock,
) -> None:
    """Test a check that ends after an install started keeps the offer."""
    # Turn the switch on with only beta firmware available
    beta_only = {"updates": [FIRMWARE_UPDATES["updates"][3]]}
    client.async_send_command.return_value = beta_only
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: NODE_BETA_FIRMWARE_SWITCH},
        blocking=True,
    )
    await hass.async_block_till_done()

    # Hold the checks until release_check is set
    check_started = asyncio.Event()
    release_check = asyncio.Event()
    install_started = asyncio.Event()

    async def send_command(message: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        if message["command"] == "controller.get_available_firmware_updates":
            check_started.set()
            await release_check.wait()
            return beta_only
        install_started.set()
        return {"result": {"status": 254, "success": True, "reInterview": False}}

    client.async_send_command.side_effect = send_command

    # Turn the switch off, which starts a check
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: NODE_BETA_FIRMWARE_SWITCH},
        blocking=True,
    )
    await check_started.wait()

    # Start installing the beta firmware while the check waits
    install_task = hass.async_create_task(
        hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: NODE_UPDATE_ENTITY},
            blocking=True,
        )
    )
    await install_started.wait()

    # Let the check finish during the install
    release_check.set()
    for _ in range(5):
        await asyncio.sleep(0)

    # Send a progress event
    client.driver.receive_event(
        Event(
            type="firmware update progress",
            data={
                "source": "node",
                "event": "firmware update progress",
                "nodeId": 26,
                "progress": {
                    "currentFile": 1,
                    "totalFiles": 1,
                    "sentFragments": 1,
                    "totalFragments": 20,
                    "progress": 5.0,
                },
            },
        )
    )

    # The install goes on with the beta firmware
    state = hass.states.get(NODE_UPDATE_ENTITY)
    assert state
    attrs = state.attributes
    assert attrs[UpdateEntityStateAttribute.IN_PROGRESS] is True
    assert attrs[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] == 5
    assert attrs[UpdateEntityStateAttribute.LATEST_VERSION] == "999.999.999"

    # Finish the install
    client.driver.receive_event(
        Event(
            type="firmware update finished",
            data={
                "source": "node",
                "event": "firmware update finished",
                "nodeId": 26,
                "result": {
                    "status": NodeFirmwareUpdateStatus.OK_NO_RESTART,
                    "success": True,
                    "reInterview": False,
                },
            },
        )
    )
    await install_task

    # The beta firmware is installed
    state = hass.states.get(NODE_UPDATE_ENTITY)
    assert state
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == (
        "999.999.999"
    )


@pytest.mark.parametrize("platforms", [[Platform.SWITCH, Platform.UPDATE]])
@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "climate_radio_thermostat_ct100_plus_different_endpoints",
    "integration",
)
async def test_beta_firmware_switch_on_during_failed_install(
    hass: HomeAssistant,
    client: MagicMock,
) -> None:
    """Test a failed stable install offers beta firmware turned on meanwhile."""
    # The first check offers only stable firmware
    client.async_send_command.return_value = FIRMWARE_UPDATES
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
    await hass.async_block_till_done()

    state = hass.states.get(NODE_UPDATE_ENTITY)
    assert state
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "11.2.4"

    # Start installing the stable firmware
    install_started = _mock_install_command(
        client, {"status": 254, "success": True, "reInterview": False}
    )
    install_task = hass.async_create_task(
        hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: NODE_UPDATE_ENTITY},
            blocking=True,
        )
    )
    await install_started.wait()

    # Turn the switch on during the install
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: NODE_BETA_FIRMWARE_SWITCH},
        blocking=True,
    )
    await asyncio.sleep(0)

    # Fail the install
    client.driver.receive_event(
        Event(
            type="firmware update finished",
            data={
                "source": "node",
                "event": "firmware update finished",
                "nodeId": 26,
                "result": {
                    "status": NodeFirmwareUpdateStatus.ERROR_TIMEOUT,
                    "success": False,
                    "reInterview": False,
                },
            },
        )
    )
    with pytest.raises(HomeAssistantError):
        await install_task
    await hass.async_block_till_done()

    # The check after the failed install offers the beta firmware
    state = hass.states.get(NODE_UPDATE_ENTITY)
    assert state
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == (
        "999.999.999"
    )


@pytest.mark.parametrize("platforms", [[Platform.SWITCH, Platform.UPDATE]])
@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "climate_radio_thermostat_ct100_plus_different_endpoints",
    "integration",
)
async def test_beta_firmware_switch_checks_stop_on_removal(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test checks running or queued when the update entity is removed stop."""
    # Run the first check
    client.async_send_command.return_value = FIRMWARE_UPDATES
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
    await hass.async_block_till_done()

    # Hold the checks for the node until release_check is set
    release_check = asyncio.Event()
    check_count = 0

    async def send_command(message: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        nonlocal check_count
        if message["nodeId"] == 26:
            check_count += 1
            await release_check.wait()
        return FIRMWARE_UPDATES

    client.async_send_command.side_effect = send_command

    # Toggle the switch quickly, so one check runs and one is queued
    for service in (SwitchService.TURN_ON, SwitchService.TURN_OFF):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: NODE_BETA_FIRMWARE_SWITCH},
            blocking=True,
        )
    await asyncio.sleep(0)
    assert check_count == 1

    # Remove the update entity while the first check waits
    entity_registry.async_remove(NODE_UPDATE_ENTITY)
    await asyncio.sleep(0)
    assert hass.states.get(NODE_UPDATE_ENTITY) is None

    # The queued check does not run
    release_check.set()
    await hass.async_block_till_done()

    assert check_count == 1

    # No daily check is scheduled for the removed entity
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(days=1, minutes=10))
    await hass.async_block_till_done()

    assert check_count == 1


@pytest.mark.parametrize("platforms", [[Platform.SWITCH, Platform.UPDATE]])
@pytest.mark.parametrize("check_fails", [False, True])
@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "climate_radio_thermostat_ct100_plus_different_endpoints",
    "integration",
)
async def test_beta_firmware_switch_check_result_dropped_on_disable(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    check_fails: bool,
) -> None:
    """Test a check that returns after the update entity was disabled writes no state."""
    # Run the first check
    client.async_send_command.return_value = FIRMWARE_UPDATES
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
    await hass.async_block_till_done()

    # Turn the switch on, so the beta firmware is offered
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: NODE_BETA_FIRMWARE_SWITCH},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(NODE_UPDATE_ENTITY)
    assert state
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == (
        "999.999.999"
    )

    # Hold the checks for the node until release_check is set
    release_check = asyncio.Event()
    check_count = 0

    async def send_command(message: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        nonlocal check_count
        if message["nodeId"] == 26:
            check_count += 1
            await release_check.wait()
            if check_fails:
                raise FailedZWaveCommand("test", 12, "test")
        return FIRMWARE_UPDATES

    client.async_send_command.side_effect = send_command

    # Turn the switch off, so a check starts that would drop the beta offer
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: NODE_BETA_FIRMWARE_SWITCH},
        blocking=True,
    )
    await asyncio.sleep(0)
    assert check_count == 1

    # Disable the update entity while the check waits
    entity_registry.async_update_entity(
        NODE_UPDATE_ENTITY, disabled_by=er.RegistryEntryDisabler.USER
    )
    await asyncio.sleep(0)
    assert hass.states.get(NODE_UPDATE_ENTITY) is None

    # The check result writes no state to the disabled entity
    release_check.set()
    await hass.async_block_till_done()

    assert check_count == 1
    assert "while it is disabled" not in caplog.text


@pytest.mark.usefixtures("climate_radio_thermostat_ct100_plus_different_endpoints")
async def test_beta_firmware_switch_off_restored_beta_offer_during_startup(
    hass: HomeAssistant,
    client: MagicMock,
) -> None:
    """Test a restored beta offer is dropped while the first check waits a day."""
    # Restore a beta offer and set up the integration with the switch off
    hass.set_state(CoreState.starting)
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    NODE_UPDATE_ENTITY,
                    STATE_ON,
                    {
                        UpdateEntityStateAttribute.INSTALLED_VERSION: "10.7",
                        UpdateEntityStateAttribute.LATEST_VERSION: "999.999.999",
                        UpdateEntityStateAttribute.SKIPPED_VERSION: None,
                    },
                ),
                {"latest_version_firmware": FIRMWARE_UPDATES["updates"][3]},
            )
        ],
    )
    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(NODE_UPDATE_ENTITY)
    assert state
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == (
        "999.999.999"
    )

    # The first check waits a day because hass is starting
    client.async_send_command.reset_mock()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
    await hass.async_block_till_done()

    client.async_send_command.assert_not_called()

    # The update entity offers no update
    state = hass.states.get(NODE_UPDATE_ENTITY)
    assert state
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "10.7"


def _controller_state_with_sdk_version(sdk_version: str | None) -> dict[str, Any]:
    """Return the controller state fixture data with an SDK version."""
    controller_state = load_json_object_fixture("controller_state.json", DOMAIN)
    controller_state["controller"]["sdkVersion"] = sdk_version
    return controller_state


@pytest.mark.parametrize("platforms", [[Platform.SWITCH, Platform.UPDATE]])
@pytest.mark.parametrize(
    "controller_state",
    [
        pytest.param(
            _controller_state_with_sdk_version(sdk_version="6.49.0"), id="too_old"
        ),
        pytest.param(
            _controller_state_with_sdk_version(sdk_version=None), id="unknown"
        ),
    ],
)
@pytest.mark.usefixtures("integration")
async def test_no_controller_update_entity_for_sdk_version(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
) -> None:
    """Test no controller update entity or beta firmware switch for the SDK version."""
    base_unique_id = f"{client.driver.controller.home_id}.1"

    assert hass.states.get(CONTROLLER_UPDATE_ENTITY) is None
    assert (
        entity_registry.async_get_entity_id(
            Platform.UPDATE, DOMAIN, f"{base_unique_id}.firmware_update"
        )
        is None
    )
    assert (
        entity_registry.async_get_entity_id(
            Platform.SWITCH, DOMAIN, f"{base_unique_id}.beta_firmware"
        )
        is None
    )


@pytest.mark.parametrize("platforms", [[Platform.SWITCH, Platform.UPDATE]])
@pytest.mark.usefixtures("multisensor_6", "integration")
async def test_no_node_update_entity_without_firmware_update_cc(
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    multisensor_6: Node,
) -> None:
    """Test no update entity or beta firmware switch without Firmware Update MD CC."""
    base_unique_id = f"{client.driver.controller.home_id}.{multisensor_6.node_id}"

    assert (
        entity_registry.async_get_entity_id(
            Platform.UPDATE, DOMAIN, f"{base_unique_id}.firmware_update"
        )
        is None
    )
    assert (
        entity_registry.async_get_entity_id(
            Platform.SWITCH, DOMAIN, f"{base_unique_id}.beta_firmware"
        )
        is None
    )
