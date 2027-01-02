"""Test ZHA WebSocket API."""

import asyncio
from binascii import unhexlify
from collections.abc import Callable, Coroutine, Generator
from copy import deepcopy
import logging
from typing import TYPE_CHECKING, Any
from unittest.mock import ANY, AsyncMock, call, patch

import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser
from pytest_homeassistant.typing import MockHAClientWebSocket, WebSocketGenerator
from zha.application.const import (
    ATTR_ATTRIBUTE,
    ATTR_CLUSTER_ID,
    ATTR_CLUSTER_TYPE,
    ATTR_ENDPOINT_ID,
    ATTR_ENDPOINT_NAMES,
    ATTR_IEEE,
    ATTR_MANUFACTURER,
    ATTR_MODEL,
    ATTR_NEIGHBORS,
    ATTR_QUIRK_APPLIED,
    ATTR_TYPE,
    CLUSTER_TYPE_IN,
)
from zha.application.platforms.sensor import RSSISensor
from zha.zigbee.device import (
    ClusterBindEvent,
    ClusterConfigureReportingEvent,
    DeviceConfiguredEvent,
    ZigbeeDevice,
)
import zigpy.backups
from zigpy.const import SIG_EP_INPUT, SIG_EP_OUTPUT, SIG_EP_PROFILE, SIG_EP_TYPE
from zigpy.device import GreenPowerDevice as ZigpyGreenPowerDevice
import zigpy.exceptions
import zigpy.profiles.zha
import zigpy.types
from zigpy.types.named import EUI64
import zigpy.util
from zigpy.zcl.clusters import closures, general, security
from zigpy.zcl.clusters.general import Groups
import zigpy.zdo.types as zdo_types
from zigpy.zgp.types import ApplicationID, SrcID
from zigpy.zgp.util import synthetic_ieee

from homeassistant.components.websocket_api import (
    ERR_HOME_ASSISTANT_ERROR,
    ERR_INVALID_FORMAT,
    ERR_NOT_FOUND,
    ERR_NOT_SUPPORTED,
    TYPE_RESULT,
)

# pylint: disable-next=home-assistant-component-root-import
from homeassistant.components.websocket_api.const import SIGNAL_WEBSOCKET_DISCONNECTED
from homeassistant.components.zha import DOMAIN
from homeassistant.components.zha.const import (
    ATTR_DURATION,
    ATTR_INSTALL_CODE,
    ATTR_QR_CODE,
    ATTR_SOURCE_IEEE,
    EZSP_OVERWRITE_EUI64,
    ZHAService,
)
from homeassistant.components.zha.helpers import (
    DEBUG_LEVELS,
    ZHADeviceProxy,
    ZHAGatewayProxy,
    get_zha_gateway,
    get_zha_gateway_proxy,
)
from homeassistant.components.zha.websocket_api import (
    ATTR_TARGET_IEEE,
    BINDINGS,
    GROUP_ID,
    GROUP_IDS,
    GROUP_NAME,
    ID,
    TYPE,
    async_load_api,
)
from homeassistant.const import ATTR_NAME, Platform
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .conftest import FIXTURE_GRP_ID, FIXTURE_GRP_NAME
from .data import BASE_CUSTOM_CONFIGURATION, CONFIG_WITH_ALARM_OPTIONS

IEEE_SWITCH_DEVICE = "01:2d:6f:00:0a:90:69:e7"
IEEE_GROUPABLE_DEVICE = "01:2d:6f:00:0a:90:69:e8"
IEEE_UNKNOWN_DEVICE = "28:6d:97:00:01:04:11:8c"
GREEN_POWER_SRC_ID = SrcID(0x12345678)
IEEE_GREEN_POWER_DEVICE = str(synthetic_ieee(GREEN_POWER_SRC_ID))

if TYPE_CHECKING:
    from zigpy.application import ControllerApplication


@pytest.fixture(autouse=True)
def required_platform_only():
    """Only set up the required and required base platforms to speed up tests."""
    with patch(
        "homeassistant.components.zha.PLATFORMS",
        (
            Platform.ALARM_CONTROL_PANEL,
            Platform.SELECT,
            Platform.SENSOR,
            Platform.SWITCH,
        ),
    ):
        yield


@pytest.fixture
def speed_up_radio_mgr():
    """Speed up the radio manager connection time by removing delays.

    This fixture replaces the fixture in conftest.py by patching the connect
    and shutdown delays to 0 to allow waiting for the patched delays when
    running tests with time frozen, which otherwise blocks forever.
    """
    with (
        patch("homeassistant.components.zha.radio_manager.CONNECT_DELAY_S", 0),
        patch("zha.application.gateway.SHUT_DOWN_DELAY_S", 0),
    ):
        yield


@pytest.fixture
async def zha_client(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    setup_zha: Callable[..., Coroutine[None]],
    zigpy_device_mock: Callable[..., ZigbeeDevice],
) -> MockHAClientWebSocket:
    """Get ZHA WebSocket client."""

    await setup_zha()
    gateway = get_zha_gateway(hass)

    zigpy_device_switch = zigpy_device_mock(
        {
            1: {
                SIG_EP_INPUT: [general.OnOff.cluster_id, general.Basic.cluster_id],
                SIG_EP_OUTPUT: [],
                SIG_EP_TYPE: zigpy.profiles.zha.DeviceType.ON_OFF_SWITCH,
                SIG_EP_PROFILE: zigpy.profiles.zha.PROFILE_ID,
            }
        },
        ieee=IEEE_SWITCH_DEVICE,
    )

    zigpy_device_groupable = zigpy_device_mock(
        {
            1: {
                SIG_EP_INPUT: [
                    general.OnOff.cluster_id,
                    general.Basic.cluster_id,
                    general.Groups.cluster_id,
                ],
                SIG_EP_OUTPUT: [],
                SIG_EP_TYPE: zigpy.profiles.zha.DeviceType.ON_OFF_SWITCH,
                SIG_EP_PROFILE: zigpy.profiles.zha.PROFILE_ID,
            }
        },
        ieee=IEEE_GROUPABLE_DEVICE,
    )

    gateway.get_or_create_device(zigpy_device_switch)
    await gateway.async_device_initialized(zigpy_device_switch)
    await hass.async_block_till_done(wait_background_tasks=True)

    gateway.get_or_create_device(zigpy_device_groupable)
    await gateway.async_device_initialized(zigpy_device_groupable)
    await hass.async_block_till_done(wait_background_tasks=True)

    # load the ZHA API
    async_load_api(hass)
    return await hass_ws_client(hass)


async def test_device_clusters(hass: HomeAssistant, zha_client) -> None:
    """Test getting device cluster info."""
    await zha_client.send_json(
        {ID: 5, TYPE: "zha/devices/clusters", ATTR_IEEE: IEEE_SWITCH_DEVICE}
    )

    msg = await zha_client.receive_json()

    assert len(msg["result"]) == 2

    cluster_infos = sorted(msg["result"], key=lambda k: k[ID])

    cluster_info = cluster_infos[0]
    assert cluster_info[TYPE] == CLUSTER_TYPE_IN
    assert cluster_info[ID] == 0
    assert cluster_info[ATTR_NAME] == "Basic"

    cluster_info = cluster_infos[1]
    assert cluster_info[TYPE] == CLUSTER_TYPE_IN
    assert cluster_info[ID] == 6
    assert cluster_info[ATTR_NAME] == "OnOff"


async def test_device_cluster_attributes(zha_client) -> None:
    """Test getting device cluster attributes."""
    await zha_client.send_json(
        {
            ID: 5,
            TYPE: "zha/devices/clusters/attributes",
            ATTR_ENDPOINT_ID: 1,
            ATTR_IEEE: IEEE_SWITCH_DEVICE,
            ATTR_CLUSTER_ID: 6,
            ATTR_CLUSTER_TYPE: CLUSTER_TYPE_IN,
        }
    )

    msg = await zha_client.receive_json()

    attributes = msg["result"]
    assert len(attributes) == 7

    for attribute in attributes:
        assert attribute[ID] is not None
        assert attribute[ATTR_NAME] is not None


