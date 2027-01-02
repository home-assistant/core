"""Test the firmware version reported by Zigbee2MQTT."""

import asyncio
from collections.abc import Generator
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import async_fire_mqtt_message
from pytest_homeassistant.typing import MqttMockHAClient

from homeassistant.components.hassio import AddonError, HassioNotReadyError
from homeassistant.components.homeassistant_hardware.util import (
    ApplicationType,
    FirmwareInfo,
)
from homeassistant.components.homeassistant_hardware.z2m import (
    _async_z2m_owners,
    async_track_z2m_firmware_info,
    base_topic,
    parse_ember_version,
    serial_port,
)
from homeassistant.core import HomeAssistant

DEVICE = "/dev/serial/by-id/usb-Nabu_Casa_ZBT-2_1234-if00"
MODULE = "homeassistant.components.homeassistant_hardware.z2m"


def bridge_info(
    major: int = 9,
    minor: int = 1,
    patch: int = 1,
    special: int = 2,
    build: int = 0,
    port: str | None = DEVICE,
    coordinator_type: str = "EmberZNet",
) -> str:
    """Return a Zigbee2MQTT bridge/info payload."""
    payload: dict[str, Any] = {
        "coordinator": {
            "type": coordinator_type,
            "meta": {
                "major": major,
                "minor": minor,
                "patch": patch,
                "special": special,
                "build": build,
                "ezsp": 19,
                "revision": f"{major}.{minor}.{patch} [GA]",
            },
        },
        "config": {"serial": {"port": port}} if port is not None else {},
    }
    return json.dumps(payload)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (json.loads(bridge_info()), "9.1.1.2 build 0"),
        (json.loads(bridge_info(7, 4, 4, 0, 0)), "7.4.4.0 build 0"),
        (json.loads(bridge_info(0, 0, 0, 0, 0)), None),
        (json.loads(bridge_info(coordinator_type="zStack3x0")), None),
        ({"coordinator": {"type": "EmberZNet", "meta": {"major": True}}}, None),
        ({"coordinator": {"type": "EmberZNet"}}, None),
        ({"coordinator": "EmberZNet"}, None),
        ([], None),
        (None, None),
    ],
)
def test_parse_ember_version(payload: Any, expected: str | None) -> None:
    """Test reading the EmberZNet version."""
    assert parse_ember_version(payload) == expected


def test_serial_port_and_base_topic() -> None:
    """Test reading the serial port and the base topic."""
    assert serial_port(json.loads(bridge_info())) == DEVICE
    assert serial_port(json.loads(bridge_info(port=None))) is None
    assert serial_port({"config": {"serial": {"port": 1}}}) is None
    assert serial_port(None) is None

    assert base_topic({"mqtt": {"base_topic": "z2m/house/"}}) == "z2m/house"
    assert base_topic({"mqtt": {"base_topic": "/"}}) == "zigbee2mqtt"
    assert base_topic({"mqtt": {}}) == "zigbee2mqtt"
    assert base_topic(None) == "zigbee2mqtt"


@pytest.fixture
def z2m_owner() -> MagicMock:
    """Return a running Zigbee2MQTT app."""
    owner = MagicMock(slug="45df7312_zigbee2mqtt")
    owner.is_running = AsyncMock(return_value=True)
    return owner


@pytest.fixture
def mock_owners(z2m_owner: MagicMock) -> Generator[AsyncMock]:
    """Make a Zigbee2MQTT app the owner of the device."""
    with patch(
        f"{MODULE}._async_z2m_owners",
        AsyncMock(
            return_value=[
                FirmwareInfo(
                    device=DEVICE,
                    firmware_type=ApplicationType.EZSP,
                    firmware_version=None,
                    source="zigbee2mqtt (45df7312_zigbee2mqtt)",
                    owners=[z2m_owner],
                )
            ]
        ),
    ) as mock:
        yield mock


@pytest.fixture
def mock_addon_manager() -> Generator[MagicMock]:
    """Return the add-on manager of the Zigbee2MQTT app."""
    manager = MagicMock()
    manager.async_get_addon_info = AsyncMock(
        return_value=MagicMock(options={"mqtt": {"base_topic": "zigbee2mqtt"}})
    )
    with patch(f"{MODULE}.get_z2m_addon_manager", return_value=manager):
        yield manager


@pytest.fixture
def mock_notify() -> Generator[AsyncMock]:
    """Capture the firmware info notifications."""
    with (
        patch(f"{MODULE}.async_notify_firmware_info", AsyncMock()) as mock,
        patch(f"{MODULE}.async_is_firmware_update_in_progress", return_value=False),
    ):
        yield mock


