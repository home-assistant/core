"""Tests for the LaMetric select platform."""

import asyncio
from dataclasses import replace
from datetime import time
from typing import Any
from unittest.mock import MagicMock, call

from demetriek import (
    BrightnessMode,
    LaMetricConnectionError,
    LaMetricError,
    ScreensaverMode,
    Widget,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.lametric.const import DOMAIN, SCAN_INTERVAL
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectEntityCapabilityAttribute,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.components.time import (
    DOMAIN as TIME_DOMAIN,
    TimeService,
    TimeServiceArgument,
)
from homeassistant.const import STATE_UNAVAILABLE, EntityCategory, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er

pytestmark = pytest.mark.usefixtures("init_integration")


@pytest.mark.parametrize("init_integration", [Platform.SELECT], indirect=True)
async def test_brightness_mode(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the LaMetric brightness mode controls."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)

    entry = entity_registry.async_get("select.frenck_s_lametric_brightness_mode")
    assert entry
    assert entry.device_id

    device = device_registry.async_get(entry.device_id)
    assert device
    assert device.configuration_url == "https://127.0.0.1/"
    assert device.connections == {
        (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:ff"),
        (dr.CONNECTION_BLUETOOTH, "aa:bb:cc:dd:ee:ee"),
    }
    assert device.entry_type is None
    assert device.hw_version is None
    assert device.identifiers == {(DOMAIN, "SA110405124500W00BS9")}
    assert device.manufacturer == "LaMetric Inc."
    assert device.name == "Frenck's LaMetric"
    assert device.serial_number == "SA110405124500W00BS9"
    assert device.sw_version == "2.2.2"

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: "select.frenck_s_lametric_brightness_mode",
            SelectServiceArgument.OPTION: "manual",
        },
        blocking=True,
    )

    assert len(mock_lametric.display.mock_calls) == 1
    mock_lametric.display.assert_called_once_with(brightness_mode=BrightnessMode.MANUAL)


async def test_select_error(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test error handling of the LaMetric selects."""
    mock_lametric.display.side_effect = LaMetricError

    state = hass.states.get("select.frenck_s_lametric_brightness_mode")
    assert state
    assert state.state == BrightnessMode.AUTO

    with pytest.raises(
        HomeAssistantError, match="Invalid response from the LaMetric device"
    ):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: "select.frenck_s_lametric_brightness_mode",
                SelectServiceArgument.OPTION: "manual",
            },
            blocking=True,
        )

    state = hass.states.get("select.frenck_s_lametric_brightness_mode")
    assert state
    assert state.state == BrightnessMode.AUTO


async def test_select_connection_error(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test connection error handling of the LaMetric selects."""
    mock_lametric.display.side_effect = LaMetricConnectionError

    state = hass.states.get("select.frenck_s_lametric_brightness_mode")
    assert state
    assert state.state == BrightnessMode.AUTO

    with pytest.raises(
        HomeAssistantError, match="Error communicating with the LaMetric device"
    ):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: "select.frenck_s_lametric_brightness_mode",
                SelectServiceArgument.OPTION: "manual",
            },
            blocking=True,
        )

    state = hass.states.get("select.frenck_s_lametric_brightness_mode")
    assert state
    assert state.state == STATE_UNAVAILABLE


ENTITY_SCREENSAVER_MODE = "select.frenck_s_lametric_screensaver_mode"


async def test_screensaver_mode(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the screensaver mode select offers the modes the device reports."""
    state = hass.states.get(ENTITY_SCREENSAVER_MODE)
    assert state
    assert state.state == "time_based"
    assert state.attributes.get(SelectEntityCapabilityAttribute.OPTIONS) == [
        "time_based",
        "when_dark",
    ]

    entry = entity_registry.async_get(state.entity_id)
    assert entry
    assert entry.entity_category is EntityCategory.CONFIG
    assert entry.unique_id == "SA110405124500W00BS9-screensaver_mode"


async def test_screensaver_mode_when_dark(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test switching to the when dark screensaver mode."""
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: ENTITY_SCREENSAVER_MODE,
            SelectServiceArgument.OPTION: "when_dark",
        },
        blocking=True,
    )

    mock_lametric.display.assert_called_once_with(
        screensaver_mode=ScreensaverMode.WHEN_DARK, screensaver_mode_enabled=True
    )


