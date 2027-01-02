"""Test for the switchbot_cloud vacuum."""

import asyncio
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.typing import ClientSessionGenerator
from switchbot_api import (
    Device,
    VacuumCleanerV2Commands,
    VacuumCleanerV3Commands,
    VacuumCleanMode,
    VacuumCommands,
)

from homeassistant.components.switchbot_cloud import SwitchBotAPI
from homeassistant.components.switchbot_cloud.const import (
    DEFAULT_SCAN_INTERVAL,
    VACUUM_FAN_SPEED_QUIET,
    VACUUM_FAN_SPEED_STRONG,
)
from homeassistant.components.vacuum import (
    DOMAIN as VACUUM_DOMAIN,
    VacuumActivity,
    VacuumService,
    VacuumServiceArgument,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_WEBHOOK_ID,
    EVENT_HOMEASSISTANT_START,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.exceptions import ServiceValidationError

from . import configure_integration

K11_PLUS_PRO_DEVICE_TYPE = "Robot Vacuum Cleaner K11 Plus Pro"
K11_PLUS_PRO_DEVICE_ID = "AABBCCDDEEFF"
K11_PLUS_PRO_VACUUM = "vacuum.k11_plus_pro"
K11_PLUS_PRO_BATTERY = "sensor.k11_plus_pro_battery"


@pytest.fixture
def mock_k11_plus_pro(mock_list_devices: AsyncMock, mock_get_status: AsyncMock) -> None:
    """Mock a docked K11+ Pro in the SwitchBot Cloud API."""
    mock_list_devices.return_value = [
        Device(
            deviceId=K11_PLUS_PRO_DEVICE_ID,
            deviceName="K11 Plus Pro",
            deviceType=K11_PLUS_PRO_DEVICE_TYPE,
            hubDeviceId=None,
        )
    ]
    mock_get_status.return_value = {
        "deviceId": K11_PLUS_PRO_DEVICE_ID,
        "deviceType": K11_PLUS_PRO_DEVICE_TYPE,
        "battery": 88,
        "workingStatus": "ChargeDone",
        "onlineStatus": "online",
    }


@pytest.mark.usefixtures("mock_k11_plus_pro", "mock_setup_webhook")
@pytest.mark.parametrize(
    ("update", "activity", "battery"),
    [
        pytest.param({"battery": 87}, VacuumActivity.DOCKED, "87", id="battery-only"),
        pytest.param(
            {"workingStatus": "Clearing"},
            VacuumActivity.CLEANING,
            "88",
            id="working-status-only",
        ),
    ],
)
async def test_k11_plus_pro_partial_webhook(
    hass: HomeAssistant,
    mock_get_webook_configuration: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    update: dict[str, int | str],
    activity: VacuumActivity,
    battery: str,
) -> None:
    """Update K11+ Pro telemetry and retain fields omitted by the webhook."""
    await async_process_ha_core_config(hass, {"external_url": "https://example.com"})
    mock_get_webook_configuration.return_value = {"urls": []}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(K11_PLUS_PRO_VACUUM).state == VacuumActivity.DOCKED
    assert hass.states.get(K11_PLUS_PRO_BATTERY).state == "88"

    client = await hass_client_no_auth()
    response = await client.post(
        f"/api/webhook/{entry.data[CONF_WEBHOOK_ID]}",
        json={
            "eventType": "changeReport",
            "eventVersion": "1",
            "context": {
                "deviceMac": K11_PLUS_PRO_DEVICE_ID,
                "deviceType": K11_PLUS_PRO_DEVICE_TYPE,
                **update,
            },
        },
    )
    assert response.status == 200
    await hass.async_block_till_done()

    assert hass.states.get(K11_PLUS_PRO_VACUUM).state == activity
    assert hass.states.get(K11_PLUS_PRO_BATTERY).state == battery


@pytest.mark.usefixtures("mock_k11_plus_pro", "mock_setup_webhook")
async def test_k11_plus_pro_poll_does_not_discard_webhook_update(
    hass: HomeAssistant,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a poll result is applied after a partial webhook update."""
    await async_process_ha_core_config(hass, {"external_url": "https://example.com"})
    mock_get_webook_configuration.return_value = {"urls": []}

    poll_started = asyncio.Event()
    release_poll = asyncio.Event()
    calls = 0

    async def _get_status(device_id: str) -> dict[str, str | int]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {
                "deviceId": K11_PLUS_PRO_DEVICE_ID,
                "deviceType": K11_PLUS_PRO_DEVICE_TYPE,
                "battery": 88,
                "workingStatus": "ChargeDone",
                "onlineStatus": "online",
            }
        poll_started.set()
        await release_poll.wait()
        return {
            "deviceId": K11_PLUS_PRO_DEVICE_ID,
            "deviceType": K11_PLUS_PRO_DEVICE_TYPE,
            "battery": 87,
            "workingStatus": "Clearing",
            "onlineStatus": "online",
        }

    mock_get_status.side_effect = _get_status

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(K11_PLUS_PRO_VACUUM).state == VacuumActivity.DOCKED
    assert hass.states.get(K11_PLUS_PRO_BATTERY).state == "88"

    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await asyncio.wait_for(poll_started.wait(), timeout=2)

    client = await hass_client_no_auth()
    response = await client.post(
        f"/api/webhook/{entry.data[CONF_WEBHOOK_ID]}",
        json={
            "eventType": "changeReport",
            "eventVersion": "1",
            "context": {
                "deviceMac": K11_PLUS_PRO_DEVICE_ID,
                "deviceType": K11_PLUS_PRO_DEVICE_TYPE,
                "battery": 87,
            },
        },
    )
    assert response.status == 200
    await asyncio.sleep(0)

    assert hass.states.get(K11_PLUS_PRO_VACUUM).state == VacuumActivity.DOCKED
    assert hass.states.get(K11_PLUS_PRO_BATTERY).state == "87"

    release_poll.set()
    await hass.async_block_till_done()

    assert hass.states.get(K11_PLUS_PRO_VACUUM).state == VacuumActivity.CLEANING
    assert hass.states.get(K11_PLUS_PRO_BATTERY).state == "87"


@pytest.mark.usefixtures("mock_k11_plus_pro")
async def test_k11_plus_pro_offline_poll(
    hass: HomeAssistant,
    mock_get_status: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Mark the vacuum unavailable when a successful poll reports it offline."""
    await configure_integration(hass)
    assert hass.states.get(K11_PLUS_PRO_VACUUM).state == VacuumActivity.DOCKED

    mock_get_status.reset_mock()
    mock_get_status.return_value = {
        **mock_get_status.return_value,
        "onlineStatus": "offline",
    }
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_get_status.assert_awaited_once_with(K11_PLUS_PRO_DEVICE_ID)
    assert hass.states.get(K11_PLUS_PRO_VACUUM).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("mock_k11_plus_pro")
@pytest.mark.parametrize(
    ("service", "service_data", "command", "parameters"),
    [
        pytest.param(
            VacuumService.START,
            {},
            VacuumCleanerV2Commands.START_CLEAN,
            {
                "action": VacuumCleanMode.SWEEP.value,
                "param": {"fanLevel": 1, "times": 1},
            },
            id="start",
        ),
        pytest.param(
            VacuumService.PAUSE,
            {},
            VacuumCleanerV2Commands.PAUSE,
            "default",
            id="pause",
        ),
        pytest.param(
            VacuumService.RETURN_TO_BASE,
            {},
            VacuumCleanerV2Commands.DOCK,
            "default",
            id="dock",
        ),
        pytest.param(
            VacuumService.SET_FAN_SPEED,
            {VacuumServiceArgument.FAN_SPEED: VACUUM_FAN_SPEED_STRONG},
            VacuumCleanerV2Commands.CHANGE_PARAM,
            {"fanLevel": 3, "waterLevel": 1, "times": 1},
            id="fan-speed",
        ),
    ],
)
async def test_k11_plus_pro_commands(
    hass: HomeAssistant,
    service: VacuumService,
    service_data: dict[VacuumServiceArgument, str],
    command: VacuumCleanerV2Commands,
    parameters: dict[str, int | str | dict[str, int]] | str,
) -> None:
    """Send the expected SwitchBot Cloud command for each standard action."""
    await configure_integration(hass)
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            VACUUM_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: K11_PLUS_PRO_VACUUM, **service_data},
            blocking=True,
        )

    mock_send_command.assert_awaited_once_with(
        K11_PLUS_PRO_DEVICE_ID, command, "command", parameters
    )