@pytest.mark.usefixtures("mock_owners", "mock_addon_manager")
async def test_version_passed_on(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    mock_notify: AsyncMock,
    z2m_owner: MagicMock,
) -> None:
    """Test the reported version is passed on once per change."""
    stop = async_track_z2m_firmware_info(hass, DEVICE)
    await hass.async_block_till_done()

    async_fire_mqtt_message(hass, "zigbee2mqtt/bridge/info", bridge_info())
    await hass.async_block_till_done()

    mock_notify.assert_awaited_once_with(
        hass,
        "zigbee2mqtt",
        FirmwareInfo(
            device=DEVICE,
            firmware_type=ApplicationType.EZSP,
            firmware_version="9.1.1.2 build 0",
            source="zigbee2mqtt (45df7312_zigbee2mqtt)",
            owners=[z2m_owner],
        ),
    )

    # The same version again is not passed on
    async_fire_mqtt_message(hass, "zigbee2mqtt/bridge/info", bridge_info())
    await hass.async_block_till_done()
    assert mock_notify.await_count == 1

    # A new version is
    async_fire_mqtt_message(hass, "zigbee2mqtt/bridge/info", bridge_info(9, 2, 0))
    await hass.async_block_till_done()
    assert mock_notify.await_count == 2
    assert mock_notify.await_args.args[2].firmware_version == "9.2.0.2 build 0"

    stop()
    async_fire_mqtt_message(hass, "zigbee2mqtt/bridge/info", bridge_info(9, 3, 0))
    await hass.async_block_till_done()
    assert mock_notify.await_count == 2


@pytest.mark.usefixtures("mock_owners")
async def test_custom_base_topic(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    mock_addon_manager: MagicMock,
    mock_notify: AsyncMock,
) -> None:
    """Test the base topic of the app is followed."""
    mock_addon_manager.async_get_addon_info.return_value = MagicMock(
        options={"mqtt": {"base_topic": "house/zigbee"}}
    )
    stop = async_track_z2m_firmware_info(hass, DEVICE)
    await hass.async_block_till_done()

    async_fire_mqtt_message(hass, "zigbee2mqtt/bridge/info", bridge_info())
    await hass.async_block_till_done()
    assert mock_notify.await_count == 0

    async_fire_mqtt_message(hass, "house/zigbee/bridge/info", bridge_info())
    await hass.async_block_till_done()
    assert mock_notify.await_count == 1
    stop()


@pytest.mark.usefixtures("mock_owners", "mock_addon_manager")
@pytest.mark.parametrize(
    "payload",
    [
        bridge_info(port="/dev/serial/by-id/another-adapter"),
        bridge_info(0, 0, 0),
        bridge_info(coordinator_type="zStack3x0"),
        "not json",
        "",
    ],
)
async def test_message_ignored(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    mock_notify: AsyncMock,
    payload: str,
) -> None:
    """Test messages that say nothing about the device's version."""
    stop = async_track_z2m_firmware_info(hass, DEVICE)
    await hass.async_block_till_done()

    async_fire_mqtt_message(hass, "zigbee2mqtt/bridge/info", payload)
    await hass.async_block_till_done()
    assert mock_notify.await_count == 0
    stop()


@pytest.mark.usefixtures("mock_owners", "mock_addon_manager")
async def test_app_not_running(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    mock_notify: AsyncMock,
    z2m_owner: MagicMock,
) -> None:
    """Test a stale message of a stopped app is not passed on."""
    z2m_owner.is_running.return_value = False
    stop = async_track_z2m_firmware_info(hass, DEVICE)
    await hass.async_block_till_done()

    async_fire_mqtt_message(hass, "zigbee2mqtt/bridge/info", bridge_info())
    await hass.async_block_till_done()
    assert mock_notify.await_count == 0
    stop()


@pytest.mark.usefixtures("mock_owners", "mock_addon_manager")
async def test_flash_in_progress(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    mock_notify: AsyncMock,
) -> None:
    """Test nothing is passed on while the adapter is flashed."""
    stop = async_track_z2m_firmware_info(hass, DEVICE)
    await hass.async_block_till_done()

    with patch(f"{MODULE}.async_is_firmware_update_in_progress", return_value=True):
        async_fire_mqtt_message(hass, "zigbee2mqtt/bridge/info", bridge_info())
        await hass.async_block_till_done()
    assert mock_notify.await_count == 0
    stop()