async def test_screensaver_mode_then_schedule_change(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test a schedule change right after selecting a mode keeps that mode.

    A refresh requested shortly after the previous one is held back, so the
    select has to use what the device answered.
    """
    display = mock_lametric.device.return_value.display
    assert display.screensaver
    assert display.screensaver.modes
    assert display.screensaver.modes.when_dark
    mock_lametric.display.return_value = replace(
        display,
        screensaver=replace(
            display.screensaver,
            modes=replace(
                display.screensaver.modes,
                time_based=replace(display.screensaver.modes.time_based, enabled=False),
                when_dark=replace(display.screensaver.modes.when_dark, enabled=True),
            ),
        ),
    )

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: ENTITY_SCREENSAVER_MODE,
            SelectServiceArgument.OPTION: "when_dark",
        },
        blocking=True,
    )

    state = hass.states.get(ENTITY_SCREENSAVER_MODE)
    assert state
    assert state.state == "when_dark"

    await hass.services.async_call(
        TIME_DOMAIN,
        TimeService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: "time.frenck_s_lametric_screensaver_start_time",
            TimeServiceArgument.TIME: "20:00:00",
        },
        blocking=True,
    )

    assert mock_lametric.display.call_args == call(
        screensaver_mode=ScreensaverMode.WHEN_DARK, screensaver_mode_enabled=True
    )


async def test_screensaver_mode_time_based(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test switching to the time based mode sends its times along.

    The device only takes the time based mode together with its times.
    """
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: ENTITY_SCREENSAVER_MODE,
            SelectServiceArgument.OPTION: "time_based",
        },
        blocking=True,
    )

    mock_lametric.display.assert_called_once_with(
        screensaver_mode=ScreensaverMode.TIME_BASED,
        screensaver_mode_enabled=True,
        screensaver_start_time=time(0, 0, 39),
        screensaver_end_time=time(6, 30),
    )


async def test_screensaver_mode_time_based_without_times(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_lametric: MagicMock,
) -> None:
    """Test the time based mode needs its times set first."""
    time_based = mock_lametric.device.return_value.display.screensaver.modes.time_based
    time_based.enabled = False
    time_based.start_time = None
    time_based.end_time = None
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_SCREENSAVER_MODE)
    assert state
    assert state.state == "unknown"

    with pytest.raises(ServiceValidationError, match="start and end time first"):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: ENTITY_SCREENSAVER_MODE,
                SelectServiceArgument.OPTION: "time_based",
            },
            blocking=True,
        )

    mock_lametric.display.assert_not_called()


@pytest.mark.parametrize("device_fixture", ["device_sa5"])
async def test_no_screensaver_mode_on_sky(hass: HomeAssistant) -> None:
    """Test the SKY gets no screensaver mode select, even when reporting modes."""
    assert hass.states.get("select.spyfly_s_lametric_sky_brightness_mode")
    assert hass.states.get("select.spyfly_s_lametric_sky_screensaver_mode") is None


ENTITY_APP = "select.frenck_s_lametric_app"