async def test_device_cluster_commands(zha_client) -> None:
    """Test getting device cluster commands."""
    await zha_client.send_json(
        {
            ID: 5,
            TYPE: "zha/devices/clusters/commands",
            ATTR_ENDPOINT_ID: 1,
            ATTR_IEEE: IEEE_SWITCH_DEVICE,
            ATTR_CLUSTER_ID: 6,
            ATTR_CLUSTER_TYPE: CLUSTER_TYPE_IN,
        }
    )

    msg = await zha_client.receive_json()

    commands = msg["result"]
    assert len(commands) == 6

    for command in commands:
        assert command[ID] is not None
        assert command[ATTR_NAME] is not None
        assert command[TYPE] is not None


@pytest.mark.freeze_time("2023-09-23 20:16:00+00:00")
async def test_list_devices(zha_client) -> None:
    """Test getting ZHA devices."""
    await zha_client.send_json({ID: 5, TYPE: "zha/devices"})

    msg = await zha_client.receive_json()

    devices = msg["result"]
    assert len(devices) == 3  # the coordinator is included as well

    msg_id = 100
    for device in devices:
        msg_id += 1
        assert device[ATTR_IEEE] is not None
        assert device[ATTR_MANUFACTURER] is not None
        assert device[ATTR_MODEL] is not None
        assert device[ATTR_NAME] is not None
        assert device[ATTR_QUIRK_APPLIED] is not None
        assert device["entities"] is not None
        assert device[ATTR_NEIGHBORS] is not None
        assert device[ATTR_ENDPOINT_NAMES] is not None

        for entity_reference in device["entities"]:
            assert entity_reference[ATTR_NAME] == device[ATTR_NAME]
            assert entity_reference["entity_id"] is not None

        await zha_client.send_json(
            {ID: msg_id, TYPE: "zha/device", ATTR_IEEE: device[ATTR_IEEE]}
        )
        msg = await zha_client.receive_json()
        device2 = msg["result"]
        assert device == device2


async def test_device_info_area(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    setup_zha: Callable[..., Coroutine[None]],
    zigpy_device_mock: Callable[..., ZigbeeDevice],
) -> None:
    """Test the device info area_id reflects the registry device's effective area.

    ZHA registers all its devices as top-level (never via ``parent_device_id``),
    so a device's effective area equals its own ``area_id``.
    """
    await setup_zha()
    gateway = get_zha_gateway(hass)
    gateway_proxy: ZHAGatewayProxy = get_zha_gateway_proxy(hass)

    zigpy_device = zigpy_device_mock(
        {
            1: {
                SIG_EP_INPUT: [general.OnOff.cluster_id, general.Basic.cluster_id],
                SIG_EP_OUTPUT: [],
                SIG_EP_TYPE: zigpy.profiles.zha.DeviceType.ON_OFF_SWITCH,
                SIG_EP_PROFILE: zigpy.profiles.zha.PROFILE_ID,
            }
        },
        ieee=IEEE_SWITCH_DEVICE,
    )

    gateway.get_or_create_device(zigpy_device)
    await gateway.async_device_initialized(zigpy_device)
    await hass.async_block_till_done(wait_background_tasks=True)

    zha_device_proxy: ZHADeviceProxy = gateway_proxy.get_device_proxy(zigpy_device.ieee)

    assert zha_device_proxy.zha_device_info["area_id"] is None

    area = area_registry.async_create("Kitchen")
    device_registry.async_update_device(zha_device_proxy.device_id, area_id=area.id)

    assert zha_device_proxy.zha_device_info["area_id"] == area.id


async def test_get_zha_config(zha_client) -> None:
    """Test getting ZHA custom configuration."""
    await zha_client.send_json({ID: 5, TYPE: "zha/configuration"})

    msg = await zha_client.receive_json()

    configuration = msg["result"]
    assert configuration == BASE_CUSTOM_CONFIGURATION


async def test_get_zha_config_with_alarm(
    hass: HomeAssistant,
    zha_client,
    zigpy_device_mock: Callable[..., ZigbeeDevice],
) -> None:
    """Test getting ZHA custom configuration."""

    gateway = get_zha_gateway(hass)
    gateway_proxy: ZHAGatewayProxy = get_zha_gateway_proxy(hass)

    zigpy_device_ias = zigpy_device_mock(
        {
            1: {
                SIG_EP_INPUT: [security.IasAce.cluster_id],
                SIG_EP_OUTPUT: [],
                SIG_EP_TYPE: zigpy.profiles.zha.DeviceType.IAS_ANCILLARY_CONTROL,
                SIG_EP_PROFILE: zigpy.profiles.zha.PROFILE_ID,
            }
        },
    )

    gateway.get_or_create_device(zigpy_device_ias)
    await gateway.async_device_initialized(zigpy_device_ias)
    await hass.async_block_till_done(wait_background_tasks=True)
    zha_device_proxy: ZHADeviceProxy = gateway_proxy.get_device_proxy(
        zigpy_device_ias.ieee
    )

    await zha_client.send_json({ID: 5, TYPE: "zha/configuration"})

    msg = await zha_client.receive_json()

    configuration = msg["result"]
    assert configuration == CONFIG_WITH_ALARM_OPTIONS

    # test that the alarm options are not in the config when we remove the device
    zha_device_proxy.gateway_proxy.gateway.device_removed(zha_device_proxy.device)
    await hass.async_block_till_done()
    await zha_client.send_json({ID: 6, TYPE: "zha/configuration"})

    msg = await zha_client.receive_json()

    configuration = msg["result"]
    assert configuration == BASE_CUSTOM_CONFIGURATION


async def test_update_zha_config(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    zha_client,
    app_controller: ControllerApplication,
) -> None:
    """Test updating ZHA custom configuration."""
    configuration: dict = deepcopy(BASE_CUSTOM_CONFIGURATION)
    configuration["data"]["zha_options"]["default_light_transition"] = 10

    with patch(
        "bellows.zigbee.application.ControllerApplication.new",
        return_value=app_controller,
    ):
        await zha_client.send_json(
            {ID: 5, TYPE: "zha/configuration/update", "data": configuration["data"]}
        )
        msg = await zha_client.receive_json()
        assert msg["success"]

    await zha_client.send_json({ID: 6, TYPE: "zha/configuration"})
    msg = await zha_client.receive_json()
    test_configuration = msg["result"]
    assert test_configuration == configuration

    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_device_not_found(zha_client) -> None:
    """Test not found response from get device API."""
    await zha_client.send_json(
        {ID: 6, TYPE: "zha/device", ATTR_IEEE: "28:6d:97:00:01:04:11:8c"}
    )
    msg = await zha_client.receive_json()
    assert msg["id"] == 6
    assert msg["type"] == TYPE_RESULT
    assert not msg["success"]
    assert msg["error"]["code"] == ERR_NOT_FOUND


async def test_list_groups(zha_client) -> None:
    """Test getting ZHA zigbee groups."""
    await zha_client.send_json({ID: 7, TYPE: "zha/groups"})

    msg = await zha_client.receive_json()
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT

    groups = msg["result"]
    assert len(groups) == 1

    for group in groups:
        assert group["group_id"] == FIXTURE_GRP_ID
        assert group["name"] == FIXTURE_GRP_NAME
        assert group["members"] == []


async def test_get_group(zha_client) -> None:
    """Test getting a specific ZHA zigbee group."""
    await zha_client.send_json({ID: 8, TYPE: "zha/group", GROUP_ID: FIXTURE_GRP_ID})

    msg = await zha_client.receive_json()
    assert msg["id"] == 8
    assert msg["type"] == TYPE_RESULT

    group = msg["result"]
    assert group is not None
    assert group["group_id"] == FIXTURE_GRP_ID
    assert group["name"] == FIXTURE_GRP_NAME
    assert group["members"] == []


async def test_get_group_not_found(zha_client) -> None:
    """Test not found response from get group API."""
    await zha_client.send_json({ID: 9, TYPE: "zha/group", GROUP_ID: 1_234_567})

    msg = await zha_client.receive_json()

    assert msg["id"] == 9
    assert msg["type"] == TYPE_RESULT
    assert not msg["success"]
    assert msg["error"]["code"] == ERR_NOT_FOUND


