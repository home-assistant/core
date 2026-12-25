"""Tests for Broadlink remotes."""

import asyncio
from base64 import b64decode, b64encode
from collections.abc import Generator
from datetime import timedelta
from typing import Any
from unittest.mock import call, patch

from broadlink_async.exceptions import (
    BroadlinkException,
    CommandNotSupportedError,
    NetworkTimeoutError,
    StorageError,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
)

from homeassistant.components.broadlink.const import DOMAIN
from homeassistant.components.broadlink.remote import CODE_SAVE_DELAY, FLAG_SAVE_DELAY
from homeassistant.components.broadlink.updater import BroadlinkRMUpdateManager
from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.components.remote import DOMAIN as REMOTE_DOMAIN, RemoteService
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import BroadlinkDevice, MockSetup, get_device

REMOTE_DEVICES = ["Entrance", "Living Room", "Office", "Garage", "Study"]

SUBDEVICE = "Living Room"

IR_PACKET = (
    "JgBGAJKVETkRORA6ERQRFBEUERQRFBE5ETkQOhAVEBUQFREUEBUQ"
    "OhEUERQRORE5EBURFBA6EBUQOhE5EBUQFRA6EDoRFBEADQUAAA=="
)
IR_PACKET_ALT = "JgAEAAECAwQ="
RF_PACKET = bytes.fromhex("b2000600111122223333")


@pytest.fixture
def no_learning_delay() -> Generator[None]:
    """Make the learning loop poll the device without waiting."""
    with patch("homeassistant.components.broadlink.remote.LEARNING_POLL_INTERVAL", 0):
        yield


async def _async_setup_remote(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device: BroadlinkDevice,
) -> tuple[MockSetup, str]:
    """Set up a device and return its mocked setup and remote entity id."""
    mock_setup = await device.setup_entry(hass)
    entries = er.async_entries_for_config_entry(
        entity_registry, mock_setup.entry.entry_id
    )
    remote = next(entry for entry in entries if entry.domain == Platform.REMOTE)
    return mock_setup, remote.entity_id


async def _async_reload_remote(hass: HomeAssistant, mock_setup: MockSetup) -> None:
    """Reload the config entry, so the remote reads its codes back from storage."""
    with patch(
        "homeassistant.components.broadlink.device.blk.gendevice",
        return_value=mock_setup.api,
    ):
        await hass.config_entries.async_reload(mock_setup.entry.entry_id)
        await hass.async_block_till_done()


async def _async_call_remote(
    hass: HomeAssistant, service: str, entity_id: str, **data: Any
) -> None:
    """Call a remote action for the subdevice."""
    await hass.services.async_call(
        REMOTE_DOMAIN,
        service,
        {"entity_id": entity_id, "device": SUBDEVICE, **data},
        blocking=True,
    )