@pytest.mark.usefixtures("mock_k11_plus_pro")
async def test_k11_plus_pro_invalid_fan_speed(
    hass: HomeAssistant, mock_get_status: AsyncMock
) -> None:
    """Reject an invalid fan preset without contacting SwitchBot Cloud."""
    await configure_integration(hass)
    mock_get_status.reset_mock()
    with (
        patch.object(SwitchBotAPI, "send_command") as mock_send_command,
        pytest.raises(ServiceValidationError) as err,
    ):
        await hass.services.async_call(
            VACUUM_DOMAIN,
            VacuumService.SET_FAN_SPEED,
            {
                TargetKey.ENTITY_ID: K11_PLUS_PRO_VACUUM,
                VacuumServiceArgument.FAN_SPEED: "invalid",
            },
            blocking=True,
        )

    assert err.value.translation_key == "invalid_fan_speed"
    mock_send_command.assert_not_called()
    mock_get_status.assert_not_called()


async def test_coordinator_data_is_none(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test coordinator data is none."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="vacuum-id-1",
            deviceName="vacuum-1",
            deviceType="K10+",
            hubDeviceId="test-hub-id",
        ),
    ]
    mock_get_status.side_effect = [
        None,
    ]
    await configure_integration(hass)
    entity_id = "vacuum.vacuum_1"
    state = hass.states.get(entity_id)

    assert state.state == STATE_UNKNOWN