async def test_list_groupable_devices(
    hass: HomeAssistant, zha_client, zigpy_app_controller
) -> None:
    """Test getting ZHA devices that have a group cluster."""
    # Ensure the coordinator doesn't have a group cluster
    coordinator = zigpy_app_controller.get_device(nwk=0x0000)

    del coordinator.endpoints[1].in_clusters[Groups.cluster_id]

    await zha_client.send_json({ID: 10, TYPE: "zha/devices/groupable"})

    msg = await zha_client.receive_json()
    assert msg["id"] == 10
    assert msg["type"] == TYPE_RESULT

    device_endpoints = msg["result"]
    assert len(device_endpoints) == 1

    for endpoint in device_endpoints:
        assert endpoint["device"][ATTR_IEEE] == "01:2d:6f:00:0a:90:69:e8"
        assert endpoint["device"][ATTR_MANUFACTURER] is not None
        assert endpoint["device"][ATTR_MODEL] is not None
        assert endpoint["device"][ATTR_NAME] is not None
        assert endpoint["device"][ATTR_QUIRK_APPLIED] is not None
        assert endpoint["device"]["entities"] is not None
        assert endpoint["endpoint_id"] is not None
        assert endpoint["entities"] is not None

        for entity_reference in endpoint["device"]["entities"]:
            assert entity_reference[ATTR_NAME] is not None
            assert entity_reference["entity_id"] is not None

        if len(endpoint["entities"]) == 1:
            assert endpoint["entities"][0]["original_name"] is None
        else:
            for entity_reference in endpoint["entities"]:
                assert entity_reference["original_name"] is not None

    # Make sure there are no groupable devices when the device is unavailable
    # Make device unavailable
    get_zha_gateway_proxy(hass).device_proxies[
        EUI64.convert(IEEE_GROUPABLE_DEVICE)
    ].device.available = False
    await hass.async_block_till_done(wait_background_tasks=True)

    await zha_client.send_json({ID: 11, TYPE: "zha/devices/groupable"})

    msg = await zha_client.receive_json()
    assert msg["id"] == 11
    assert msg["type"] == TYPE_RESULT

    device_endpoints = msg["result"]
    assert len(device_endpoints) == 0


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_list_groupable_devices_device_bound_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    zha_client: MockHAClientWebSocket,
) -> None:
    """Test entities without an endpoint are left out of the groupable devices."""
    entity_refs = get_zha_gateway_proxy(hass).ha_entity_refs[
        EUI64.convert(IEEE_GROUPABLE_DEVICE)
    ]
    device_bound = {
        entity_ref.ha_entity_id
        for entity_ref in entity_refs
        if isinstance(entity_ref.entity_data.entity, RSSISensor)
    }
    assert len(device_bound) == 2  # RSSI and LQI
    original_names = {
        entity_ref.ha_entity_id: entity_registry.async_get(
            entity_ref.ha_entity_id
        ).original_name
        for entity_ref in entity_refs
    }

    await zha_client.send_json({ID: 10, TYPE: "zha/devices/groupable"})
    msg = await zha_client.receive_json()

    assert msg["success"]
    [endpoint] = [
        endpoint
        for endpoint in msg["result"]
        if endpoint["device"][ATTR_IEEE] == IEEE_GROUPABLE_DEVICE
    ]
    assert endpoint["endpoint_id"] == 1
    assert sorted(entity["original_name"] or "" for entity in endpoint["entities"]) == (
        sorted(
            original_name or ""
            for entity_id, original_name in original_names.items()
            if entity_id not in device_bound
        )
    )


async def _async_add_green_power_device(
    hass: HomeAssistant,
) -> ZigpyGreenPowerDevice:
    """Join a Green Power device."""
    gateway = get_zha_gateway(hass)
    zigpy_gpd = ZigpyGreenPowerDevice(
        gateway.application_controller,
        application_id=ApplicationID.SrcID,
        src_id=GREEN_POWER_SRC_ID,
    )
    gateway.application_controller.devices[zigpy_gpd.ieee] = zigpy_gpd
    gateway.get_or_create_device(zigpy_gpd)
    await gateway.async_device_initialized(zigpy_gpd)
    await hass.async_block_till_done(wait_background_tasks=True)

    return zigpy_gpd


async def test_green_power_device_listings(hass: HomeAssistant, zha_client) -> None:
    """Test that a Green Power device does not break device-wide listings."""
    zigpy_gpd = await _async_add_green_power_device(hass)

    assert zigpy_gpd.ieee in get_zha_gateway_proxy(hass).device_proxies

    await zha_client.send_json({ID: 10, TYPE: "zha/devices"})
    msg = await zha_client.receive_json()
    assert msg["success"]
    assert str(zigpy_gpd.ieee) in {device[ATTR_IEEE] for device in msg["result"]}

    await zha_client.send_json({ID: 11, TYPE: "zha/devices/groupable"})
    msg = await zha_client.receive_json()
    assert msg["success"]
    groupable = {endpoint["device"][ATTR_IEEE] for endpoint in msg["result"]}
    assert IEEE_GROUPABLE_DEVICE in groupable
    assert str(zigpy_gpd.ieee) not in groupable

    await zha_client.send_json(
        {ID: 12, TYPE: "zha/devices/bindable", ATTR_IEEE: IEEE_SWITCH_DEVICE}
    )
    msg = await zha_client.receive_json()
    assert msg["success"]
    assert str(zigpy_gpd.ieee) not in {device[ATTR_IEEE] for device in msg["result"]}

    # A GPD source has no clusters to bind from, not even to the coordinator
    await zha_client.send_json(
        {ID: 13, TYPE: "zha/devices/bindable", ATTR_IEEE: str(zigpy_gpd.ieee)}
    )
    msg = await zha_client.receive_json()
    assert msg["success"]
    assert msg["result"] == []

    # A GPD target has no clusters to bind to, so nothing is sent
    await zha_client.send_json(
        {
            ID: 14,
            TYPE: "zha/devices/bind",
            ATTR_SOURCE_IEEE: IEEE_SWITCH_DEVICE,
            ATTR_TARGET_IEEE: str(zigpy_gpd.ieee),
        }
    )
    msg = await zha_client.receive_json()
    assert msg["success"]


@pytest.mark.parametrize(
    "command",
    [
        pytest.param({TYPE: "zha/devices/clusters"}, id="clusters"),
        pytest.param(
            {
                TYPE: "zha/devices/clusters/attributes",
                ATTR_ENDPOINT_ID: 1,
                ATTR_CLUSTER_ID: 6,
                ATTR_CLUSTER_TYPE: CLUSTER_TYPE_IN,
            },
            id="attributes",
        ),
        pytest.param(
            {
                TYPE: "zha/devices/clusters/commands",
                ATTR_ENDPOINT_ID: 1,
                ATTR_CLUSTER_ID: 6,
                ATTR_CLUSTER_TYPE: CLUSTER_TYPE_IN,
            },
            id="commands",
        ),
    ],
)
async def test_green_power_device_clusters(
    hass: HomeAssistant,
    zha_client: MockHAClientWebSocket,
    command: dict[str, Any],
) -> None:
    """Test that a Green Power device has no clusters to list."""
    await _async_add_green_power_device(hass)

    await zha_client.send_json({ID: 5, ATTR_IEEE: IEEE_GREEN_POWER_DEVICE, **command})
    msg = await zha_client.receive_json()

    assert msg["success"]
    assert msg["result"] == []