async def test_remote_setup_works(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a successful setup with all remotes."""
    for device in map(get_device, REMOTE_DEVICES):
        mock_setup = await device.setup_entry(hass)

        device_entry = device_registry.async_get_device_by_identifier(
            (DOMAIN, mock_setup.entry.unique_id), mock_setup.entry.entry_id
        )
        entries = er.async_entries_for_device(entity_registry, device_entry.id)
        remotes = [entry for entry in entries if entry.domain == Platform.REMOTE]
        assert len(remotes) == 1

        remote = remotes[0]
        assert (
            hass.states.get(remote.entity_id).attributes[
                EntityStateAttribute.FRIENDLY_NAME
            ]
            == device.name
        )
        assert hass.states.get(remote.entity_id).state == STATE_ON
        assert mock_setup.api.auth.call_count == 1


async def test_remote_send_command(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test sending a command with all remotes."""
    for device in map(get_device, REMOTE_DEVICES):
        mock_setup = await device.setup_entry(hass)

        device_entry = device_registry.async_get_device_by_identifier(
            (DOMAIN, mock_setup.entry.unique_id), mock_setup.entry.entry_id
        )
        entries = er.async_entries_for_device(entity_registry, device_entry.id)
        remotes = [entry for entry in entries if entry.domain == Platform.REMOTE]
        assert len(remotes) == 1

        remote = remotes[0]
        await hass.services.async_call(
            REMOTE_DOMAIN,
            RemoteService.SEND_COMMAND,
            {"entity_id": remote.entity_id, "command": "b64:" + IR_PACKET},
            blocking=True,
        )

        assert mock_setup.api.send_data.call_count == 1
        assert mock_setup.api.send_data.call_args == call(b64decode(IR_PACKET))
        assert mock_setup.api.auth.call_count == 1


@pytest.mark.parametrize(
    ("error", "ticks_to_unavailable"),
    [
        # OSError flips availability on the first failure (fast path).
        (OSError("connection refused"), 1),
        # A generic BroadlinkException keeps the entity available across the
        # first three failed cycles and only flips once SCAN_INTERVAL * 3 has
        # elapsed since the last successful update.
        (BroadlinkException("update failed"), 4),
    ],
)
async def test_remote_availability(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    error: Exception,
    ticks_to_unavailable: int,
) -> None:
    """Test the remote becomes unavailable on disconnect and recovers on reconnect."""
    device = get_device("Garage")
    mock_setup = await device.setup_entry(hass)

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_setup.entry.unique_id), mock_setup.entry.entry_id
    )
    entries = er.async_entries_for_device(entity_registry, device_entry.id)
    remote = next(entry for entry in entries if entry.domain == Platform.REMOTE)

    assert hass.states.get(remote.entity_id).state == STATE_ON

    mock_setup.api.check_sensors.side_effect = error

    for _ in range(ticks_to_unavailable - 1):
        freezer.tick(BroadlinkRMUpdateManager.SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert hass.states.get(remote.entity_id).state == STATE_ON

    freezer.tick(BroadlinkRMUpdateManager.SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(remote.entity_id).state == STATE_UNAVAILABLE

    mock_setup.api.check_sensors.side_effect = None

    freezer.tick(BroadlinkRMUpdateManager.SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(remote.entity_id).state == STATE_ON


async def test_remote_turn_off_turn_on(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test we do not send commands if the remotes are off."""
    for device in map(get_device, REMOTE_DEVICES):
        mock_setup = await device.setup_entry(hass)

        device_entry = device_registry.async_get_device_by_identifier(
            (DOMAIN, mock_setup.entry.unique_id), mock_setup.entry.entry_id
        )
        entries = er.async_entries_for_device(entity_registry, device_entry.id)
        remotes = [entry for entry in entries if entry.domain == Platform.REMOTE]
        assert len(remotes) == 1

        remote = remotes[0]
        await hass.services.async_call(
            REMOTE_DOMAIN,
            RemoteService.TURN_OFF,
            {"entity_id": remote.entity_id},
            blocking=True,
        )
        assert hass.states.get(remote.entity_id).state == STATE_OFF

        await hass.services.async_call(
            REMOTE_DOMAIN,
            RemoteService.SEND_COMMAND,
            {"entity_id": remote.entity_id, "command": "b64:" + IR_PACKET},
            blocking=True,
        )
        assert mock_setup.api.send_data.call_count == 0

        await hass.services.async_call(
            REMOTE_DOMAIN,
            RemoteService.TURN_ON,
            {"entity_id": remote.entity_id},
            blocking=True,
        )
        assert hass.states.get(remote.entity_id).state == STATE_ON

        await hass.services.async_call(
            REMOTE_DOMAIN,
            RemoteService.SEND_COMMAND,
            {"entity_id": remote.entity_id, "command": "b64:" + IR_PACKET},
            blocking=True,
        )
        assert mock_setup.api.send_data.call_count == 1
        assert mock_setup.api.send_data.call_args == call(b64decode(IR_PACKET))
        assert mock_setup.api.auth.call_count == 1


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(BroadlinkException("boom"), id="broadlink_error"),
        pytest.param(OSError("boom"), id="os_error"),
    ],
)
async def test_remote_send_command_error_stops_sending(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    error: Exception,
) -> None:
    """Test a failure aborts the remaining commands and raises."""
    device = get_device("Entrance")
    mock_setup, entity_id = await _async_setup_remote(hass, entity_registry, device)
    mock_setup.api.send_data.side_effect = [None, error]

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            REMOTE_DOMAIN,
            RemoteService.SEND_COMMAND,
            {
                "entity_id": entity_id,
                "command": ["b64:" + IR_PACKET] * 3,
                "delay_secs": 0,
            },
            blocking=True,
        )

    assert mock_setup.api.send_data.call_count == 2
    assert exc_info.value.translation_key == "send_command_failed"
    assert exc_info.value.translation_domain == DOMAIN


@pytest.mark.usefixtures("no_learning_delay")
async def test_remote_send_command_error_stores_toggle_flags(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the toggle flags are stored when sending fails partway."""
    device = get_device("Entrance")
    mock_setup, entity_id = await _async_setup_remote(hass, entity_registry, device)
    mock_setup.api.check_data.side_effect = [
        b64decode(IR_PACKET),
        b64decode(IR_PACKET_ALT),
    ]
    await _async_call_remote(
        hass,
        RemoteService.LEARN_COMMAND,
        entity_id,
        command=["toggle"],
        alternative=True,
    )
    mock_setup.api.send_data.side_effect = [None, BroadlinkException("boom")]

    with pytest.raises(HomeAssistantError):
        await _async_call_remote(
            hass,
            RemoteService.SEND_COMMAND,
            entity_id,
            command=["toggle", "toggle"],
            delay_secs=0,
        )

    freezer.tick(timedelta(seconds=FLAG_SAVE_DELAY))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    await _async_reload_remote(hass, mock_setup)
    mock_setup.api.send_data.reset_mock(side_effect=True)

    await _async_call_remote(
        hass, RemoteService.SEND_COMMAND, entity_id, command=["toggle"]
    )

    assert mock_setup.api.send_data.call_args_list == [call(b64decode(IR_PACKET_ALT))]


@pytest.mark.usefixtures("no_learning_delay")
async def test_remote_learn_command_error_stops_learning(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a fatal learning error stops learning but stores what was learned."""
    device = get_device("Entrance")
    mock_setup, entity_id = await _async_setup_remote(hass, entity_registry, device)
    mock_setup.api.check_data.return_value = b64decode(IR_PACKET)
    mock_setup.api.enter_learning.side_effect = [None, NetworkTimeoutError("boom")]

    with pytest.raises(HomeAssistantError) as exc_info:
        await _async_call_remote(
            hass,
            RemoteService.LEARN_COMMAND,
            entity_id,
            command=["first", "second", "third"],
        )

    assert mock_setup.api.enter_learning.call_count == 2
    assert exc_info.value.translation_key == "learn_command_failed"
    assert exc_info.value.translation_domain == DOMAIN

    await _async_reload_remote(hass, mock_setup)
    await _async_call_remote(
        hass, RemoteService.SEND_COMMAND, entity_id, command=["first"]
    )

    assert mock_setup.api.send_data.call_args_list == [call(b64decode(IR_PACKET))]


@pytest.mark.parametrize(
    ("side_effect", "translation_key", "learned"),
    [
        pytest.param(
            [None, BroadlinkException("boom"), None],
            "learn_command_failed",
            ["first", "third"],
            id="one_command_failed",
        ),
        pytest.param(
            [BroadlinkException("boom"), None, BroadlinkException("boom")],
            "learn_commands_failed",
            ["second"],
            id="two_commands_failed",
        ),
    ],
)
@pytest.mark.usefixtures("no_learning_delay")
async def test_remote_learn_command_skips_failed_commands(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    side_effect: list[Exception | None],
    translation_key: str,
    learned: list[str],
) -> None:
    """Test an unreadable command is skipped while the others are learned."""
    device = get_device("Entrance")
    mock_setup, entity_id = await _async_setup_remote(hass, entity_registry, device)
    mock_setup.api.check_data.return_value = b64decode(IR_PACKET)
    mock_setup.api.enter_learning.side_effect = side_effect

    with pytest.raises(HomeAssistantError) as exc_info:
        await _async_call_remote(
            hass,
            RemoteService.LEARN_COMMAND,
            entity_id,
            command=["first", "second", "third"],
        )

    assert mock_setup.api.enter_learning.call_count == 3
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_domain == DOMAIN

    await _async_call_remote(
        hass, RemoteService.SEND_COMMAND, entity_id, command=learned, delay_secs=0
    )

    assert mock_setup.api.send_data.call_args_list == [
        call(b64decode(IR_PACKET))
    ] * len(learned)


@pytest.mark.usefixtures("no_learning_delay")
async def test_remote_delete_command_reports_unknown_commands(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test partially unknown commands are reported, known ones are deleted."""
    device = get_device("Entrance")
    mock_setup, entity_id = await _async_setup_remote(hass, entity_registry, device)
    mock_setup.api.check_data.return_value = b64decode(IR_PACKET)
    await _async_call_remote(
        hass, RemoteService.LEARN_COMMAND, entity_id, command=["known", "other"]
    )

    with pytest.raises(ServiceValidationError) as exc_info:
        await _async_call_remote(
            hass, RemoteService.DELETE_COMMAND, entity_id, command=["known", "unknown"]
        )

    assert exc_info.value.translation_key == "command_not_found"
    assert exc_info.value.translation_domain == DOMAIN

    freezer.tick(timedelta(seconds=CODE_SAVE_DELAY))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    await _async_reload_remote(hass, mock_setup)

    await _async_call_remote(
        hass, RemoteService.SEND_COMMAND, entity_id, command=["other"]
    )
    assert mock_setup.api.send_data.call_args_list == [call(b64decode(IR_PACKET))]

    with pytest.raises(ServiceValidationError, match="Command not found: 'known'"):
        await _async_call_remote(
            hass, RemoteService.SEND_COMMAND, entity_id, command=["known"]
        )


@pytest.mark.parametrize(
    ("commands", "subdevice", "translation_key"),
    [
        pytest.param(
            ["unknown", "missing"],
            SUBDEVICE,
            "commands_not_found",
            id="only_unknown_commands",
        ),
        pytest.param(
            ["known"],
            "Nonexistent",
            "device_not_found",
            id="unknown_subdevice",
        ),
    ],
)
@pytest.mark.usefixtures("no_learning_delay")
async def test_remote_delete_command_reports_invalid_input(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    commands: list[str],
    subdevice: str,
    translation_key: str,
) -> None:
    """Test nothing is deleted when no command matches the request."""
    device = get_device("Entrance")
    mock_setup, entity_id = await _async_setup_remote(hass, entity_registry, device)
    mock_setup.api.check_data.return_value = b64decode(IR_PACKET)
    await _async_call_remote(
        hass, RemoteService.LEARN_COMMAND, entity_id, command=["known", "other"]
    )

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            REMOTE_DOMAIN,
            RemoteService.DELETE_COMMAND,
            {"entity_id": entity_id, "device": subdevice, "command": commands},
            blocking=True,
        )

    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_domain == DOMAIN

    await _async_call_remote(
        hass,
        RemoteService.SEND_COMMAND,
        entity_id,
        command=["known", "other"],
        delay_secs=0,
    )

    assert mock_setup.api.send_data.call_args_list == [call(b64decode(IR_PACKET))] * 2


@pytest.fixture
def mock_sleep() -> Generator[None]:
    """Skip the one-second delays while learning RF codes."""
    with patch("homeassistant.components.broadlink.remote.asyncio.sleep"):
        yield


@pytest.mark.usefixtures("mock_sleep")
async def test_remote_learn_rf_command(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_storage: dict[str, Any],
) -> None:
    """Test learning an RF command uses the swept frequency and stores the code."""
    device = get_device("Garage")
    mock_setup, entity_id = await _async_setup_remote(hass, entity_registry, device)
    mock_setup.api.check_frequency.return_value = (True, 433.92)
    mock_setup.api.check_data.return_value = RF_PACKET

    await _async_call_remote(
        hass, RemoteService.LEARN_COMMAND, entity_id, command="light", command_type="rf"
    )

    assert mock_setup.api.sweep_frequency.call_count == 1
    assert mock_setup.api.find_rf_packet.call_args == call(433.92)
    # A learn that got its code has nothing to cancel.
    assert mock_setup.api.cancel_sweep_frequency.call_count == 0
    codes = hass_storage[f"broadlink_remote_{device.mac}_codes"]["data"]
    assert codes == {SUBDEVICE: {"light": b64encode(RF_PACKET).decode()}}

    await _async_call_remote(
        hass, RemoteService.SEND_COMMAND, entity_id, command="light"
    )

    assert mock_setup.api.send_data.call_args == call(RF_PACKET)


@pytest.mark.parametrize(
    (
        "api_method",
        "side_effect",
        "frequency_result",
        "learning_timeout",
        "sweep_cancels",
    ),
    [
        pytest.param(
            "sweep_frequency",
            CommandNotSupportedError(-4, "Command not supported"),
            (True, 433.92),
            timedelta(seconds=30),
            0,
            id="sweep_not_supported",
        ),
        pytest.param(
            "check_frequency",
            CommandNotSupportedError(-4, "Command not supported"),
            (True, 433.92),
            timedelta(seconds=30),
            1,
            id="check_frequency_error",
        ),
        pytest.param(
            "check_frequency",
            None,
            (False, 0.0),
            # Short enough for the test, long enough to poll at least once.
            timedelta(milliseconds=10),
            1,
            id="frequency_never_locks",
        ),
        pytest.param(
            "find_rf_packet",
            CommandNotSupportedError(-4, "Command not supported"),
            (True, 433.92),
            timedelta(seconds=30),
            0,
            id="find_packet_not_supported",
        ),
    ],
)
@pytest.mark.usefixtures("mock_sleep")
async def test_remote_learn_rf_command_failure(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_storage: dict[str, Any],
    api_method: str,
    side_effect: Exception | None,
    frequency_result: tuple[bool, float],
    learning_timeout: timedelta,
    sweep_cancels: int,
) -> None:
    """Test a failure while learning an RF command is reported to the caller."""
    device = get_device("Garage")
    mock_setup, entity_id = await _async_setup_remote(hass, entity_registry, device)
    mock_setup.api.check_frequency.return_value = frequency_result
    getattr(mock_setup.api, api_method).side_effect = side_effect

    with (
        patch(
            "homeassistant.components.broadlink.remote.LEARNING_TIMEOUT",
            learning_timeout,
        ),
        pytest.raises(HomeAssistantError, match="Failed to learn command 'light'"),
    ):
        await _async_call_remote(
            hass,
            RemoteService.LEARN_COMMAND,
            entity_id,
            command="light",
            command_type="rf",
        )

    assert getattr(mock_setup.api, api_method).called
    assert mock_setup.api.cancel_sweep_frequency.call_count == sweep_cancels
    assert f"broadlink_remote_{device.mac}_codes" not in hass_storage


@pytest.mark.usefixtures("mock_sleep")
async def test_remote_learn_rf_command_cancelled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test cancelling RF learning while polling the frequency ends the sweep."""
    device = get_device("Garage")
    mock_setup, entity_id = await _async_setup_remote(hass, entity_registry, device)
    mock_setup.api.check_frequency.side_effect = asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await _async_call_remote(
            hass,
            RemoteService.LEARN_COMMAND,
            entity_id,
            command="light",
            command_type="rf",
        )

    assert mock_setup.api.cancel_sweep_frequency.call_count == 1


async def _async_set_rf_learn_frequency(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, entry_id: str, option: str
) -> None:
    """Choose the carrier RF learning listens on."""
    select = next(
        entry
        for entry in er.async_entries_for_config_entry(entity_registry, entry_id)
        if entry.domain == Platform.SELECT
    )
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: select.entity_id,
            SelectServiceArgument.OPTION: option,
        },
        blocking=True,
    )


@pytest.mark.parametrize(
    ("option", "frequency"),
    [
        pytest.param("433_92", 433.92, id="433_92"),
        pytest.param("315", 315.0, id="315"),
    ],
)
@pytest.mark.usefixtures("mock_sleep")
async def test_remote_learn_rf_command_at_frequency(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_storage: dict[str, Any],
    option: str,
    frequency: float,
) -> None:
    """Test learning an RF command on a chosen frequency skips the sweep."""
    device = get_device("Garage")
    mock_setup, entity_id = await _async_setup_remote(hass, entity_registry, device)
    await _async_set_rf_learn_frequency(
        hass, entity_registry, mock_setup.entry.entry_id, option
    )
    mock_setup.api.check_data.return_value = RF_PACKET

    await _async_call_remote(
        hass, RemoteService.LEARN_COMMAND, entity_id, command="light", command_type="rf"
    )

    assert mock_setup.api.sweep_frequency.call_count == 0
    assert mock_setup.api.check_frequency.call_count == 0
    assert mock_setup.api.find_rf_packet.call_args_list == [call(frequency)]
    assert mock_setup.api.cancel_sweep_frequency.call_count == 0
    codes = hass_storage[f"broadlink_remote_{device.mac}_codes"]["data"]
    assert codes == {SUBDEVICE: {"light": b64encode(RF_PACKET).decode()}}


async def _async_set_rf_learn_custom_frequency(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, entry_id: str, value: float
) -> None:
    """Set the custom carrier RF learning listens on."""
    number = next(
        entry
        for entry in er.async_entries_for_config_entry(entity_registry, entry_id)
        if entry.domain == Platform.NUMBER
    )
    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: number.entity_id, NumberServiceArgument.VALUE: value},
        blocking=True,
    )


@pytest.mark.usefixtures("mock_sleep")
async def test_remote_learn_rf_command_at_custom_frequency(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_storage: dict[str, Any],
) -> None:
    """Test learning an RF command on a custom frequency."""
    device = get_device("Garage")
    mock_setup, entity_id = await _async_setup_remote(hass, entity_registry, device)
    await _async_set_rf_learn_frequency(
        hass, entity_registry, mock_setup.entry.entry_id, "custom"
    )
    await _async_set_rf_learn_custom_frequency(
        hass, entity_registry, mock_setup.entry.entry_id, 433.77
    )
    mock_setup.api.check_data.return_value = RF_PACKET

    await _async_call_remote(
        hass, RemoteService.LEARN_COMMAND, entity_id, command="light", command_type="rf"
    )

    assert mock_setup.api.sweep_frequency.call_count == 0
    assert mock_setup.api.find_rf_packet.call_args_list == [call(433.77)]
    codes = hass_storage[f"broadlink_remote_{device.mac}_codes"]["data"]
    assert codes == {SUBDEVICE: {"light": b64encode(RF_PACKET).decode()}}


@pytest.mark.parametrize("value", [305.0, 335.0, 433.42, 438.0])
@pytest.mark.usefixtures("mock_sleep")
async def test_remote_learn_rf_command_custom_frequency_bounds(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    value: float,
) -> None:
    """Test the ends of the ranges an RM4 pro receives on can be learned on."""
    device = get_device("Garage")
    mock_setup, entity_id = await _async_setup_remote(hass, entity_registry, device)
    await _async_set_rf_learn_frequency(
        hass, entity_registry, mock_setup.entry.entry_id, "custom"
    )
    await _async_set_rf_learn_custom_frequency(
        hass, entity_registry, mock_setup.entry.entry_id, value
    )
    mock_setup.api.check_data.return_value = RF_PACKET

    await _async_call_remote(
        hass, RemoteService.LEARN_COMMAND, entity_id, command="light", command_type="rf"
    )

    assert mock_setup.api.find_rf_packet.call_args_list == [call(value)]


@pytest.mark.usefixtures("mock_sleep")
async def test_remote_learn_rf_command_restored_frequency_out_of_range(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a custom frequency saved before the ranges changed is refused."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("select.garage_rf_learning_frequency", "custom"),
                {},
            ),
            (
                State("number.garage_custom_rf_learning_frequency", "432"),
                {
                    "native_max_value": 438.0,
                    "native_min_value": 305.0,
                    "native_step": 0.001,
                    "native_unit_of_measurement": "MHz",
                    "native_value": 432.0,
                },
            ),
        ],
    )
    device = get_device("Garage")
    mock_setup, entity_id = await _async_setup_remote(hass, entity_registry, device)

    with pytest.raises(ServiceValidationError) as exc_info:
        await _async_call_remote(
            hass,
            RemoteService.LEARN_COMMAND,
            entity_id,
            command="light",
            command_type="rf",
        )

    assert exc_info.value.translation_key == "rf_learn_frequency_not_supported"
    assert exc_info.value.translation_placeholders == {
        "frequency": "432",
        "ranges": "305-335 MHz, 433.42-438 MHz",
    }
    assert mock_setup.api.find_rf_packet.call_count == 0
    assert mock_setup.api.sweep_frequency.call_count == 0


@pytest.mark.usefixtures("mock_sleep")
async def test_remote_learn_rf_command_alternative_at_frequency(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_storage: dict[str, Any],
) -> None:
    """Test learning an alternative code on a chosen frequency learns twice."""
    device = get_device("Garage")
    mock_setup, entity_id = await _async_setup_remote(hass, entity_registry, device)
    await _async_set_rf_learn_frequency(
        hass, entity_registry, mock_setup.entry.entry_id, "433_92"
    )
    mock_setup.api.check_data.return_value = RF_PACKET

    await _async_call_remote(
        hass,
        RemoteService.LEARN_COMMAND,
        entity_id,
        command="light",
        command_type="rf",
        alternative=True,
    )

    assert mock_setup.api.sweep_frequency.call_count == 0
    assert mock_setup.api.find_rf_packet.call_args_list == [call(433.92)] * 2
    code = b64encode(RF_PACKET).decode()
    codes = hass_storage[f"broadlink_remote_{device.mac}_codes"]["data"]
    assert codes == {SUBDEVICE: {"light": [code, code]}}


@pytest.mark.parametrize(
    ("option", "expected_created", "expected_dismissed", "pauses"),
    [
        pytest.param(
            "sweep",
            [
                ("sweep_frequency", "Press and hold the 'light' button."),
                ("learn_command", "Press the 'light' button again."),
            ],
            ["sweep_frequency", "learn_command"],
            True,
            id="sweep",
        ),
        pytest.param(
            "433_92",
            [("learn_command", "Press the 'light' button.")],
            ["learn_command"],
            False,
            id="at_frequency",
        ),
    ],
)
async def test_remote_learn_rf_command_prompts(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    option: str,
    expected_created: list[tuple[str, str]],
    expected_dismissed: list[str],
    pauses: bool,
) -> None:
    """Test what the user is asked to do, and the pause only after a sweep."""
    device = get_device("Garage")
    mock_setup, entity_id = await _async_setup_remote(hass, entity_registry, device)
    await _async_set_rf_learn_frequency(
        hass, entity_registry, mock_setup.entry.entry_id, option
    )
    mock_setup.api.check_frequency.return_value = (True, 433.92)
    mock_setup.api.check_data.return_value = RF_PACKET

    with (
        # Poll without waiting, so the only one-second sleep is the pause.
        patch("homeassistant.components.broadlink.remote.LEARNING_POLL_INTERVAL", 0),
        patch("homeassistant.components.broadlink.remote.asyncio.sleep") as mock_sleep,
        patch(
            "homeassistant.components.broadlink.remote.persistent_notification"
        ) as mock_notification,
    ):
        await _async_call_remote(
            hass,
            RemoteService.LEARN_COMMAND,
            entity_id,
            command="light",
            command_type="rf",
        )

    created = [
        (create.kwargs["notification_id"], create.args[1])
        for create in mock_notification.async_create.call_args_list
    ]
    dismissed = [
        dismiss.kwargs["notification_id"]
        for dismiss in mock_notification.async_dismiss.call_args_list
    ]
    assert created == expected_created
    assert dismissed == expected_dismissed
    # The settling pause comes only between a sweep and the learn.
    assert (call(1) in mock_sleep.call_args_list) is pauses


@pytest.mark.usefixtures("mock_sleep")
async def test_remote_learn_rf_command_rm_pro_sweeps(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_storage: dict[str, Any],
) -> None:
    """Test an RM pro, which has no frequency setting, still sweeps."""
    device = get_device("Office")
    mock_setup, entity_id = await _async_setup_remote(hass, entity_registry, device)
    mock_setup.api.check_frequency.return_value = (True, 433.92)
    mock_setup.api.check_data.return_value = RF_PACKET

    await _async_call_remote(
        hass, RemoteService.LEARN_COMMAND, entity_id, command="light", command_type="rf"
    )

    assert mock_setup.api.sweep_frequency.call_count == 1
    assert mock_setup.api.find_rf_packet.call_args_list == [call(433.92)]
    codes = hass_storage[f"broadlink_remote_{device.mac}_codes"]["data"]
    assert codes == {SUBDEVICE: {"light": b64encode(RF_PACKET).decode()}}


@pytest.mark.parametrize(
    ("option", "sweeps"),
    [
        pytest.param("sweep", 1, id="after_sweep"),
        pytest.param("433_92", 0, id="at_frequency"),
    ],
)
@pytest.mark.usefixtures("mock_sleep")
async def test_remote_learn_rf_command_timeout_leaves_learning(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_storage: dict[str, Any],
    option: str,
    sweeps: int,
) -> None:
    """Test a learn that hears nothing takes the device out of learning mode."""
    device = get_device("Garage")
    mock_setup, entity_id = await _async_setup_remote(hass, entity_registry, device)
    await _async_set_rf_learn_frequency(
        hass, entity_registry, mock_setup.entry.entry_id, option
    )
    mock_setup.api.check_frequency.return_value = (True, 433.92)
    mock_setup.api.check_data.side_effect = StorageError(-5, "Nothing yet")

    with (
        patch(
            "homeassistant.components.broadlink.remote.LEARNING_TIMEOUT",
            timedelta(milliseconds=10),
        ),
        pytest.raises(HomeAssistantError, match="Failed to learn command 'light'"),
    ):
        await _async_call_remote(
            hass,
            RemoteService.LEARN_COMMAND,
            entity_id,
            command="light",
            command_type="rf",
        )

    assert mock_setup.api.sweep_frequency.call_count == sweeps
    assert mock_setup.api.cancel_sweep_frequency.call_count == 1
    assert f"broadlink_remote_{device.mac}_codes" not in hass_storage


@pytest.mark.usefixtures("mock_sleep")
async def test_remote_learn_rf_command_cancelled_while_learning(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test cancelling RF learning while waiting for the code ends learning."""
    device = get_device("Garage")
    mock_setup, entity_id = await _async_setup_remote(hass, entity_registry, device)
    await _async_set_rf_learn_frequency(
        hass, entity_registry, mock_setup.entry.entry_id, "433_92"
    )
    mock_setup.api.check_data.side_effect = asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await _async_call_remote(
            hass,
            RemoteService.LEARN_COMMAND,
            entity_id,
            command="light",
            command_type="rf",
        )

    assert mock_setup.api.cancel_sweep_frequency.call_count == 1


@pytest.mark.parametrize(
    ("side_effect", "learning_timeout", "expected"),
    [
        pytest.param(
            StorageError(-5, "Nothing yet"),
            timedelta(milliseconds=10),
            HomeAssistantError,
            id="no_code_in_time",
        ),
        pytest.param(
            NetworkTimeoutError("No response"),
            timedelta(seconds=30),
            HomeAssistantError,
            id="device_stops_answering",
        ),
        pytest.param(
            asyncio.CancelledError,
            timedelta(seconds=30),
            asyncio.CancelledError,
            id="cancelled",
        ),
    ],
)
@pytest.mark.usefixtures("mock_sleep")
async def test_remote_learn_rf_command_leaves_learning_mode(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_storage: dict[str, Any],
    side_effect: Exception | type[BaseException],
    learning_timeout: timedelta,
    expected: type[BaseException],
) -> None:
    """Test a learn that ends without a code takes the device out of learning mode."""
    device = get_device("Garage")
    mock_setup, entity_id = await _async_setup_remote(hass, entity_registry, device)
    mock_setup.api.check_frequency.return_value = (True, 433.92)
    mock_setup.api.check_data.side_effect = side_effect

    with (
        patch(
            "homeassistant.components.broadlink.remote.LEARNING_TIMEOUT",
            learning_timeout,
        ),
        pytest.raises(expected),
    ):
        await _async_call_remote(
            hass,
            RemoteService.LEARN_COMMAND,
            entity_id,
            command="light",
            command_type="rf",
        )

    # The sweep found the frequency, so this cancel is for the learn itself.
    assert mock_setup.api.find_rf_packet.call_args_list == [call(433.92)]
    assert mock_setup.api.cancel_sweep_frequency.call_count == 1
    assert f"broadlink_remote_{device.mac}_codes" not in hass_storage


@pytest.mark.parametrize(
    ("service", "service_data"),
    [
        pytest.param(
            RemoteService.SEND_COMMAND,
            {"command": "b64:" + b64encode(RF_PACKET).decode()},
            id="send",
        ),
        pytest.param(
            RemoteService.SEND_COMMAND,
            {"command": "b64:" + b64encode(b"\xb1" + RF_PACKET[1:]).decode()},
            id="send_rm4_packet",
        ),
        pytest.param(
            RemoteService.SEND_COMMAND,
            {"command": "b64:" + b64encode(b"\xb4" + RF_PACKET[1:]).decode()},
            id="send_315mhz_packet",
        ),
        pytest.param(
            RemoteService.LEARN_COMMAND,
            {"device": "fan", "command": "light", "command_type": "rf"},
            id="learn",
        ),
    ],
)
async def test_remote_rf_not_supported(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    service: str,
    service_data: dict[str, Any],
) -> None:
    """Test RF actions on a model without RF raise a validation error."""
    device = get_device("Entrance")
    mock_setup, entity_id = await _async_setup_remote(hass, entity_registry, device)
    del mock_setup.api.sweep_frequency

    with pytest.raises(ServiceValidationError, match="doesn't support RF commands"):
        await hass.services.async_call(
            REMOTE_DOMAIN,
            service,
            {"entity_id": entity_id, **service_data},
            blocking=True,
        )

    assert mock_setup.api.send_data.call_count == 0