async def test_app_select_option(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test selecting a widget brings it on screen right away.

    The device still reports the previous widget for a moment after
    switching, so the select shows the switch without asking the device again.
    """
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: ENTITY_APP,
            SelectServiceArgument.OPTION: "Radio",
        },
        blocking=True,
    )

    mock_lametric.activate_widget.assert_called_once_with(
        package="com.lametric.radio", widget_id="4_com.lametric.radio"
    )
    state = hass.states.get(ENTITY_APP)
    assert state
    assert state.state == "Radio"
    assert len(mock_lametric.apps.mock_calls) == 1


async def test_app_several_widgets(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_lametric: MagicMock,
) -> None:
    """Test each widget of an app is an option, like a second clock."""
    clock = mock_lametric.apps.return_value["com.lametric.clock"]
    clock.widgets["7_com.lametric.clock"] = Widget(
        index=6, package="com.lametric.clock", visible=False
    )
    # Without a name of its own, a widget goes by the title of its app.
    mock_lametric.apps.return_value["com.lametric.weather"].widgets[
        "2_com.lametric.weather"
    ].settings = {}
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_APP)
    assert state
    assert state.state == "Clock"
    assert state.attributes.get(SelectEntityCapabilityAttribute.OPTIONS) == [
        "Clock",
        "Weather",
        "Message Board",
        "Radio",
        "Stopwatch",
        "Timer",
        "Clock 2",
    ]

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: ENTITY_APP,
            SelectServiceArgument.OPTION: "Clock 2",
        },
        blocking=True,
    )

    mock_lametric.activate_widget.assert_called_once_with(
        package="com.lametric.clock", widget_id="7_com.lametric.clock"
    )
    state = hass.states.get(ENTITY_APP)
    assert state
    assert state.state == "Clock 2"


async def test_app_options(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_lametric: MagicMock,
) -> None:
    """Test widgets sharing a name stay apart, numbered in order."""
    apps = mock_lametric.apps.return_value
    apps["com.lametric.weather"].widgets["2_com.lametric.weather"].settings = {
        "_title": "Clock"
    }
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_APP)
    assert state
    assert state.attributes.get(SelectEntityCapabilityAttribute.OPTIONS) == [
        "Clock",
        "Clock 2",
        "Message Board",
        "Radio",
        "Stopwatch",
        "Timer",
    ]


async def test_app_options_name_taken(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_lametric: MagicMock,
) -> None:
    """Test a numbered name another widget already has is skipped.

    With widgets named Clock, Clock 2 and Clock, the last one becomes Clock 3,
    instead of taking the place of the widget named Clock 2.
    """
    apps = mock_lametric.apps.return_value
    apps["com.lametric.weather"].widgets["2_com.lametric.weather"].settings = {
        "_title": "Clock 2"
    }
    apps["com.lametric.custommessage"].widgets[
        "3_com.lametric.custommessage"
    ].settings = {"_title": "Clock"}
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_APP)
    assert state
    assert state.attributes.get(SelectEntityCapabilityAttribute.OPTIONS) == [
        "Clock",
        "Clock 2",
        "Clock 3",
        "Radio",
        "Stopwatch",
        "Timer",
    ]

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: ENTITY_APP,
            SelectServiceArgument.OPTION: "Clock 2",
        },
        blocking=True,
    )

    mock_lametric.activate_widget.assert_called_once_with(
        package="com.lametric.weather", widget_id="2_com.lametric.weather"
    )
    state = hass.states.get(ENTITY_APP)
    assert state
    assert state.state == "Clock 2"


async def test_app_nothing_visible(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_lametric: MagicMock,
) -> None:
    """Test the app select is unknown when no app reports a visible widget."""
    clock = mock_lametric.apps.return_value["com.lametric.clock"]
    clock.widgets["1_com.lametric.clock"].visible = False
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_APP)
    assert state
    assert state.state == "unknown"


async def test_app_select_option_error(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test an error from the device while switching apps."""
    mock_lametric.activate_widget.side_effect = LaMetricError

    with pytest.raises(
        HomeAssistantError, match="Invalid response from the LaMetric device"
    ):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: ENTITY_APP,
                SelectServiceArgument.OPTION: "Radio",
            },
            blocking=True,
        )

    state = hass.states.get(ENTITY_APP)
    assert state
    assert state.state == "Clock"


@pytest.mark.parametrize("device_fixture", ["device_sa5"])
async def test_no_app_on_sky(hass: HomeAssistant, mock_lametric: MagicMock) -> None:
    """Test the SKY gets no app select, and its apps are not fetched."""
    assert hass.states.get("select.spyfly_s_lametric_sky_brightness_mode")
    assert hass.states.get("select.spyfly_s_lametric_sky_app") is None
    mock_lametric.apps.assert_not_called()