@pytest.mark.parametrize(
    ("ieee", "read_calls", "result"),
    [
        pytest.param(IEEE_SWITCH_DEVICE, 1, "True", id="zigbee"),
        pytest.param(IEEE_GREEN_POWER_DEVICE, 0, "None", id="green_power"),
    ],
)
async def test_read_zigbee_cluster_attribute(
    hass: HomeAssistant,
    zha_client: MockHAClientWebSocket,
    ieee: str,
    read_calls: int,
    result: str,
) -> None:
    """Test reading a cluster attribute value."""
    await _async_add_green_power_device(hass)
    cluster = (
        get_zha_gateway(hass)
        .get_device(EUI64.convert(IEEE_SWITCH_DEVICE))
        .async_get_cluster(1, general.OnOff.cluster_id)
    )

    with patch.object(
        cluster, "read_attributes", AsyncMock(return_value=({0: True}, {}))
    ) as read_mock:
        await zha_client.send_json(
            {
                ID: 5,
                TYPE: "zha/devices/clusters/attributes/value",
                ATTR_IEEE: ieee,
                ATTR_ENDPOINT_ID: 1,
                ATTR_CLUSTER_ID: general.OnOff.cluster_id,
                ATTR_CLUSTER_TYPE: CLUSTER_TYPE_IN,
                ATTR_ATTRIBUTE: 0,
            }
        )
        msg = await zha_client.receive_json()

    assert msg["success"]
    assert msg["result"] == result
    assert read_mock.call_count == read_calls


async def test_read_zigbee_cluster_attribute_device_not_found(
    zha_client: MockHAClientWebSocket,
) -> None:
    """Test reading a cluster attribute of an unknown device."""
    await zha_client.send_json(
        {
            ID: 5,
            TYPE: "zha/devices/clusters/attributes/value",
            ATTR_IEEE: IEEE_UNKNOWN_DEVICE,
            ATTR_ENDPOINT_ID: 1,
            ATTR_CLUSTER_ID: general.OnOff.cluster_id,
            ATTR_CLUSTER_TYPE: CLUSTER_TYPE_IN,
            ATTR_ATTRIBUTE: 0,
        }
    )
    msg = await zha_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == ERR_NOT_FOUND


async def test_read_zigbee_cluster_attribute_radio_failure(
    hass: HomeAssistant, zha_client: MockHAClientWebSocket
) -> None:
    """Test a failed cluster attribute read is reported as a readable error."""
    cluster = (
        get_zha_gateway(hass)
        .get_device(EUI64.convert(IEEE_SWITCH_DEVICE))
        .async_get_cluster(1, general.OnOff.cluster_id)
    )

    with patch.object(
        cluster,
        "read_attributes",
        AsyncMock(
            side_effect=zigpy.exceptions.DeliveryError("Failed to deliver packet", 225)
        ),
    ):
        await zha_client.send_json(
            {
                ID: 5,
                TYPE: "zha/devices/clusters/attributes/value",
                ATTR_IEEE: IEEE_SWITCH_DEVICE,
                ATTR_ENDPOINT_ID: 1,
                ATTR_CLUSTER_ID: general.OnOff.cluster_id,
                ATTR_CLUSTER_TYPE: CLUSTER_TYPE_IN,
                ATTR_ATTRIBUTE: 0,
            }
        )
        msg = await zha_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == ERR_HOME_ASSISTANT_ERROR
    assert msg["error"]["message"] == "Failed to send request: Failed to deliver packet"


async def test_get_bindable_devices_device_not_found(
    zha_client: MockHAClientWebSocket,
) -> None:
    """Test listing the bindable devices of an unknown device."""
    await zha_client.send_json(
        {ID: 5, TYPE: "zha/devices/bindable", ATTR_IEEE: IEEE_UNKNOWN_DEVICE}
    )
    msg = await zha_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == ERR_NOT_FOUND


async def test_get_zha_config_with_green_power_device(
    hass: HomeAssistant, zha_client: MockHAClientWebSocket
) -> None:
    """Test a Green Power device is skipped when looking for alarm clusters."""
    await _async_add_green_power_device(hass)

    await zha_client.send_json({ID: 5, TYPE: "zha/configuration"})
    msg = await zha_client.receive_json()

    assert msg["result"] == BASE_CUSTOM_CONFIGURATION


async def test_add_group(hass: HomeAssistant, zha_client) -> None:
    """Test adding and getting a new ZHA zigbee group."""
    await zha_client.send_json(
        {
            ID: 12,
            TYPE: "zha/group/add",
            GROUP_NAME: "new_group",
            "members": [{"ieee": IEEE_GROUPABLE_DEVICE, "endpoint_id": 1}],
        }
    )

    msg = await zha_client.receive_json()
    assert msg["id"] == 12
    assert msg["type"] == TYPE_RESULT

    added_group = msg["result"]

    groupable_device = get_zha_gateway_proxy(hass).device_proxies[
        EUI64.convert(IEEE_GROUPABLE_DEVICE)
    ]

    assert added_group["name"] == "new_group"
    assert len(added_group["members"]) == 1
    assert added_group["members"][0]["device"]["ieee"] == IEEE_GROUPABLE_DEVICE
    assert (
        added_group["members"][0]["device"]["device_reg_id"]
        == groupable_device.device_id
    )

    await zha_client.send_json({ID: 13, TYPE: "zha/groups"})

    msg = await zha_client.receive_json()
    assert msg["id"] == 13
    assert msg["type"] == TYPE_RESULT

    groups = msg["result"]
    assert len(groups) == 2

    for group in groups:
        assert group["name"] == FIXTURE_GRP_NAME or group["name"] == "new_group"


async def test_add_group_duplicate_name(zha_client) -> None:
    """Test adding a group with a name that is already used."""
    await zha_client.send_json(
        {ID: 12, TYPE: "zha/group/add", GROUP_NAME: FIXTURE_GRP_NAME}
    )

    msg = await zha_client.receive_json()
    assert msg["id"] == 12
    assert msg["type"] == TYPE_RESULT
    assert not msg["success"]
    assert msg["error"]["code"] == ERR_INVALID_FORMAT
    assert msg["error"]["message"] == (
        f"A group named '{FIXTURE_GRP_NAME}' already exists"
    )


async def test_remove_group(zha_client) -> None:
    """Test removing a new ZHA zigbee group."""

    await zha_client.send_json({ID: 14, TYPE: "zha/groups"})

    msg = await zha_client.receive_json()
    assert msg["id"] == 14
    assert msg["type"] == TYPE_RESULT

    groups = msg["result"]
    assert len(groups) == 1

    await zha_client.send_json(
        {ID: 15, TYPE: "zha/group/remove", GROUP_IDS: [FIXTURE_GRP_ID]}
    )

    msg = await zha_client.receive_json()
    assert msg["id"] == 15
    assert msg["type"] == TYPE_RESULT

    groups_remaining = msg["result"]
    assert len(groups_remaining) == 0

    await zha_client.send_json({ID: 16, TYPE: "zha/groups"})

    msg = await zha_client.receive_json()
    assert msg["id"] == 16
    assert msg["type"] == TYPE_RESULT

    groups = msg["result"]
    assert len(groups) == 0


async def test_add_group_member(hass: HomeAssistant, zha_client) -> None:
    """Test adding a ZHA zigbee group member."""
    await zha_client.send_json(
        {
            ID: 12,
            TYPE: "zha/group/add",
            GROUP_NAME: "new_group",
        }
    )

    msg = await zha_client.receive_json()
    assert msg["id"] == 12
    assert msg["type"] == TYPE_RESULT

    added_group = msg["result"]

    assert len(added_group["members"]) == 0

    await zha_client.send_json(
        {
            ID: 13,
            TYPE: "zha/group/members/add",
            GROUP_ID: added_group["group_id"],
            "members": [{"ieee": IEEE_GROUPABLE_DEVICE, "endpoint_id": 1}],
        }
    )

    msg = await zha_client.receive_json()
    assert msg["id"] == 13
    assert msg["type"] == TYPE_RESULT

    added_group = msg["result"]

    assert len(added_group["members"]) == 1
    assert added_group["name"] == "new_group"
    assert added_group["members"][0]["device"]["ieee"] == IEEE_GROUPABLE_DEVICE


