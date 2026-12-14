"""Tests for the Slide Local cover platform."""

import asyncio
from datetime import timedelta
import logging
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
from goslideapi.goslideapi import ClientConnectionError, ClientTimeoutError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverService,
    CoverServiceArgument,
    CoverState,
)
from homeassistant.components.slide_local.const import CONF_INVERT_POSITION
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import UpdateFailed

from . import get_data, setup_platform
from .const import HOST

ENTITY_ID = "cover.slide_bedroom"


async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    await setup_platform(hass, mock_config_entry, [Platform.COVER])

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_connection_error(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test connection error."""
    await setup_platform(hass, mock_config_entry, [Platform.COVER])

    assert hass.states.get(ENTITY_ID).state == CoverState.OPEN

    mock_slide_api.slide_info.side_effect = [ClientConnectionError, get_data()]

    freezer.tick(delta=timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    freezer.tick(delta=timedelta(minutes=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == CoverState.OPEN


@pytest.mark.parametrize("exception", [ClientConnectionError, ClientTimeoutError])
async def test_unreachable_logging(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    exception: type[Exception],
) -> None:
    """Test an unreachable device is logged once at info and once on recovery."""
    await setup_platform(hass, mock_config_entry, [Platform.COVER])
    caplog.set_level(logging.INFO, logger="homeassistant.components.slide_local")
    mock_slide_api.slide_info.side_effect = exception

    with pytest.raises(UpdateFailed):
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    mock_slide_api.slide_open.assert_not_called()
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    freezer.tick(delta=timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    mock_slide_api.slide_info.side_effect = None
    mock_slide_api.slide_info.return_value = get_data()
    freezer.tick(delta=timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == CoverState.OPEN

    assert [
        (record.levelno, record.message)
        for record in caplog.records
        if record.name == "homeassistant.components.slide_local.coordinator"
        and record.levelno >= logging.INFO
    ] == [
        (logging.INFO, "Slide is unavailable: Error while updating data from the API"),
        (logging.INFO, "Fetching Slide data recovered"),
    ]


async def test_action_connection_recovers_on_immediate_refresh(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a transient action failure does not mark a reachable Slide unavailable."""
    await setup_platform(hass, mock_config_entry, [Platform.COVER])
    mock_slide_api.slide_info.side_effect = [ClientConnectionError, get_data()]

    with pytest.raises(UpdateFailed):
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )

    mock_slide_api.slide_open.assert_not_called()
    assert hass.states.get(ENTITY_ID).state == CoverState.OPEN


