"""Tests for Shelly cover platform."""

from copy import deepcopy
from unittest.mock import AsyncMock, Mock

from freezegun.api import FrozenDateTimeFactory
import pytest

from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverEntityFeature,
    CoverEntityStateAttribute,
    CoverService,
    CoverServiceArgument,
    CoverState,
)
from homeassistant.components.shelly.const import (
    DOMAIN,
    RPC_COVER_UPDATE_TIME_SEC,
    ShellyService,
    ShellyServiceArgument,
)
from homeassistant.const import (
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceNotSupported
from homeassistant.helpers.entity_registry import EntityRegistry

from . import (
    init_integration,
    mock_polling_rpc_update,
    mutate_rpc_device_status,
    patch_platforms,
)

ROLLER_BLOCK_ID = 1


@pytest.fixture(autouse=True)
def fixture_platforms():
    """Limit platforms under test."""
    with patch_platforms([Platform.COVER]):
        yield


async def test_block_device_services(
    hass: HomeAssistant,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    entity_registry: EntityRegistry,
) -> None:
    """Test block device cover services."""
    entity_id = "cover.test_name"
    monkeypatch.setitem(mock_block_device.settings, "mode", "roller")
    await init_integration(hass, 1)

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {TargetKey.ENTITY_ID: entity_id, CoverServiceArgument.POSITION: 50},
        blocking=True,
    )
    assert (state := hass.states.get(entity_id))
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 50

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert (state := hass.states.get(entity_id))
    assert state.state == CoverState.OPENING

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert (state := hass.states.get(entity_id))
    assert state.state == CoverState.CLOSING

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert (state := hass.states.get(entity_id))
    assert state.state == CoverState.CLOSED

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-roller_0"