async def test_remove_group_member(hass: HomeAssistant, zha_client) -> None:
    """Test removing a ZHA zigbee group member."""
    await zha_client.send_json(
        {
            ID: 12,
            TYPE: "zha/group/add",
            GROUP_NAME: "new_group",
            "members": [{"ieee": IEEE_GROUPABLE_DEVICE, "endpoint_id": 1}],
        }
    )

    msg = await zha_client.receive_json()
    assert msg["id"] == 12
    assert msg["type"] == TYPE_RESULT

    added_group = msg["result"]

    assert added_group["name"] == "new_group"
    assert len(added_group["members"]) == 1
    assert added_group["members"][0]["device"]["ieee"] == IEEE_GROUPABLE_DEVICE

    await zha_client.send_json(
        {
            ID: 13,
            TYPE: "zha/group/members/remove",
            GROUP_ID: added_group["group_id"],
            "members": [{"ieee": IEEE_GROUPABLE_DEVICE, "endpoint_id": 1}],
        }
    )

    msg = await zha_client.receive_json()
    assert msg["id"] == 13
    assert msg["type"] == TYPE_RESULT

    added_group = msg["result"]
    assert len(added_group["members"]) == 0


@pytest.fixture
async def app_controller(
    hass: HomeAssistant,
    setup_zha: Callable[..., Coroutine[None]],
    zigpy_app_controller: ControllerApplication,
) -> ControllerApplication:
    """Fixture for zigpy Application Controller."""
    await setup_zha()
    zigpy_app_controller.permit.reset_mock()
    return zigpy_app_controller


@pytest.mark.parametrize(
    ("params", "duration", "node"),
    [
        ({}, 60, None),
        ({ATTR_DURATION: 30}, 30, None),
        (
            {ATTR_DURATION: 33, ATTR_IEEE: "aa:bb:cc:dd:aa:bb:cc:dd"},
            33,
            zigpy.types.EUI64.convert("aa:bb:cc:dd:aa:bb:cc:dd"),
        ),
        (
            {ATTR_IEEE: "aa:bb:cc:dd:aa:bb:cc:d1"},
            60,
            zigpy.types.EUI64.convert("aa:bb:cc:dd:aa:bb:cc:d1"),
        ),
    ],
)
async def test_permit_ha12(
    hass: HomeAssistant,
    app_controller: ControllerApplication,
    hass_admin_user: MockUser,
    params,
    duration,
    node,
) -> None:
    """Test permit service."""

    await hass.services.async_call(
        DOMAIN, ZHAService.PERMIT, params, True, Context(user_id=hass_admin_user.id)
    )
    assert app_controller.permit.await_count == 1
    assert app_controller.permit.await_args[1]["time_s"] == duration
    assert app_controller.permit.await_args[1]["node"] == node
    assert app_controller.permit_with_link_key.call_count == 0


IC_TEST_PARAMS = (
    (
        {
            ATTR_SOURCE_IEEE: IEEE_SWITCH_DEVICE,
            ATTR_INSTALL_CODE: "5279-7BF4-A508-4DAA-8E17-12B6-1741-CA02-4051",
        },
        zigpy.types.EUI64.convert(IEEE_SWITCH_DEVICE),
        zigpy.util.convert_install_code(
            unhexlify("52797BF4A5084DAA8E1712B61741CA024051")
        ),
    ),
    (
        {
            ATTR_SOURCE_IEEE: IEEE_SWITCH_DEVICE,
            ATTR_INSTALL_CODE: "52797BF4A5084DAA8E1712B61741CA024051",
        },
        zigpy.types.EUI64.convert(IEEE_SWITCH_DEVICE),
        zigpy.util.convert_install_code(
            unhexlify("52797BF4A5084DAA8E1712B61741CA024051")
        ),
    ),
)


@pytest.mark.parametrize(("params", "src_ieee", "code"), IC_TEST_PARAMS)
async def test_permit_with_install_code(
    hass: HomeAssistant,
    app_controller: ControllerApplication,
    hass_admin_user: MockUser,
    params,
    src_ieee,
    code,
) -> None:
    """Test permit service with install code."""

    await hass.services.async_call(
        DOMAIN, ZHAService.PERMIT, params, True, Context(user_id=hass_admin_user.id)
    )
    assert app_controller.permit.await_count == 0
    assert app_controller.permit_with_link_key.call_count == 1
    assert app_controller.permit_with_link_key.await_args[1]["time_s"] == 60
    assert app_controller.permit_with_link_key.await_args[1]["node"] == src_ieee
    assert app_controller.permit_with_link_key.await_args[1]["link_key"] == code


IC_FAIL_PARAMS = (
    {
        # wrong install code
        ATTR_SOURCE_IEEE: IEEE_SWITCH_DEVICE,
        ATTR_INSTALL_CODE: "5279-7BF4-A508-4DAA-8E17-12B6-1741-CA02-4052",
    },
    # incorrect service params
    {ATTR_INSTALL_CODE: "5279-7BF4-A508-4DAA-8E17-12B6-1741-CA02-4051"},
    {ATTR_SOURCE_IEEE: IEEE_SWITCH_DEVICE},
    {
        # incorrect service params
        ATTR_INSTALL_CODE: "5279-7BF4-A508-4DAA-8E17-12B6-1741-CA02-4051",
        ATTR_QR_CODE: "Z:000D6FFFFED4163B$I:52797BF4A5084DAA8E1712B61741CA024051",
    },
    {
        # incorrect service params
        ATTR_SOURCE_IEEE: IEEE_SWITCH_DEVICE,
        ATTR_QR_CODE: "Z:000D6FFFFED4163B$I:52797BF4A5084DAA8E1712B61741CA024051",
    },
    {
        # good regex match, but bad code
        ATTR_QR_CODE: "Z:000D6FFFFED4163B$I:52797BF4A5084DAA8E1712B61741CA024052"
    },
    {
        # good aqara regex match, but bad code
        ATTR_QR_CODE: (
            "G$M:751$S:357S00001579$D:000000000F350FFD%Z$A:04CF8CDF"
            "3C3C3C3C$I:52797BF4A5084DAA8E1712B61741CA024052"
        )
    },
    # good consciot regex match, but bad code
    {ATTR_QR_CODE: "000D6FFFFED4163B|52797BF4A5084DAA8E1712B61741CA024052"},
)


@pytest.mark.parametrize("params", IC_FAIL_PARAMS)
async def test_permit_with_install_code_fail(
    hass: HomeAssistant,
    app_controller: ControllerApplication,
    hass_admin_user: MockUser,
    params,
) -> None:
    """Test permit service with install code."""

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN, ZHAService.PERMIT, params, True, Context(user_id=hass_admin_user.id)
        )
    assert app_controller.permit.await_count == 0
    assert app_controller.permit_with_link_key.call_count == 0


IC_QR_CODE_TEST_PARAMS = (
    (
        {ATTR_QR_CODE: "000D6FFFFED4163B|52797BF4A5084DAA8E1712B61741CA024051"},
        zigpy.types.EUI64.convert("00:0D:6F:FF:FE:D4:16:3B"),
        zigpy.util.convert_install_code(
            unhexlify("52797BF4A5084DAA8E1712B61741CA024051")
        ),
    ),
    (
        {ATTR_QR_CODE: "Z:000D6FFFFED4163B$I:52797BF4A5084DAA8E1712B61741CA024051"},
        zigpy.types.EUI64.convert("00:0D:6F:FF:FE:D4:16:3B"),
        zigpy.util.convert_install_code(
            unhexlify("52797BF4A5084DAA8E1712B61741CA024051")
        ),
    ),
    (
        {
            ATTR_QR_CODE: (
                "G$M:751$S:357S00001579$D:000000000F350FFD%Z$A:04CF8CDF"
                "3C3C3C3C$I:52797BF4A5084DAA8E1712B61741CA024051"
            )
        },
        zigpy.types.EUI64.convert("04:CF:8C:DF:3C:3C:3C:3C"),
        zigpy.util.convert_install_code(
            unhexlify("52797BF4A5084DAA8E1712B61741CA024051")
        ),
    ),
    (
        {
            ATTR_QR_CODE: (
                "RB01SG"
                "0D836591B3CC0010000000000000000000"
                "000D6F0019107BB1"
                "DLK"
                "E4636CB6C41617C3E08F7325FFBFE1F9"
            )
        },
        zigpy.types.EUI64.convert("00:0D:6F:00:19:10:7B:B1"),
        zigpy.types.KeyData.convert("E4:63:6C:B6:C4:16:17:C3:E0:8F:73:25:FF:BF:E1:F9"),
    ),
)