@pytest.mark.usefixtures("mock_notify")
async def test_no_zigbee2mqtt(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    mock_addon_manager: MagicMock,
) -> None:
    """Test nothing is subscribed when no Zigbee2MQTT app uses the device."""
    with patch(f"{MODULE}._async_z2m_owners", AsyncMock(return_value=[])):
        stop = async_track_z2m_firmware_info(hass, DEVICE)
        await hass.async_block_till_done()

    assert not [
        call
        for call in mqtt_mock.async_subscribe.call_args_list
        if call.args[0].endswith("/bridge/info")
    ]
    mock_addon_manager.async_get_addon_info.assert_not_called()
    stop()


@pytest.mark.usefixtures("mock_owners", "mock_notify")
async def test_addon_info_failure(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    mock_addon_manager: MagicMock,
) -> None:
    """Test nothing is subscribed when the app cannot be read."""
    mock_addon_manager.async_get_addon_info.side_effect = AddonError("boom")
    stop = async_track_z2m_firmware_info(hass, DEVICE)
    await hass.async_block_till_done()

    assert not [
        call
        for call in mqtt_mock.async_subscribe.call_args_list
        if call.args[0].endswith("/bridge/info")
    ]
    stop()


@pytest.mark.usefixtures("mock_owners", "mock_addon_manager", "mock_notify")
async def test_no_mqtt(hass: HomeAssistant) -> None:
    """Test nothing happens without MQTT."""
    with patch(f"{MODULE}.mqtt.async_subscribe") as mock_subscribe:
        stop = async_track_z2m_firmware_info(hass, DEVICE)
        await hass.async_block_till_done()
    mock_subscribe.assert_not_called()
    stop()


@pytest.mark.usefixtures("mock_addon_manager")
async def test_messages_handled_one_at_a_time(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    mock_owners: AsyncMock,
    mock_notify: AsyncMock,
    z2m_owner: MagicMock,
) -> None:
    """Test overlapping messages pass a version on once and in order."""

    async def _slow_is_running(hass: HomeAssistant) -> bool:
        for _ in range(3):
            await asyncio.sleep(0)
        return True

    z2m_owner.is_running = AsyncMock(side_effect=_slow_is_running)
    stop = async_track_z2m_firmware_info(hass, DEVICE)
    await hass.async_block_till_done()

    # Two copies of the same message arrive before the first is handled
    async_fire_mqtt_message(hass, "zigbee2mqtt/bridge/info", bridge_info())
    async_fire_mqtt_message(hass, "zigbee2mqtt/bridge/info", bridge_info())
    await hass.async_block_till_done()
    assert mock_notify.await_count == 1

    # A newer and then an older version: the last one to arrive wins
    async_fire_mqtt_message(hass, "zigbee2mqtt/bridge/info", bridge_info(9, 3, 0))
    async_fire_mqtt_message(hass, "zigbee2mqtt/bridge/info", bridge_info(9, 2, 0))
    await hass.async_block_till_done()
    assert [call.args[2].firmware_version for call in mock_notify.await_args_list] == [
        "9.1.1.2 build 0",
        "9.3.0.2 build 0",
        "9.2.0.2 build 0",
    ]
    stop()


async def test_message_of_stopped_app_on_its_own_topic(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    mock_notify: AsyncMock,
) -> None:
    """Test a stopped app's message is ignored while another app uses the device."""
    stable = MagicMock(slug="45df7312_zigbee2mqtt")
    stable.is_running = AsyncMock(return_value=False)
    edge = MagicMock(slug="45df7312_zigbee2mqtt_edge")
    edge.is_running = AsyncMock(return_value=True)
    owners = [
        FirmwareInfo(
            device=DEVICE,
            firmware_type=ApplicationType.EZSP,
            firmware_version=None,
            source=f"zigbee2mqtt ({app.slug})",
            owners=[app],
        )
        for app in (stable, edge)
    ]
    topics = {
        "45df7312_zigbee2mqtt": "zigbee2mqtt",
        "45df7312_zigbee2mqtt_edge": "zigbee2mqtt_edge",
    }

    def _manager(hass: HomeAssistant, slug: str) -> MagicMock:
        manager = MagicMock()
        manager.async_get_addon_info = AsyncMock(
            return_value=MagicMock(options={"mqtt": {"base_topic": topics[slug]}})
        )
        return manager

    with (
        patch(f"{MODULE}._async_z2m_owners", AsyncMock(return_value=owners)),
        patch(f"{MODULE}.get_z2m_addon_manager", side_effect=_manager),
    ):
        stop = async_track_z2m_firmware_info(hass, DEVICE)
        await hass.async_block_till_done()

        # The retained message of the stopped stable app is stale
        async_fire_mqtt_message(
            hass, "zigbee2mqtt/bridge/info", bridge_info(9, 0, 1, 0)
        )
        await hass.async_block_till_done()
        assert mock_notify.await_count == 0

        async_fire_mqtt_message(hass, "zigbee2mqtt_edge/bridge/info", bridge_info())
        await hass.async_block_till_done()
        mock_notify.assert_awaited_once()
        info = mock_notify.await_args.args[2]
        assert info.firmware_version == "9.1.1.2 build 0"
        assert info.source == "zigbee2mqtt (45df7312_zigbee2mqtt_edge)"
        stop()