async def test_block_device_update(
    hass: HomeAssistant, mock_block_device: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test block device update."""
    monkeypatch.setattr(mock_block_device.blocks[ROLLER_BLOCK_ID], "rollerPos", 0)
    await init_integration(hass, 1)

    state = hass.states.get("cover.test_name")
    assert state
    assert state.state == CoverState.CLOSED

    monkeypatch.setattr(mock_block_device.blocks[ROLLER_BLOCK_ID], "rollerPos", 100)
    mock_block_device.mock_update()
    state = hass.states.get("cover.test_name")
    assert state
    assert state.state == CoverState.OPEN
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes


@pytest.mark.parametrize(
    ("last_direction", "expected_state"),
    [
        ("close", CoverState.CLOSED),
        ("open", CoverState.OPEN),
        # Nothing has moved since the device booted
        (None, STATE_UNKNOWN),
    ],
)
async def test_block_device_roller_without_positioning(
    hass: HomeAssistant,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    last_direction: str | None,
    expected_state: str,
) -> None:
    """Test an uncalibrated roller reports the direction it last travelled in."""
    settings = deepcopy(mock_block_device.settings)
    settings["rollers"][0]["positioning"] = False
    monkeypatch.setattr(mock_block_device, "settings", settings)

    status = deepcopy(mock_block_device.status)
    # An uncalibrated roller parks its position on 101
    status["rollers"] = [{"current_pos": 101, "last_direction": last_direction}]
    monkeypatch.setattr(mock_block_device, "status", status)

    await init_integration(hass, 1)

    assert (state := hass.states.get("cover.test_name"))
    assert state.state == expected_state
    assert state.attributes.get(CoverEntityStateAttribute.CURRENT_POSITION) is None
    # Stopping mid travel leaves the direction saying more than it knows, so
    # both buttons stay available
    assert state.attributes[EntityStateAttribute.ASSUMED_STATE] is True


async def test_block_device_roller_without_positioning_stopped(
    hass: HomeAssistant,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test stopping an uncalibrated roller keeps it on its last direction."""
    settings = deepcopy(mock_block_device.settings)
    settings["rollers"][0]["positioning"] = False
    monkeypatch.setattr(mock_block_device, "settings", settings)

    status = deepcopy(mock_block_device.status)
    status["rollers"] = [{"current_pos": 101, "last_direction": "close"}]
    monkeypatch.setattr(mock_block_device, "status", status)

    # An uncalibrated roller answers a command with position 101 as well
    monkeypatch.setattr(
        mock_block_device.blocks[ROLLER_BLOCK_ID],
        "set_state",
        AsyncMock(
            side_effect=lambda go, roller_pos=0: {"current_pos": 101, "state": go}
        ),
    )

    await init_integration(hass, 1)

    entity_id = "cover.test_name"
    assert (state := hass.states.get(entity_id))
    assert state.state == CoverState.CLOSED

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert (state := hass.states.get(entity_id))
    assert state.state == CoverState.CLOSED


async def test_block_device_no_roller_blocks(
    hass: HomeAssistant, mock_block_device: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test block device without roller blocks."""
    monkeypatch.setattr(mock_block_device.blocks[ROLLER_BLOCK_ID], "type", None)
    await init_integration(hass, 1)

    assert hass.states.get("cover.test_name") is None


async def test_rpc_device_services(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    entity_registry: EntityRegistry,
) -> None:
    """Test RPC device cover services."""
    entity_id = "cover.test_name_test_cover_0"
    await init_integration(hass, 2)

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {TargetKey.ENTITY_ID: entity_id, CoverServiceArgument.POSITION: 50},
        blocking=True,
    )

    mock_rpc_device.cover_set_position.assert_called_once_with(0, pos=50)
    assert (state := hass.states.get(entity_id))
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 50
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes

    mutate_rpc_device_status(
        monkeypatch, mock_rpc_device, "cover:0", "state", "opening"
    )
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.mock_update()

    mock_rpc_device.cover_open.assert_called_once_with(0)
    assert (state := hass.states.get(entity_id))
    assert state.state == CoverState.OPENING

    mutate_rpc_device_status(
        monkeypatch, mock_rpc_device, "cover:0", "state", "closing"
    )
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.mock_update()

    mock_rpc_device.cover_close.assert_called_once_with(0)
    assert (state := hass.states.get(entity_id))
    assert state.state == CoverState.CLOSING

    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "cover:0", "state", "closed")
    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "cover:0", "current_pos", 0)
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_rpc_device.mock_update()

    mock_rpc_device.cover_stop.assert_called_once_with(0)
    assert (state := hass.states.get(entity_id))
    assert state.state == CoverState.CLOSED

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-cover:0"


async def test_rpc_device_no_cover_keys(
    hass: HomeAssistant, mock_rpc_device: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test RPC device without cover keys."""
    monkeypatch.delitem(mock_rpc_device.status, "cover:0")
    await init_integration(hass, 2)

    assert hass.states.get("cover.test_name_test_cover_0") is None


async def test_rpc_device_update(
    hass: HomeAssistant, mock_rpc_device: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test RPC device update."""
    entity_id = "cover.test_name_test_cover_0"
    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "cover:0", "state", "closed")
    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "cover:0", "current_pos", 0)
    await init_integration(hass, 2)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSED

    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "cover:0", "state", "open")
    mutate_rpc_device_status(
        monkeypatch, mock_rpc_device, "cover:0", "current_pos", 100
    )
    mock_rpc_device.mock_update()
    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPEN


@pytest.mark.parametrize(
    ("initial_pos_control", "pos_control", "current_position"),
    [
        pytest.param(False, True, 100, id="calibrated"),
        pytest.param(True, False, None, id="calibration_lost"),
    ],
)
async def test_rpc_device_position_control_change(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    initial_pos_control: bool,
    pos_control: bool,
    current_position: int | None,
) -> None:
    """Test RPC cover updates position support when position control changes."""
    entity_id = "cover.test_name_test_cover_0"
    mutate_rpc_device_status(
        monkeypatch, mock_rpc_device, "cover:0", "pos_control", initial_pos_control
    )
    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "cover:0", "state", "open")
    mutate_rpc_device_status(
        monkeypatch, mock_rpc_device, "cover:0", "current_pos", 100
    )
    await init_integration(hass, 2)

    mutate_rpc_device_status(
        monkeypatch, mock_rpc_device, "cover:0", "pos_control", pos_control
    )
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert (
        bool(
            state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
            & CoverEntityFeature.SET_POSITION
        )
        is pos_control
    )
    assert (
        state.attributes.get(CoverEntityStateAttribute.CURRENT_POSITION)
        == current_position
    )
    assert state.attributes.get(EntityStateAttribute.ASSUMED_STATE, False) is (
        not pos_control
    )


@pytest.mark.parametrize(
    ("device_state", "current_pos", "expected_state"),
    [
        pytest.param("closed", 0, CoverState.CLOSED, id="closed"),
        # Some OEM firmwares (e.g. RaexMP46) never report "closed"
        pytest.param("stopped", 0, CoverState.CLOSED, id="stopped_at_zero"),
        pytest.param("stopped", 35, CoverState.OPEN, id="stopped_partway"),
        pytest.param("open", 100, CoverState.OPEN, id="open"),
    ],
)
async def test_rpc_device_position_control_closed(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    device_state: str,
    current_pos: int,
    expected_state: str,
) -> None:
    """Test RPC cover with position control is closed at position 0."""
    mutate_rpc_device_status(
        monkeypatch, mock_rpc_device, "cover:0", "state", device_state
    )
    mutate_rpc_device_status(
        monkeypatch, mock_rpc_device, "cover:0", "current_pos", current_pos
    )
    await init_integration(hass, 2)

    assert (state := hass.states.get("cover.test_name_test_cover_0"))
    assert state.state == expected_state
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == current_pos


@pytest.mark.parametrize(
    ("device_state", "last_direction", "expected_state"),
    [
        ("stopped", "close", CoverState.CLOSED),
        ("stopped", "open", CoverState.OPEN),
        # Nothing has moved since the device booted
        ("stopped", None, STATE_UNKNOWN),
        # A limit switch reports the end position
        ("closed", "close", CoverState.CLOSED),
        ("open", "open", CoverState.OPEN),
    ],
)
async def test_rpc_device_no_position_control(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    device_state: str,
    last_direction: str | None,
    expected_state: str,
) -> None:
    """Test RPC device with no position control reports its last direction."""
    mutate_rpc_device_status(
        monkeypatch, mock_rpc_device, "cover:0", "pos_control", False
    )
    mutate_rpc_device_status(
        monkeypatch, mock_rpc_device, "cover:0", "state", device_state
    )
    mutate_rpc_device_status(
        monkeypatch, mock_rpc_device, "cover:0", "last_direction", last_direction
    )
    await init_integration(hass, 2)

    assert (state := hass.states.get("cover.test_name_test_cover_0"))
    assert state.state == expected_state
    assert state.attributes.get(CoverEntityStateAttribute.CURRENT_POSITION) is None
    # Stopping mid travel leaves the direction saying more than it knows, so
    # both buttons stay available
    assert state.attributes[EntityStateAttribute.ASSUMED_STATE] is True


async def test_rpc_cover_tilt(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    entity_registry: EntityRegistry,
) -> None:
    """Test RPC cover that supports tilt."""
    entity_id = "cover.test_name_test_cover_0"

    config = deepcopy(mock_rpc_device.config)
    config["cover:0"]["slat"] = {"enable": True}
    monkeypatch.setattr(mock_rpc_device, "config", config)

    status = deepcopy(mock_rpc_device.status)
    status["cover:0"]["slat_pos"] = 0
    monkeypatch.setattr(mock_rpc_device, "status", status)

    await init_integration(hass, 3)

    assert (state := hass.states.get(entity_id))
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 0

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-cover:0"

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_TILT_POSITION,
        {TargetKey.ENTITY_ID: entity_id, CoverServiceArgument.TILT_POSITION: 50},
        blocking=True,
    )
    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "cover:0", "slat_pos", 50)
    mock_rpc_device.mock_update()

    mock_rpc_device.cover_set_position.assert_called_once_with(0, slat_pos=50)
    assert (state := hass.states.get(entity_id))
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 50

    mock_rpc_device.cover_set_position.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN_TILT,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "cover:0", "slat_pos", 100)
    mock_rpc_device.mock_update()

    mock_rpc_device.cover_set_position.assert_called_once_with(0, slat_pos=100)
    assert (state := hass.states.get(entity_id))
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 100

    mock_rpc_device.cover_set_position.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE_TILT,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP_TILT,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "cover:0", "slat_pos", 10)
    mock_rpc_device.mock_update()

    mock_rpc_device.cover_stop.assert_called_once_with(0)
    assert (state := hass.states.get(entity_id))
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 10


async def test_rpc_cover_position_update(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC update_position while the cover is moving."""
    entity_id = "cover.test_name_test_cover_0"
    await init_integration(hass, 2)

    # Set initial state to closing, position 50 set by update_cover_status mock
    mutate_rpc_device_status(
        monkeypatch, mock_rpc_device, "cover:0", "state", "closing"
    )
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == CoverState.CLOSING
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 50

    # Simulate position updates during closing
    for position in range(40, -1, -10):
        mock_rpc_device.update_cover_status.reset_mock()
        await mock_polling_rpc_update(hass, freezer, RPC_COVER_UPDATE_TIME_SEC)

        mock_rpc_device.update_cover_status.assert_called_once_with(0)
        assert (state := hass.states.get(entity_id))
        assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == position
        assert state.state == CoverState.CLOSING

    # Simulate cover reaching final position
    mock_rpc_device.update_cover_status.reset_mock()
    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "cover:0", "state", "closed")
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0
    assert state.state == CoverState.CLOSED

    # Ensure update_position does not call update_cover_status
    # when the cover is not moving
    await mock_polling_rpc_update(hass, freezer, RPC_COVER_UPDATE_TIME_SEC)
    mock_rpc_device.update_cover_status.assert_not_called()


async def test_rpc_not_initialized_update(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test update not called when device is not initialized."""
    entity_id = "cover.test_name_test_cover_0"
    await init_integration(hass, 2)

    # Set initial state to closing
    mutate_rpc_device_status(
        monkeypatch, mock_rpc_device, "cover:0", "state", "closing"
    )
    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "cover:0", "current_pos", 40)

    # mock device not initialized (e.g. disconnected)
    monkeypatch.setattr(mock_rpc_device, "initialized", False)
    mock_rpc_device.mock_update()

    # wait for update interval to allow update_position to call update_cover_status
    await mock_polling_rpc_update(hass, freezer, RPC_COVER_UPDATE_TIME_SEC)

    mock_rpc_device.update_cover_status.assert_not_called()
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE


async def test_rpc_cover_set_position_and_tilt(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC cover set position and tilt sends a single command."""
    entity_id = "cover.test_name_test_cover_0"

    config = deepcopy(mock_rpc_device.config)
    config["cover:0"]["slat"] = {"enable": True}
    monkeypatch.setattr(mock_rpc_device, "config", config)

    status = deepcopy(mock_rpc_device.status)
    status["cover:0"]["slat_pos"] = 0
    monkeypatch.setattr(mock_rpc_device, "status", status)

    await init_integration(hass, 3)

    await hass.services.async_call(
        DOMAIN,
        ShellyService.SET_COVER_POSITION_AND_TILT,
        {
            TargetKey.ENTITY_ID: entity_id,
            ShellyServiceArgument.POSITION: 100,
            ShellyServiceArgument.TILT_POSITION: 100,
        },
        blocking=True,
    )

    mock_rpc_device.cover_set_position.assert_called_once_with(0, pos=100, slat_pos=100)


async def test_rpc_cover_set_position_and_tilt_not_supported(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
) -> None:
    """Test RPC cover set position and tilt on a cover without tilt."""
    await init_integration(hass, 3)

    with pytest.raises(ServiceNotSupported):
        await hass.services.async_call(
            DOMAIN,
            ShellyService.SET_COVER_POSITION_AND_TILT,
            {
                TargetKey.ENTITY_ID: "cover.test_name_test_cover_0",
                ShellyServiceArgument.POSITION: 100,
                ShellyServiceArgument.TILT_POSITION: 100,
            },
            blocking=True,
        )

    mock_rpc_device.cover_set_position.assert_not_called()