@pytest.mark.parametrize(("params", "src_ieee", "code"), IC_QR_CODE_TEST_PARAMS)
async def test_permit_with_qr_code(
    hass: HomeAssistant,
    app_controller: ControllerApplication,
    hass_admin_user: MockUser,
    params,
    src_ieee,
    code,
) -> None:
    """Test permit service with install code from qr code."""

    await hass.services.async_call(
        DOMAIN, ZHAService.PERMIT, params, True, Context(user_id=hass_admin_user.id)
    )
    assert app_controller.permit.await_count == 0
    assert app_controller.permit_with_link_key.call_count == 1
    assert app_controller.permit_with_link_key.await_args[1]["time_s"] == 60
    assert app_controller.permit_with_link_key.await_args[1]["node"] == src_ieee
    assert app_controller.permit_with_link_key.await_args[1]["link_key"] == code


@pytest.mark.parametrize(("params", "src_ieee", "code"), IC_QR_CODE_TEST_PARAMS)
async def test_ws_permit_with_qr_code(
    app_controller: ControllerApplication, zha_client, params, src_ieee, code
) -> None:
    """Test permit service with install code from qr code."""

    await zha_client.send_json(
        {ID: 14, TYPE: f"{DOMAIN}/devices/{ZHAService.PERMIT}", **params}
    )

    msg_type = None
    while msg_type != TYPE_RESULT:
        # There will be logging events coming over the websocket
        # as well so we want to ignore those
        msg = await zha_client.receive_json()
        msg_type = msg["type"]

    assert msg["id"] == 14
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    assert app_controller.permit.await_count == 0
    assert app_controller.permit_with_link_key.call_count == 1
    assert app_controller.permit_with_link_key.await_args[1]["time_s"] == 60
    assert app_controller.permit_with_link_key.await_args[1]["node"] == src_ieee
    assert app_controller.permit_with_link_key.await_args[1]["link_key"] == code


@pytest.mark.parametrize("params", IC_FAIL_PARAMS)
async def test_ws_permit_with_install_code_fail(
    app_controller: ControllerApplication, zha_client, params
) -> None:
    """Test permit ws service with install code."""

    await zha_client.send_json(
        {ID: 14, TYPE: f"{DOMAIN}/devices/{ZHAService.PERMIT}", **params}
    )

    msg = await zha_client.receive_json()
    assert msg["id"] == 14
    assert msg["type"] == TYPE_RESULT
    assert msg["success"] is False

    assert app_controller.permit.await_count == 0
    assert app_controller.permit_with_link_key.call_count == 0


@pytest.mark.parametrize(
    ("params", "duration", "node"),
    [
        ({}, 60, None),
        ({ATTR_DURATION: 30}, 30, None),
        (
            {ATTR_DURATION: 33, ATTR_IEEE: "aa:bb:cc:dd:aa:bb:cc:dd"},
            33,
            zigpy.types.EUI64.convert("aa:bb:cc:dd:aa:bb:cc:dd"),
        ),
        (
            {ATTR_IEEE: "aa:bb:cc:dd:aa:bb:cc:d1"},
            60,
            zigpy.types.EUI64.convert("aa:bb:cc:dd:aa:bb:cc:d1"),
        ),
    ],
)
async def test_ws_permit_ha12(
    app_controller: ControllerApplication, zha_client, params, duration, node
) -> None:
    """Test permit ws service."""

    await zha_client.send_json(
        {ID: 14, TYPE: f"{DOMAIN}/devices/{ZHAService.PERMIT}", **params}
    )

    msg_type = None
    while msg_type != TYPE_RESULT:
        # There will be logging events coming over the websocket
        # as well so we want to ignore those
        msg = await zha_client.receive_json()
        msg_type = msg["type"]

    assert msg["id"] == 14
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    assert app_controller.permit.await_count == 1
    assert app_controller.permit.await_args[1]["time_s"] == duration
    assert app_controller.permit.await_args[1]["node"] == node
    assert app_controller.permit_with_link_key.call_count == 0


async def test_ws_permit_radio_failure(
    app_controller: ControllerApplication, zha_client: MockHAClientWebSocket
) -> None:
    """Test a failed permit is reported as a readable error."""
    app_controller.permit.side_effect = zigpy.exceptions.DeliveryError(
        "Failed to deliver packet", 225
    )

    await zha_client.send_json({ID: 14, TYPE: f"{DOMAIN}/devices/{ZHAService.PERMIT}"})

    msg_type = None
    while msg_type != TYPE_RESULT:
        # There will be logging events coming over the websocket
        # as well so we want to ignore those
        msg = await zha_client.receive_json()
        msg_type = msg["type"]

    assert msg["id"] == 14
    assert not msg["success"]
    assert msg["error"]["code"] == ERR_HOME_ASSISTANT_ERROR
    assert msg["error"]["message"] == "Failed to send request: Failed to deliver packet"


async def test_ws_permit_overlapping_restores_log_levels(
    zha_client: MockHAClientWebSocket, caplog: pytest.LogCaptureFixture
) -> None:
    """Test overlapping permit subscriptions restore the original log levels."""

    async def send_and_wait_result(payload: dict[str, Any]) -> None:
        await zha_client.send_json(payload)
        msg = await zha_client.receive_json()
        # Skip the log events relayed to the open permit subscriptions
        while msg["type"] != TYPE_RESULT:
            msg = await zha_client.receive_json()
        assert msg["id"] == payload[ID]
        assert msg["success"]

    def log_levels() -> dict[str, int]:
        return {name: logging.getLogger(name).level for name in DEBUG_LEVELS}

    for name in DEBUG_LEVELS:
        caplog.set_level(logging.INFO, logger=name)

    await send_and_wait_result({ID: 20, TYPE: f"{DOMAIN}/devices/{ZHAService.PERMIT}"})
    await send_and_wait_result({ID: 21, TYPE: f"{DOMAIN}/devices/{ZHAService.PERMIT}"})
    assert log_levels() == DEBUG_LEVELS

    # Ending the first session must leave the second one in debug mode
    await send_and_wait_result({ID: 22, TYPE: "unsubscribe_events", "subscription": 20})
    assert log_levels() == DEBUG_LEVELS

    # and still relaying logs to it
    logging.getLogger("zha").debug("still relayed")
    async with asyncio.timeout(5):
        while True:
            msg = await zha_client.receive_json()
            log_entry = msg.get("event", {}).get("log_entry", {})
            if msg["id"] == 21 and log_entry.get("message") == ["still relayed"]:
                break

    # Ending the last session restores the levels from before the first one
    await send_and_wait_result({ID: 23, TYPE: "unsubscribe_events", "subscription": 21})
    assert log_levels() == dict.fromkeys(DEBUG_LEVELS, logging.INFO)


async def test_get_network_settings(
    app_controller: ControllerApplication, zha_client
) -> None:
    """Test current network settings are returned."""

    await app_controller.backups.create_backup()

    await zha_client.send_json({ID: 6, TYPE: f"{DOMAIN}/network/settings"})
    msg = await zha_client.receive_json()

    assert msg["id"] == 6
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert "radio_type" in msg["result"]
    assert "network_info" in msg["result"]["settings"]
    assert "path" in msg["result"]["device"]


async def test_list_network_backups(
    app_controller: ControllerApplication, zha_client
) -> None:
    """Test backups are serialized."""

    await app_controller.backups.create_backup()

    await zha_client.send_json({ID: 6, TYPE: f"{DOMAIN}/network/backups/list"})
    msg = await zha_client.receive_json()

    assert msg["id"] == 6
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert "network_info" in msg["result"][0]


async def test_create_network_backup(
    app_controller: ControllerApplication, zha_client
) -> None:
    """Test creating backup."""

    assert not app_controller.backups.backups
    await zha_client.send_json({ID: 6, TYPE: f"{DOMAIN}/network/backups/create"})
    msg = await zha_client.receive_json()
    assert len(app_controller.backups.backups) == 1

    assert msg["id"] == 6
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert "backup" in msg["result"] and "is_complete" in msg["result"]