@pytest.mark.usefixtures("mock_owners", "mock_addon_manager")
async def test_flash_started_while_message_handled(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    mock_notify: AsyncMock,
    z2m_owner: MagicMock,
) -> None:
    """Test a flash that starts while a message is handled is respected."""
    flashing = False

    async def _is_running(hass: HomeAssistant) -> bool:
        nonlocal flashing
        flashing = True
        return True

    z2m_owner.is_running = AsyncMock(side_effect=_is_running)
    stop = async_track_z2m_firmware_info(hass, DEVICE)
    await hass.async_block_till_done()

    with patch(
        f"{MODULE}.async_is_firmware_update_in_progress",
        side_effect=lambda hass, device: flashing,
    ):
        async_fire_mqtt_message(hass, "zigbee2mqtt/bridge/info", bridge_info())
        await hass.async_block_till_done()
    assert mock_notify.await_count == 0
    stop()


@pytest.mark.usefixtures("mock_owners", "mock_addon_manager")
async def test_stop_cancels_message_being_handled(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    mock_notify: AsyncMock,
    z2m_owner: MagicMock,
) -> None:
    """Test nothing is passed on after the tracker stops."""
    checking = asyncio.Event()
    release = asyncio.Event()

    async def _is_running(hass: HomeAssistant) -> bool:
        checking.set()
        await release.wait()
        return True

    z2m_owner.is_running = AsyncMock(side_effect=_is_running)
    stop = async_track_z2m_firmware_info(hass, DEVICE)
    await hass.async_block_till_done()

    async_fire_mqtt_message(hass, "zigbee2mqtt/bridge/info", bridge_info())
    await checking.wait()
    stop()
    release.set()
    await hass.async_block_till_done()
    assert mock_notify.await_count == 0


async def test_z2m_owners_asks_only_zigbee2mqtt_apps(hass: HomeAssistant) -> None:
    """Test only the Zigbee2MQTT apps are asked which adapter they use."""
    apps = [
        {"slug": "45df7312_zigbee2mqtt"},
        {"slug": "45df7312_zigbee2mqtt_edge"},
        {"slug": "core_openthread_border_router"},
        {"slug": None},
    ]
    infos = {
        "45df7312_zigbee2mqtt": FirmwareInfo(
            device=DEVICE,
            firmware_type=ApplicationType.EZSP,
            firmware_version=None,
            source="zigbee2mqtt (45df7312_zigbee2mqtt)",
            owners=[MagicMock(slug="45df7312_zigbee2mqtt")],
        ),
        "45df7312_zigbee2mqtt_edge": FirmwareInfo(
            device="/dev/ttyUSB1",
            firmware_type=ApplicationType.EZSP,
            firmware_version=None,
            source="zigbee2mqtt (45df7312_zigbee2mqtt_edge)",
            owners=[MagicMock(slug="45df7312_zigbee2mqtt_edge")],
        ),
    }

    async def _firmware_info(hass: HomeAssistant, manager: MagicMock) -> FirmwareInfo:
        return infos[manager.slug]

    with (
        patch(f"{MODULE}.is_hassio", return_value=True),
        patch(f"{MODULE}.get_apps_list", return_value=apps),
        patch(
            f"{MODULE}.get_z2m_addon_manager",
            side_effect=lambda hass, slug: MagicMock(slug=slug),
        ) as mock_manager,
        patch(f"{MODULE}.get_z2m_addon_firmware_info", side_effect=_firmware_info),
    ):
        assert await _async_z2m_owners(hass, DEVICE) == [infos["45df7312_zigbee2mqtt"]]

    assert [call.args[1] for call in mock_manager.call_args_list] == [
        "45df7312_zigbee2mqtt",
        "45df7312_zigbee2mqtt_edge",
    ]

    with (
        patch(f"{MODULE}.is_hassio", return_value=True),
        patch(f"{MODULE}.get_apps_list", side_effect=HassioNotReadyError),
    ):
        assert await _async_z2m_owners(hass, DEVICE) == []

    with patch(f"{MODULE}.is_hassio", return_value=False):
        assert await _async_z2m_owners(hass, DEVICE) == []
