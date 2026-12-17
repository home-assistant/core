"""Test the pjlink media player platform."""

from datetime import timedelta
import logging
from operator import attrgetter
from typing import Any
from unittest.mock import MagicMock

from aiopjlink2 import (
    PJLinkConnectionClosedError,
    PJLinkMalfunctionError,
    PJLinkNoConnectionError,
    PJLinkNotReadyError,
    PJLinkProjectorError,
    PJLinkProtocolError,
    PJLinkUnexpectedValueError,
    Power,
    Sources,
)
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from homeassistant.components import media_player
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from . import setup_pjlink_entry


async def test_offline_initialization(
    mock_pjlink: MagicMock, hass: HomeAssistant
) -> None:
    """Test initialization of a device that is offline."""

    mock_pjlink.power.get.side_effect = PJLinkNoConnectionError

    await setup_pjlink_entry(hass)

    state = hass.states.get("media_player.test")
    assert state.state == "unavailable"


async def test_not_ready_initialization(
    mock_pjlink: MagicMock, hass: HomeAssistant
) -> None:
    """Test initialization when the projector is not ready."""

    mock_pjlink.power.get.side_effect = PJLinkNotReadyError

    await setup_pjlink_entry(hass)

    state = hass.states.get("media_player.test")
    assert state.state == "off"


async def test_not_ready_recovers_availability(
    mock_pjlink: MagicMock, hass: HomeAssistant
) -> None:
    """Test not-ready response makes an unavailable projector available."""

    mock_pjlink.power.get.return_value = Power.State.ON
    await setup_pjlink_entry(hass)

    mock_pjlink.power.get.side_effect = PJLinkNoConnectionError
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("media_player.test").state == "unavailable"

    mock_pjlink.power.get.side_effect = PJLinkNotReadyError
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("media_player.test").state == "off"


@pytest.mark.parametrize(
    "error",
    [
        PJLinkNoConnectionError,
        PJLinkConnectionClosedError,
        PJLinkProtocolError,
        PJLinkNotReadyError,
        PJLinkMalfunctionError,
        PJLinkUnexpectedValueError,
    ],
)
async def test_source_list_error_does_not_make_projector_unavailable(
    mock_pjlink: MagicMock,
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    error: type[Exception],
) -> None:
    """Test that PJLink errors during initialization do not prevent entity creation."""

    caplog.set_level(
        logging.DEBUG, logger="homeassistant.components.pjlink.media_player"
    )
    mock_pjlink.sources.available.side_effect = error

    await setup_pjlink_entry(hass)

    state = hass.states.get("media_player.test")
    assert state.state == "off"
    mock_pjlink.sources.available.assert_not_awaited()

    mock_pjlink.power.get.return_value = Power.State.ON
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("media_player.test")
    assert state.state == "on"
    mock_pjlink.sources.available.assert_awaited_once()
    assert error.__name__ in caplog.text

    mock_pjlink.sources.available.side_effect = None
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("media_player.test")
    assert state.state == "on"
    assert state.attributes["source_list"] == [
        "DIGITAL 1",
        "DIGITAL 2",
        "VIDEO 1",
    ]


async def test_initialization(mock_pjlink: MagicMock, hass: HomeAssistant) -> None:
    """Test a device that is available."""

    await setup_pjlink_entry(hass)

    state = hass.states.get("media_player.test")
    assert state.state == "off"

    assert "source_list" not in state.attributes
    mock_pjlink.sources.available.assert_not_awaited()
    assert state.attributes["device_class"] == "projector"


@pytest.mark.parametrize(
    ("power_state", "source"),
    [
        pytest.param(Power.State.ON, "DIGITAL 1", id="on"),
        pytest.param(Power.State.WARMING, None, id="warming"),
    ],
)
async def test_on_state_init(
    mock_pjlink: MagicMock,
    hass: HomeAssistant,
    power_state: Power.State,
    source: str | None,
) -> None:
    """Test a device that is available."""

    mock_pjlink.power.get.return_value = power_state

    await setup_pjlink_entry(hass)

    state = hass.states.get("media_player.test")
    assert state.state == "on"

    assert state.attributes.get("source") == source


@pytest.mark.parametrize(
    ("power_state", "expected_mute_status_calls"),
    [
        pytest.param(Power.State.ON, 1, id="on"),
        pytest.param(Power.State.WARMING, 0, id="warming"),
    ],
)
async def test_not_ready_detail_query_keeps_projector_on(
    mock_pjlink: MagicMock,
    hass: HomeAssistant,
    power_state: Power.State,
    expected_mute_status_calls: int,
) -> None:
    """A not-ready detail query does not turn an on or warming projector off."""

    mock_pjlink.power.get.return_value = power_state
    mock_pjlink.mute.status.side_effect = PJLinkNotReadyError

    await setup_pjlink_entry(hass)

    state = hass.states.get("media_player.test")
    assert state.state == "on"
    assert mock_pjlink.mute.status.await_count == expected_mute_status_calls


async def test_update_unavailable(mock_pjlink: MagicMock, hass: HomeAssistant) -> None:
    """Test update to a device that is unavailable."""

    await setup_pjlink_entry(hass)

    state = hass.states.get("media_player.test")
    assert state.state == "off"

    mock_pjlink.power.get.side_effect = PJLinkNoConnectionError
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("media_player.test")
    assert state.state == "unavailable"