async def test_restore_network_backup_success(
    app_controller: ControllerApplication, zha_client
) -> None:
    """Test successfully restoring a backup."""

    backup = zigpy.backups.NetworkBackup()

    with patch.object(app_controller.backups, "restore_backup", new=AsyncMock()) as p:
        await zha_client.send_json(
            {
                ID: 6,
                TYPE: f"{DOMAIN}/network/backups/restore",
                "backup": backup.as_dict(),
            }
        )
        msg = await zha_client.receive_json()

    p.assert_called_once_with(backup)
    assert "ezsp" not in backup.network_info.stack_specific

    assert msg["id"] == 6
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]


async def test_restore_network_backup_force_write_eui64(
    app_controller: ControllerApplication, zha_client
) -> None:
    """Test successfully restoring a backup."""

    backup = zigpy.backups.NetworkBackup()

    with patch.object(app_controller.backups, "restore_backup", new=AsyncMock()) as p:
        await zha_client.send_json(
            {
                ID: 6,
                TYPE: f"{DOMAIN}/network/backups/restore",
                "backup": backup.as_dict(),
                "ezsp_force_write_eui64": True,
            }
        )
        msg = await zha_client.receive_json()

    # EUI64 will be overwritten
    p.assert_called_once_with(
        backup.replace(
            network_info=backup.network_info.replace(
                stack_specific={"ezsp": {EZSP_OVERWRITE_EUI64: True}}
            )
        )
    )

    assert msg["id"] == 6
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]


@patch("zigpy.backups.NetworkBackup.from_dict", new=lambda v: v)
async def test_restore_network_backup_failure(
    app_controller: ControllerApplication, zha_client
) -> None:
    """Test successfully restoring a backup."""

    with patch.object(
        app_controller.backups,
        "restore_backup",
        new=AsyncMock(side_effect=ValueError("Restore failed")),
    ) as p:
        await zha_client.send_json(
            {ID: 6, TYPE: f"{DOMAIN}/network/backups/restore", "backup": "a backup"}
        )
        msg = await zha_client.receive_json()

    p.assert_called_once_with("a backup")

    assert msg["id"] == 6
    assert msg["type"] == TYPE_RESULT
    assert not msg["success"]
    assert msg["error"]["code"] == ERR_INVALID_FORMAT


@pytest.mark.parametrize("new_channel", ["auto", 15])
@pytest.mark.usefixtures("app_controller")
async def test_websocket_change_channel(new_channel: int | str, zha_client) -> None:
    """Test websocket API to migrate the network to a new channel."""

    with patch(
        "homeassistant.components.zha.websocket_api.async_change_channel",
        autospec=True,
    ) as change_channel_mock:
        await zha_client.send_json(
            {
                ID: 6,
                TYPE: f"{DOMAIN}/network/change_channel",
                "new_channel": new_channel,
            }
        )
        msg = await zha_client.receive_json()

    assert msg["id"] == 6
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    change_channel_mock.assert_has_calls([call(ANY, new_channel)])


class HeldScan:
    """Topology scan that runs until it is released."""

    def __init__(self) -> None:
        """Initialize the scan."""
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.finished = asyncio.Event()

    async def scan(self, devices: None) -> None:
        """Run the scan until it is released."""
        self.started.set()
        await self.release.wait()
        self.finished.set()


@pytest.fixture
def held_scan(
    hass: HomeAssistant, zha_client: MockHAClientWebSocket
) -> Generator[HeldScan]:
    """Hold topology scans open until they are released."""
    held_scan = HeldScan()
    topology = get_zha_gateway(hass).application_controller.topology
    with patch.object(topology, "_scan", side_effect=held_scan.scan):
        yield held_scan


async def test_websocket_update_topology(
    zha_client: MockHAClientWebSocket, held_scan: HeldScan
) -> None:
    """Test the topology update returns a result once the scan is done."""
    await zha_client.send_json({ID: 6, TYPE: f"{DOMAIN}/topology/update"})
    await held_scan.started.wait()

    # Other commands are answered while the scan runs
    await zha_client.send_json({ID: 7, TYPE: "ping"})
    msg = await zha_client.receive_json()
    assert msg["id"] == 7
    assert msg["type"] == "pong"

    held_scan.release.set()
    msg = await zha_client.receive_json()
    assert msg["id"] == 6
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]


async def test_websocket_update_topology_overlapping(
    zha_client: MockHAClientWebSocket, held_scan: HeldScan
) -> None:
    """Test a refresh whose scan a newer refresh cancels still gets a result."""
    await zha_client.send_json({ID: 6, TYPE: f"{DOMAIN}/topology/update"})
    await held_scan.started.wait()

    await zha_client.send_json({ID: 7, TYPE: f"{DOMAIN}/topology/update"})
    msg = await zha_client.receive_json()
    assert msg["id"] == 6
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert not held_scan.finished.is_set()

    held_scan.release.set()
    msg = await zha_client.receive_json()
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]


async def test_websocket_update_topology_disconnect(
    hass: HomeAssistant, zha_client: MockHAClientWebSocket, held_scan: HeldScan
) -> None:
    """Test the scan continues after the client disconnects."""
    disconnected = asyncio.Event()

    @callback
    def set_disconnected() -> None:
        disconnected.set()

    async_dispatcher_connect(hass, SIGNAL_WEBSOCKET_DISCONNECTED, set_disconnected)

    await zha_client.send_json({ID: 6, TYPE: f"{DOMAIN}/topology/update"})
    await held_scan.started.wait()

    await zha_client.close()
    await disconnected.wait()

    held_scan.release.set()
    await held_scan.finished.wait()


async def test_websocket_update_topology_request_cancelled(
    zha_client: MockHAClientWebSocket, held_scan: HeldScan
) -> None:
    """Test cancelling the request itself is not mistaken for a newer refresh."""
    await zha_client.send_json({ID: 6, TYPE: f"{DOMAIN}/topology/update"})
    await held_scan.started.wait()

    request_task = next(
        task
        for task in asyncio.all_tasks()
        if task.get_name() == "websocket_api.async:websocket_update_topology"
    )
    request_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request_task


@pytest.mark.parametrize(
    "operation",
    [("bind", zdo_types.ZDOCmd.Bind_req), ("unbind", zdo_types.ZDOCmd.Unbind_req)],
)
@pytest.mark.usefixtures("app_controller")
async def test_websocket_bind_unbind_devices(
    operation: tuple[str, zdo_types.ZDOCmd],
    hass: HomeAssistant,
    zha_client,
) -> None:
    """Test websocket API for binding and unbinding devices to devices."""

    command_type, req = operation
    with patch(
        "homeassistant.components.zha.websocket_api.async_binding_operation",
        autospec=True,
    ) as binding_operation_mock:
        await zha_client.send_json(
            {
                ID: 27,
                TYPE: f"zha/devices/{command_type}",
                ATTR_SOURCE_IEEE: IEEE_SWITCH_DEVICE,
                ATTR_TARGET_IEEE: IEEE_GROUPABLE_DEVICE,
            }
        )
        msg = await zha_client.receive_json()

    assert msg["id"] == 27
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    gateway = get_zha_gateway(hass)
    assert binding_operation_mock.mock_calls == [
        call(
            gateway.get_device(EUI64.convert(IEEE_SWITCH_DEVICE)),
            gateway.get_device(EUI64.convert(IEEE_GROUPABLE_DEVICE)),
            req,
        )
    ]