async def test_k10_plus_set_fan_speed(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test K10 plus set fan speed."""

    mock_list_devices.side_effect = [
        [
            Device(
                version="V1.0",
                deviceId="vacuum-id-1",
                deviceName="vacuum-1",
                deviceType="K10+",
                hubDeviceId="test-hub-id",
            )
        ]
    ]
    mock_get_status.side_effect = [
        {
            "deviceType": "K10+",
            "workingStatus": "Cleaning",
            "battery": 50,
            "onlineStatus": "online",
        },
    ]

    await configure_integration(hass)
    entity_id = "vacuum.vacuum_1"
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            VACUUM_DOMAIN,
            VacuumService.SET_FAN_SPEED,
            {
                TargetKey.ENTITY_ID: entity_id,
                VacuumServiceArgument.FAN_SPEED: VACUUM_FAN_SPEED_QUIET,
            },
            blocking=True,
        )
        mock_send_command.assert_called_once_with(
            "vacuum-id-1", VacuumCommands.POW_LEVEL, "command", "0"
        )


async def test_k10_plus_return_to_base(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test k10 plus return to base."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="vacuum-id-1",
            deviceName="vacuum-1",
            deviceType="K10+",
            hubDeviceId="test-hub-id",
        ),
    ]

    mock_get_status.side_effect = [
        {
            "deviceType": "K10+",
            "workingStatus": "Charging",
            "battery": 50,
            "onlineStatus": "online",
        }
    ]

    await configure_integration(hass)
    entity_id = "vacuum.vacuum_1"
    state = hass.states.get(entity_id)

    assert state.state == VacuumActivity.DOCKED.value

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            VACUUM_DOMAIN,
            VacuumService.RETURN_TO_BASE,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_send_command.assert_called_once_with(
            "vacuum-id-1", VacuumCommands.DOCK, "command", "default"
        )


async def test_k10_plus_pause(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test k10 plus pause."""
    mock_list_devices.return_value = [
        Device(
            version="V1.0",
            deviceId="vacuum-id-1",
            deviceName="vacuum-1",
            deviceType="K10+",
            hubDeviceId="test-hub-id",
        ),
    ]

    mock_get_status.side_effect = [
        {
            "deviceType": "K10+",
            "workingStatus": "Charging",
            "battery": 50,
            "onlineStatus": "online",
        }
    ]

    await configure_integration(hass)
    entity_id = "vacuum.vacuum_1"
    state = hass.states.get(entity_id)

    assert state.state == VacuumActivity.DOCKED.value

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            VACUUM_DOMAIN,
            VacuumService.PAUSE,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_send_command.assert_called_once_with(
            "vacuum-id-1", VacuumCommands.STOP, "command", "default"
        )


async def test_k10_plus_set_start(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test K10 plus start."""

    mock_list_devices.side_effect = [
        [
            Device(
                version="V1.0",
                deviceId="vacuum-id-1",
                deviceName="vacuum-1",
                deviceType="K10+",
                hubDeviceId="test-hub-id",
            )
        ]
    ]
    mock_get_status.side_effect = [
        {
            "deviceType": "K10+",
            "workingStatus": "Cleaning",
            "battery": 50,
            "onlineStatus": "online",
        },
    ]

    await configure_integration(hass)
    entity_id = "vacuum.vacuum_1"
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            VACUUM_DOMAIN,
            VacuumService.START,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_send_command.assert_called_once_with(
            "vacuum-id-1", VacuumCommands.START, "command", "default"
        )


async def test_k10_plus_webhook_updates_state_after_reload(
    hass: HomeAssistant,
    mock_list_devices,
    mock_get_status,
    mock_get_webook_configuration,
    mock_delete_webhook,
    mock_setup_webhook,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test webhook updates a K10+ vacuum after config entry reload."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="360TY420703038421",
            deviceName="Succ K10+",
            deviceType="K10+",
            hubDeviceId=None,
        ),
    ]
    mock_get_status.side_effect = [
        {
            "battery": 71,
            "deviceId": "360TY420703038421",
            "onlineStatus": "online",
            "workingStatus": "Paused",
        },
        {
            "battery": 71,
            "deviceId": "360TY420703038421",
            "onlineStatus": "online",
            "workingStatus": "Paused",
        },
    ]
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    entity_id = "vacuum.succ_k10"
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == VacuumActivity.PAUSED.value

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    client = await hass_client_no_auth()
    await client.post(
        f"/api/webhook/{webhook_id}",
        json={
            "eventType": "changeReport",
            "eventVersion": "1",
            "context": {
                "battery": 74,
                "deviceMac": "360TY420703038421",
                "deviceType": "WoSweeperMini",
                "onlineStatus": "online",
                "timeOfSample": 1776974845413,
                "workingStatus": "Clearing",
            },
        },
    )

    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == VacuumActivity.CLEANING.value


async def test_webhook_partial_payload_keeps_known_state(
    hass: HomeAssistant,
    mock_list_devices: AsyncMock,
    mock_get_status: AsyncMock,
    mock_get_webook_configuration: AsyncMock,
    mock_delete_webhook: AsyncMock,
    mock_setup_webhook: AsyncMock,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """A webhook payload missing keys should not clear known-good state."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    mock_get_webook_configuration.return_value = {"urls": ["https://example.com"]}
    mock_list_devices.return_value = [
        Device(
            deviceId="360TY420703038421",
            deviceName="Succ K11 Plus",
            deviceType="Robot Vacuum Cleaner K11 Plus",
            hubDeviceId=None,
        ),
    ]
    mock_get_status.side_effect = [
        {
            "battery": 88,
            "deviceId": "360TY420703038421",
            "onlineStatus": "online",
            "workingStatus": "Clearing",
        },
    ]
    mock_delete_webhook.return_value = {}
    mock_setup_webhook.return_value = {}

    entry = await configure_integration(hass)
    assert entry.state is ConfigEntryState.LOADED

    entity_id = "vacuum.succ_k11_plus"
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == VacuumActivity.CLEANING.value

    client = await hass_client_no_auth()
    # A subsequent webhook push that omits onlineStatus/workingStatus (as seen
    # from real SwitchBot K11+ traffic) should not clear the known-good state.
    await client.post(
        f"/api/webhook/{webhook_id}",
        json={
            "eventType": "changeReport",
            "eventVersion": "1",
            "context": {
                "battery": 87,
                "deviceMac": "360TY420703038421",
                "deviceType": "Robot Vacuum Cleaner K11 Plus",
                "timeOfSample": 1776974845413,
            },
        },
    )

    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == VacuumActivity.CLEANING.value


async def test_k20_plus_pro_set_fan_speed(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test K10 plus set fan speed."""

    mock_list_devices.side_effect = [
        [
            Device(
                version="V1.0",
                deviceId="vacuum-id-1",
                deviceName="vacuum-1",
                deviceType="K20+ Pro",
                hubDeviceId="test-hub-id",
            )
        ]
    ]
    mock_get_status.side_effect = [
        {
            "deviceType": "K20+ Pro",
            "workingStatus": "Cleaning",
            "battery": 50,
            "onlineStatus": "online",
        },
    ]

    await configure_integration(hass)
    entity_id = "vacuum.vacuum_1"
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            VACUUM_DOMAIN,
            VacuumService.SET_FAN_SPEED,
            {
                TargetKey.ENTITY_ID: entity_id,
                VacuumServiceArgument.FAN_SPEED: VACUUM_FAN_SPEED_QUIET,
            },
            blocking=True,
        )
        mock_send_command.assert_called_once_with(
            "vacuum-id-1",
            VacuumCleanerV2Commands.CHANGE_PARAM,
            "command",
            {
                "fanLevel": 1,
                "waterLevel": 1,
                "times": 1,
            },
        )


async def test_k20_plus_pro_return_to_base(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test K20+ Pro return to base."""
    mock_list_devices.side_effect = [
        [
            Device(
                version="V1.0",
                deviceId="vacuum-id-1",
                deviceName="vacuum-1",
                deviceType="K20+ Pro",
                hubDeviceId="test-hub-id",
            )
        ]
    ]
    mock_get_status.side_effect = [
        {
            "deviceType": "K20+ Pro",
            "workingStatus": "Charging",
            "battery": 50,
            "onlineStatus": "online",
        },
    ]

    await configure_integration(hass)
    entity_id = "vacuum.vacuum_1"
    state = hass.states.get(entity_id)

    assert state.state == VacuumActivity.DOCKED.value

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            VACUUM_DOMAIN,
            VacuumService.RETURN_TO_BASE,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_send_command.assert_called_once_with(
            "vacuum-id-1", VacuumCleanerV2Commands.DOCK, "command", "default"
        )


async def test_k20_plus_pro_pause(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test K20+ Pro pause."""
    mock_list_devices.side_effect = [
        [
            Device(
                version="V1.0",
                deviceId="vacuum-id-1",
                deviceName="vacuum-1",
                deviceType="K20+ Pro",
                hubDeviceId="test-hub-id",
            )
        ]
    ]
    mock_get_status.side_effect = [
        {
            "deviceType": "K20+ Pro",
            "workingStatus": "Charging",
            "battery": 50,
            "onlineStatus": "online",
        },
    ]

    await configure_integration(hass)
    entity_id = "vacuum.vacuum_1"
    state = hass.states.get(entity_id)

    assert state.state == VacuumActivity.DOCKED.value

    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            VACUUM_DOMAIN,
            VacuumService.PAUSE,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_send_command.assert_called_once_with(
            "vacuum-id-1", VacuumCleanerV2Commands.PAUSE, "command", "default"
        )


async def test_k20_plus_pro_start(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test K20+ Pro start."""

    mock_list_devices.side_effect = [
        [
            Device(
                version="V1.0",
                deviceId="vacuum-id-1",
                deviceName="vacuum-1",
                deviceType="K20+ Pro",
                hubDeviceId="test-hub-id",
            )
        ]
    ]
    mock_get_status.side_effect = [
        {
            "deviceType": "K20+ Pro",
            "workingStatus": "Cleaning",
            "battery": 50,
            "onlineStatus": "online",
        },
    ]

    await configure_integration(hass)
    entity_id = "vacuum.vacuum_1"
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            VACUUM_DOMAIN,
            VacuumService.START,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_send_command.assert_called_once_with(
            "vacuum-id-1",
            VacuumCleanerV2Commands.START_CLEAN,
            "command",
            {
                "action": VacuumCleanMode.SWEEP.value,
                "param": {
                    "fanLevel": 1,
                    "times": 1,
                },
            },
        )


async def test_k10_plus_pro_combo_set_fan_speed(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test k10+ Pro Combo set fan speed."""

    mock_list_devices.side_effect = [
        [
            Device(
                version="V1.0",
                deviceId="vacuum-id-1",
                deviceName="vacuum-1",
                deviceType="Robot Vacuum Cleaner K10+ Pro Combo",
                hubDeviceId="test-hub-id",
            )
        ]
    ]
    mock_get_status.side_effect = [
        {
            "deviceType": "Robot Vacuum Cleaner K10+ Pro Combo",
            "workingStatus": "Cleaning",
            "battery": 50,
            "onlineStatus": "online",
        },
    ]

    await configure_integration(hass)
    entity_id = "vacuum.vacuum_1"
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            VACUUM_DOMAIN,
            VacuumService.SET_FAN_SPEED,
            {
                TargetKey.ENTITY_ID: entity_id,
                VacuumServiceArgument.FAN_SPEED: VACUUM_FAN_SPEED_QUIET,
            },
            blocking=True,
        )
        mock_send_command.assert_called_once_with(
            "vacuum-id-1",
            VacuumCleanerV2Commands.CHANGE_PARAM,
            "command",
            {
                "fanLevel": 1,
                "times": 1,
            },
        )


async def test_s20_start(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test s20 start."""

    mock_list_devices.side_effect = [
        [
            Device(
                version="V1.0",
                deviceId="vacuum-id-1",
                deviceName="vacuum-1",
                deviceType="S20",
                hubDeviceId="test-hub-id",
            )
        ]
    ]
    mock_get_status.side_effect = [
        {
            "deviceType": "s20",
            "workingStatus": "Cleaning",
            "battery": 50,
            "onlineStatus": "online",
        },
    ]

    await configure_integration(hass)
    entity_id = "vacuum.vacuum_1"
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            VACUUM_DOMAIN,
            VacuumService.START,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_send_command.assert_called_once_with(
            "vacuum-id-1",
            VacuumCleanerV3Commands.START_CLEAN,
            "command",
            {
                "action": VacuumCleanMode.SWEEP.value,
                "param": {
                    "fanLevel": 0,
                    "waterLevel": 1,
                    "times": 1,
                },
            },
        )


async def test_s20_set_fan_speed(
    hass: HomeAssistant, mock_list_devices, mock_get_status
) -> None:
    """Test s20 set fan speed."""

    mock_list_devices.side_effect = [
        [
            Device(
                version="V1.0",
                deviceId="vacuum-id-1",
                deviceName="vacuum-1",
                deviceType="S20",
                hubDeviceId="test-hub-id",
            )
        ]
    ]
    mock_get_status.side_effect = [
        {
            "deviceType": "S20",
            "workingStatus": "Cleaning",
            "battery": 50,
            "onlineStatus": "online",
        },
    ]

    await configure_integration(hass)
    entity_id = "vacuum.vacuum_1"
    with patch.object(SwitchBotAPI, "send_command") as mock_send_command:
        await hass.services.async_call(
            VACUUM_DOMAIN,
            VacuumService.SET_FAN_SPEED,
            {
                TargetKey.ENTITY_ID: entity_id,
                VacuumServiceArgument.FAN_SPEED: VACUUM_FAN_SPEED_QUIET,
            },
            blocking=True,
        )
        mock_send_command.assert_called_once_with(
            "vacuum-id-1",
            VacuumCleanerV3Commands.CHANGE_PARAM,
            "command",
            {
                "fanLevel": 1,
                "waterLevel": 1,
                "times": 1,
            },
        )