@pytest.mark.parametrize(
    "error",
    [
        PJLinkConnectionClosedError,
        PJLinkProtocolError,
        PJLinkMalfunctionError,
        PJLinkUnexpectedValueError,
    ],
)
async def test_update_error_sets_unavailable(
    mock_pjlink: MagicMock,
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    error: type[Exception],
) -> None:
    """Test PJLink errors during updates mark the entity unavailable."""

    caplog.set_level(
        logging.DEBUG, logger="homeassistant.components.pjlink.media_player"
    )
    mock_pjlink.power.get.return_value = Power.State.ON

    await setup_pjlink_entry(hass)
    assert hass.states.get("media_player.test").state == "on"

    mock_pjlink.power.get.side_effect = error
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("media_player.test").state == "unavailable"
    assert error.__name__ in caplog.text


async def test_unavailable_time(mock_pjlink: MagicMock, hass: HomeAssistant) -> None:
    """Test unavailable time projector error."""

    mock_pjlink.power.get.return_value = Power.State.ON

    await setup_pjlink_entry(hass)

    state = hass.states.get("media_player.test")
    assert state.state == "on"
    assert state.attributes["source"] is not None
    assert state.attributes["is_volume_muted"] is not False

    mock_pjlink.power.get.side_effect = PJLinkNotReadyError
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("media_player.test")
    assert state.state == "off"
    assert "source" not in state.attributes
    assert "is_volume_muted" not in state.attributes


async def test_turn_off(mock_pjlink: MagicMock, hass: HomeAssistant) -> None:
    """Test turning off beamer."""

    await setup_pjlink_entry(hass)

    await hass.services.async_call(
        domain=media_player.DOMAIN,
        service="turn_off",
        service_data={ATTR_ENTITY_ID: "media_player.test"},
        blocking=True,
    )

    mock_pjlink.power.turn_off.assert_awaited()


async def test_turn_on(mock_pjlink: MagicMock, hass: HomeAssistant) -> None:
    """Test turning on beamer."""

    await setup_pjlink_entry(hass)

    await hass.services.async_call(
        domain=media_player.DOMAIN,
        service="turn_on",
        service_data={ATTR_ENTITY_ID: "media_player.test"},
        blocking=True,
    )

    mock_pjlink.power.turn_on.assert_awaited()


async def test_mute(mock_pjlink: MagicMock, hass: HomeAssistant) -> None:
    """Test muting beamer."""

    await setup_pjlink_entry(hass)

    await hass.services.async_call(
        domain=media_player.DOMAIN,
        service="volume_mute",
        service_data={ATTR_ENTITY_ID: "media_player.test", "is_volume_muted": True},
        blocking=True,
    )

    mock_pjlink.mute.audio.assert_awaited_with(True)


async def test_unmute(mock_pjlink: MagicMock, hass: HomeAssistant) -> None:
    """Test unmuting beamer."""

    await setup_pjlink_entry(hass)

    await hass.services.async_call(
        domain=media_player.DOMAIN,
        service="volume_mute",
        service_data={ATTR_ENTITY_ID: "media_player.test", "is_volume_muted": False},
        blocking=True,
    )

    mock_pjlink.mute.audio.assert_awaited_with(False)


async def test_select_source(mock_pjlink: MagicMock, hass: HomeAssistant) -> None:
    """Test selecting source."""

    mock_pjlink.power.get.return_value = Power.State.ON

    await setup_pjlink_entry(hass)

    await hass.services.async_call(
        domain=media_player.DOMAIN,
        service="select_source",
        service_data={ATTR_ENTITY_ID: "media_player.test", "source": "VIDEO 1"},
        blocking=True,
    )

    mock_pjlink.sources.set.assert_awaited_with(Sources.Mode.VIDEO, "1")


_ERROR = PJLinkProjectorError("projector error")


@pytest.mark.parametrize(
    ("service", "service_data", "method_name"),
    [
        pytest.param("turn_off", {}, "power.turn_off", id="turn_off"),
        pytest.param("turn_on", {}, "power.turn_on", id="turn_on"),
        pytest.param(
            "volume_mute", {"is_volume_muted": True}, "mute.audio", id="volume_mute"
        ),
        pytest.param(
            "select_source", {"source": "VIDEO 1"}, "sources.set", id="select_source"
        ),
    ],
)
async def test_service_command_error_is_home_assistant_error(
    mock_pjlink: MagicMock,
    hass: HomeAssistant,
    service: str,
    service_data: dict[str, Any],
    method_name: str,
) -> None:
    """Projector failures during a service command surface as HomeAssistantError."""

    attrgetter(method_name)(mock_pjlink).side_effect = _ERROR
    mock_pjlink.power.get.return_value = Power.State.ON

    await setup_pjlink_entry(hass)

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            media_player.DOMAIN,
            service,
            {ATTR_ENTITY_ID: "media_player.test", **service_data},
            blocking=True,
        )


async def test_service_error_when_projector_unreachable_is_home_assistant_error(
    mock_pjlink: MagicMock,
    hass: HomeAssistant,
) -> None:
    """A command on an unreachable projector surfaces as HomeAssistantError."""

    await setup_pjlink_entry(hass)

    mock_pjlink.power.turn_off.side_effect = PJLinkNoConnectionError

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            media_player.DOMAIN,
            "turn_off",
            {ATTR_ENTITY_ID: "media_player.test"},
            blocking=True,
        )