async def test_app_widget_names(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_lametric: MagicMock,
) -> None:
    """Test widgets go by the name the user gave them."""
    clock = mock_lametric.apps.return_value["com.lametric.clock"]
    clock.widgets["b2923b011e244a77b16a1fc1b721f0de"] = Widget(
        index=6,
        package="com.lametric.clock",
        settings={"_title": "An other Clock"},
        visible=False,
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_APP)
    assert state
    assert state.attributes.get(SelectEntityCapabilityAttribute.OPTIONS)[-1] == (
        "An other Clock"
    )


async def test_app_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_lametric: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test only the app select goes unavailable when the apps cannot be fetched."""
    mock_lametric.apps.side_effect = LaMetricConnectionError("Timeout")
    for _ in range(2):
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    state = hass.states.get(ENTITY_APP)
    assert state
    assert state.state == STATE_UNAVAILABLE
    state = hass.states.get("select.frenck_s_lametric_brightness_mode")
    assert state
    assert state.state == BrightnessMode.AUTO
    # Logged once, not on every poll.
    assert caplog.text.count("apps of the LaMetric device are unavailable") == 1

    mock_lametric.apps.side_effect = None
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_APP)
    assert state
    assert state.state == "Clock"
    assert "apps of the LaMetric device are available again" in caplog.text


async def test_app_changes_one_at_a_time(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test selecting an app waits for a next app press that is still running.

    Otherwise the press, answering last, would show its app over the selected one.
    """
    pressed = asyncio.Event()
    answer = asyncio.Event()

    async def app_next() -> None:
        """Answer only when told to."""
        pressed.set()
        await answer.wait()

    mock_lametric.app_next.side_effect = app_next

    press = hass.async_create_task(
        hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.frenck_s_lametric_next_app"},
            blocking=True,
        )
    )
    await pressed.wait()
    select = hass.async_create_task(
        hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: ENTITY_APP,
                SelectServiceArgument.OPTION: "Radio",
            },
            blocking=True,
        )
    )
    for _ in range(10):
        await asyncio.sleep(0)
    mock_lametric.activate_widget.assert_not_called()

    answer.set()
    await press
    await select

    mock_lametric.activate_widget.assert_called_once_with(
        package="com.lametric.radio", widget_id="4_com.lametric.radio"
    )
    state = hass.states.get(ENTITY_APP)
    assert state
    assert state.state == "Radio"


async def test_app_poll_from_before_select(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_lametric: MagicMock,
) -> None:
    """Test a poll that read the apps before selecting one does not undo it."""
    apps = mock_lametric.apps.return_value
    polling = asyncio.Event()
    answer = asyncio.Event()

    async def slow_apps() -> dict[str, Any]:
        """Read the apps right away, but answer only when told to."""
        polling.set()
        await answer.wait()
        return apps

    mock_lametric.apps.side_effect = slow_apps
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await polling.wait()

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: ENTITY_APP,
            SelectServiceArgument.OPTION: "Radio",
        },
        blocking=True,
    )

    # The poll answers last, with the clock still on screen.
    answer.set()
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_APP)
    assert state
    assert state.state == "Radio"


async def test_app_unavailable_until_fresh_apps(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_lametric: MagicMock,
) -> None:
    """Test the app select stays unavailable when a press overtakes the first poll.

    That poll read the apps before the press, so it cannot tell whether the
    apps from before they became unavailable are still right.
    """
    mock_lametric.apps.side_effect = LaMetricConnectionError
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_APP)
    assert state
    assert state.state == STATE_UNAVAILABLE

    apps = mock_lametric.apps.return_value
    polling = asyncio.Event()
    answer = asyncio.Event()

    async def slow_apps() -> dict[str, Any]:
        """Read the apps right away, but answer only when told to."""
        polling.set()
        await answer.wait()
        return apps

    mock_lametric.apps.side_effect = slow_apps
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await polling.wait()

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.frenck_s_lametric_next_app"},
        blocking=True,
    )
    answer.set()
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_APP)
    assert state
    assert state.state == STATE_UNAVAILABLE

    # The next poll is not overtaken, and brings the select back.
    mock_lametric.apps.side_effect = None
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_APP)
    assert state
    assert state.state == "Clock"