async def test_overlapping_actions_do_not_refresh_already_unavailable_device(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test overlapping failed actions only refresh until the device is unavailable."""
    await setup_platform(hass, mock_config_entry, [Platform.COVER])
    mock_slide_api.slide_info.reset_mock()
    first_started = asyncio.Event()
    second_started = asyncio.Event()
    release_first = asyncio.Event()
    release_second = asyncio.Event()

    async def fail_first() -> None:
        first_started.set()
        await release_first.wait()
        raise ClientConnectionError

    async def fail_second() -> None:
        second_started.set()
        await release_second.wait()
        raise ClientConnectionError

    async def fail_refresh() -> None:
        raise ClientConnectionError

    responses = iter((fail_first, fail_second, fail_refresh, fail_refresh))

    async def slide_info(host: str) -> None:
        await next(responses)()

    mock_slide_api.slide_info.side_effect = slide_info
    first = asyncio.create_task(
        hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    )
    await first_started.wait()
    second = asyncio.create_task(
        hass.services.async_call(
            COVER_DOMAIN,
            CoverService.CLOSE,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    )
    await second_started.wait()

    release_first.set()
    with pytest.raises(UpdateFailed):
        await first
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    release_second.set()
    with pytest.raises(UpdateFailed):
        await second

    assert mock_slide_api.slide_info.await_count == 3
    mock_slide_api.slide_open.assert_not_called()
    mock_slide_api.slide_close.assert_not_called()


async def test_mac_mismatch(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a MAC mismatch makes the cover unavailable."""
    await setup_platform(hass, mock_config_entry, [Platform.COVER])

    mock_slide_api.slide_info.return_value = {
        **get_data(),
        "mac": "112233445566",
    }

    freezer.tick(delta=timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    assert (
        "The device at 127.0.0.2 returned MAC address 11:22:33:44:55:66, "
        "but the configured MAC address is 12:34:56:78:90:ab."
    ) in caplog.text

    mock_slide_api.slide_info.return_value = get_data()
    freezer.tick(delta=timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == CoverState.OPEN


async def test_command_mac_mismatch(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a command is not sent if the MAC at the host does not match."""
    await setup_platform(hass, mock_config_entry, [Platform.COVER])

    mock_slide_api.slide_info.return_value = {
        **get_data(),
        "mac": "112233445566",
    }

    with pytest.raises(UpdateFailed) as exc_info:
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )

    assert str(exc_info.value) == (
        "The device at 127.0.0.2 returned MAC address 11:22:33:44:55:66, "
        "but the configured MAC address is 12:34:56:78:90:ab. "
        "Waiting for the configured device to be discovered at a new address"
    )
    mock_slide_api.slide_open.assert_not_called()
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


async def test_command_without_device_data(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test missing data is not reported as a MAC mismatch."""
    await setup_platform(hass, mock_config_entry, [Platform.COVER])
    mock_slide_api.slide_info.return_value = None

    with pytest.raises(UpdateFailed) as exc_info:
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )

    assert exc_info.value.translation_key == "update_error"
    mock_slide_api.slide_open.assert_not_called()
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


async def test_state_change(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test state changes."""
    await setup_platform(hass, mock_config_entry, [Platform.COVER])

    mock_slide_api.slide_info.return_value = {
        **get_data(),
        "pos": 0.0,
    }

    freezer.tick(delta=timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == CoverState.OPEN

    mock_slide_api.slide_info.return_value = {**get_data(), "pos": 0.4}

    freezer.tick(delta=timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == CoverState.CLOSING

    mock_slide_api.slide_info.return_value = {**get_data(), "pos": 1.0}

    freezer.tick(delta=timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == CoverState.CLOSED

    mock_slide_api.slide_info.return_value = {**get_data(), "pos": 0.8}

    freezer.tick(delta=timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == CoverState.OPENING


async def test_open_cover(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test open cover."""
    await setup_platform(hass, mock_config_entry, [Platform.COVER])

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
        },
        blocking=True,
    )
    mock_slide_api.slide_open.assert_called_once()
    assert hass.states.get(ENTITY_ID).state == CoverState.OPENING


async def test_close_cover(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test close cover."""
    await setup_platform(hass, mock_config_entry, [Platform.COVER])

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
        },
        blocking=True,
    )
    mock_slide_api.slide_close.assert_called_once()
    assert hass.states.get(ENTITY_ID).state == CoverState.CLOSING


@pytest.mark.parametrize(
    ("service", "api_method", "data"),
    [
        pytest.param(CoverService.OPEN, "slide_open", {}, id="open"),
        pytest.param(CoverService.CLOSE, "slide_close", {}, id="close"),
        pytest.param(
            CoverService.SET_POSITION,
            "slide_set_position",
            {CoverServiceArgument.POSITION: 0},
            id="set_position",
        ),
    ],
)
async def test_command_failure_keeps_state(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    api_method: str,
    data: dict[str, int],
) -> None:
    """Test a failed command does not change the cover state."""
    await setup_platform(hass, mock_config_entry, [Platform.COVER])
    getattr(mock_slide_api, api_method).side_effect = ClientConnectionError

    with pytest.raises(ClientConnectionError):
        await hass.services.async_call(
            COVER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: ENTITY_ID, **data},
            blocking=True,
        )

    assert hass.states.get(ENTITY_ID).state == CoverState.OPEN
    assert mock_config_entry.runtime_data.data["state"] == CoverState.OPEN


async def test_stop_cover(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test stop cover."""
    await setup_platform(hass, mock_config_entry, [Platform.COVER])

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
        },
        blocking=True,
    )
    mock_slide_api.slide_stop.assert_called_once()


async def test_set_position(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test set cover position."""

    await setup_platform(hass, mock_config_entry, [Platform.COVER])

    mock_slide_api.slide_info.return_value = {**get_data(), "pos": 0.0}

    freezer.tick(delta=timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            CoverServiceArgument.POSITION: 1.0,
        },
        blocking=True,
    )
    assert hass.states.get(ENTITY_ID).state == CoverState.CLOSING

    mock_slide_api.slide_info.return_value = {**get_data(), "pos": 1.0}

    freezer.tick(delta=timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == CoverState.CLOSED

    freezer.tick(delta=timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            CoverServiceArgument.POSITION: 0.0,
        },
        blocking=True,
    )

    mock_slide_api.slide_info.return_value = {**get_data(), "pos": 0.0}

    freezer.tick(delta=timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == CoverState.OPEN

    assert len(mock_slide_api.slide_set_position.mock_calls) == 2


@pytest.mark.parametrize(
    ("invert", "device_pos", "position", "expected_state"),
    [
        pytest.param(False, 0.3, 20, CoverState.CLOSING, id="closing"),
        pytest.param(False, 0.3, 80, CoverState.OPENING, id="opening"),
        pytest.param(False, 0.3, 70, CoverState.OPEN, id="unchanged"),
        pytest.param(True, 0.3, 20, CoverState.CLOSING, id="closing_inverted"),
        pytest.param(True, 0.3, 80, CoverState.OPENING, id="opening_inverted"),
        pytest.param(True, 0.3, 30, CoverState.OPEN, id="unchanged_inverted"),
        pytest.param(False, 0.05, 100, CoverState.OPEN, id="rounded_open"),
        pytest.param(False, 0.95, 0, CoverState.CLOSED, id="rounded_closed"),
        pytest.param(False, 0.1, 95, CoverState.OPENING, id="near_open"),
        pytest.param(False, 0.9, 5, CoverState.CLOSING, id="near_closed"),
        pytest.param(True, 0.9, 95, CoverState.OPENING, id="near_open_inverted"),
        pytest.param(True, 0.1, 5, CoverState.CLOSING, id="near_closed_inverted"),
    ],
)
async def test_set_position_direction(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    invert: bool,
    device_pos: float,
    position: int,
    expected_state: CoverState,
) -> None:
    """Test set position reports the right direction with and without invert."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_INVERT_POSITION: invert}
    )
    mock_slide_api.slide_info.return_value = {**get_data(), "pos": device_pos}
    await setup_platform(hass, mock_config_entry, [Platform.COVER])

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {TargetKey.ENTITY_ID: ENTITY_ID, CoverServiceArgument.POSITION: position},
        blocking=True,
    )

    target = position / 100
    mock_slide_api.slide_set_position.assert_called_once_with(
        HOST, pytest.approx(target if invert else 1 - target)
    )
    assert hass.states.get(ENTITY_ID).state == expected_state