@pytest.mark.parametrize("command_type", ["bind", "unbind"])
@pytest.mark.parametrize(
    ("source_ieee", "target_ieee", "error_code"),
    [
        pytest.param(
            IEEE_UNKNOWN_DEVICE,
            IEEE_GROUPABLE_DEVICE,
            ERR_NOT_FOUND,
            id="missing_source",
        ),
        pytest.param(
            IEEE_SWITCH_DEVICE, IEEE_UNKNOWN_DEVICE, ERR_NOT_FOUND, id="missing_target"
        ),
        pytest.param(
            IEEE_GREEN_POWER_DEVICE,
            IEEE_GROUPABLE_DEVICE,
            ERR_NOT_SUPPORTED,
            id="green_power_source",
        ),
    ],
)
async def test_websocket_bind_unbind_devices_invalid_device(
    command_type: str,
    source_ieee: str,
    target_ieee: str,
    error_code: str,
    hass: HomeAssistant,
    zha_client: MockHAClientWebSocket,
) -> None:
    """Test binding devices fails for a missing device or a Green Power source."""
    await _async_add_green_power_device(hass)

    with patch(
        "homeassistant.components.zha.websocket_api.async_binding_operation",
        autospec=True,
    ) as binding_operation_mock:
        await zha_client.send_json(
            {
                ID: 27,
                TYPE: f"zha/devices/{command_type}",
                ATTR_SOURCE_IEEE: source_ieee,
                ATTR_TARGET_IEEE: target_ieee,
            }
        )
        msg = await zha_client.receive_json()

    assert msg["id"] == 27
    assert msg["type"] == TYPE_RESULT
    assert not msg["success"]
    assert msg["error"]["code"] == error_code
    assert binding_operation_mock.call_count == 0


@pytest.mark.parametrize(
    ("command_type", "method"),
    [
        ("bind", "async_bind_to_group"),
        ("unbind", "async_unbind_from_group"),
    ],
)
@pytest.mark.usefixtures("app_controller")
async def test_websocket_bind_unbind_group(
    command_type: str,
    method: str,
    hass: HomeAssistant,
    zha_client,
) -> None:
    """Test websocket API for binding and unbinding devices to groups."""

    test_group_id = 0x0001
    device = get_zha_gateway(hass).get_device(EUI64.convert(IEEE_SWITCH_DEVICE))

    with patch.object(device, method, AsyncMock()) as method_mock:
        await zha_client.send_json(
            {
                ID: 27,
                TYPE: f"zha/groups/{command_type}",
                ATTR_SOURCE_IEEE: IEEE_SWITCH_DEVICE,
                GROUP_ID: test_group_id,
                BINDINGS: [
                    {
                        ATTR_ENDPOINT_ID: 1,
                        ID: 6,
                        ATTR_NAME: "OnOff",
                        ATTR_TYPE: "out",
                    },
                ],
            }
        )
        msg = await zha_client.receive_json()

    assert msg["id"] == 27
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert method_mock.mock_calls == [call(test_group_id, ANY)]


@pytest.mark.parametrize("command_type", ["bind", "unbind"])
@pytest.mark.parametrize(
    ("source_ieee", "error_code"),
    [
        pytest.param(IEEE_UNKNOWN_DEVICE, ERR_NOT_FOUND, id="missing"),
        pytest.param(IEEE_GREEN_POWER_DEVICE, ERR_NOT_SUPPORTED, id="green_power"),
    ],
)
async def test_websocket_bind_unbind_group_invalid_source(
    command_type: str,
    source_ieee: str,
    error_code: str,
    hass: HomeAssistant,
    zha_client,
) -> None:
    """Test binding a group fails for a missing or Green Power source device."""
    await _async_add_green_power_device(hass)

    await zha_client.send_json(
        {
            ID: 27,
            TYPE: f"zha/groups/{command_type}",
            ATTR_SOURCE_IEEE: source_ieee,
            GROUP_ID: 0x0001,
            BINDINGS: [
                {
                    ATTR_ENDPOINT_ID: 1,
                    ID: 6,
                    ATTR_NAME: "OnOff",
                    ATTR_TYPE: "out",
                },
            ],
        }
    )
    msg = await zha_client.receive_json()

    assert msg["id"] == 27
    assert msg["type"] == TYPE_RESULT
    assert not msg["success"]
    assert msg["error"]["code"] == error_code


async def test_websocket_reconfigure(
    hass: HomeAssistant,
    zha_client: MockHAClientWebSocket,
    zigpy_device_mock: Callable[..., ZigbeeDevice],
) -> None:
    """Test websocket API to re-interview a device."""
    gateway = get_zha_gateway(hass)
    zigpy_device = zigpy_device_mock(
        {
            1: {
                SIG_EP_INPUT: [closures.WindowCovering.cluster_id],
                SIG_EP_OUTPUT: [],
                SIG_EP_TYPE: zigpy.profiles.zha.DeviceType.SHADE,
                SIG_EP_PROFILE: zigpy.profiles.zha.PROFILE_ID,
            }
        },
    )

    zha_device = gateway.get_or_create_device(zigpy_device)
    await gateway.async_device_initialized(zigpy_device)
    await hass.async_block_till_done(wait_background_tasks=True)

    zha_device_proxy = get_zha_gateway_proxy(hass).get_device_proxy(zha_device.ieee)
    other_ieee = EUI64.convert(IEEE_SWITCH_DEVICE)
    other_device_proxy = get_zha_gateway_proxy(hass).get_device_proxy(other_ieee)

    async def mock_reinterview(ieee: EUI64) -> None:
        # The frontend must not receive the progress of another device
        other_device_proxy.handle_zha_cluster_bind(
            ClusterBindEvent(
                device_ieee=other_ieee,
                endpoint_id=1,
                cluster_id=6,
                cluster_name="On/Off",
                success=True,
            )
        )
        other_device_proxy.handle_zha_device_configured(
            DeviceConfiguredEvent(device_ieee=other_ieee)
        )

        zha_device_proxy.handle_zha_cluster_configure_reporting(
            ClusterConfigureReportingEvent(
                device_ieee=zha_device_proxy.device.ieee,
                endpoint_id=1,
                cluster_id=258,
                cluster_name="Window Covering",
                attributes={
                    "current_position_lift_percentage": {
                        "min": 0,
                        "max": 900,
                        "id": "current_position_lift_percentage",
                        "name": "current_position_lift_percentage",
                        "change": 1,
                        "status": "SUCCESS",
                    },
                    "current_position_tilt_percentage": {
                        "min": 0,
                        "max": 900,
                        "id": "current_position_tilt_percentage",
                        "name": "current_position_tilt_percentage",
                        "change": 1,
                        "status": "SUCCESS",
                    },
                },
            )
        )

        zha_device_proxy.handle_zha_cluster_bind(
            ClusterBindEvent(
                device_ieee=zha_device_proxy.device.ieee,
                endpoint_id=1,
                cluster_id=1,
                cluster_name="Window Covering",
                success=True,
            )
        )

        zha_device_proxy.handle_zha_device_configured(
            DeviceConfiguredEvent(device_ieee=zha_device_proxy.device.ieee)
        )

    with patch.object(
        gateway, "async_reinterview_device", side_effect=mock_reinterview
    ) as reinterview_mock:
        await zha_client.send_json(
            {
                ID: 6,
                TYPE: "zha/devices/reconfigure",
                ATTR_IEEE: str(zha_device_proxy.device.ieee),
            }
        )

        messages = []

        while len(messages) != 4:
            msg = await zha_client.receive_json()

            if msg[ID] == 6:
                messages.append(msg)

    # Ensure the gateway re-interview was triggered with the correct IEEE
    assert reinterview_mock.mock_calls == [call(zha_device_proxy.device.ieee)]

    # Ensure the subscription is confirmed, so the frontend can unsubscribe
    assert messages[0]["type"] == "result"
    assert messages[0]["success"]

    # Ensure the frontend receives progress events
    assert [m["event"]["type"] for m in messages[1:]] == [
        "zha_channel_configure_reporting",
        "zha_channel_bind",
        "zha_channel_cfg_done",
    ]


async def test_websocket_reconfigure_device_not_found(
    zha_client: MockHAClientWebSocket,
) -> None:
    """Test websocket reconfigure returns ERR_NOT_FOUND for an unknown IEEE."""
    await zha_client.send_json(
        {
            ID: 6,
            TYPE: "zha/devices/reconfigure",
            ATTR_IEEE: "28:6d:97:00:01:04:11:8c",
        }
    )

    msg = await zha_client.receive_json()
    assert msg["id"] == 6
    assert msg["type"] == TYPE_RESULT
    assert not msg["success"]
    assert msg["error"]["code"] == ERR_NOT_FOUND
