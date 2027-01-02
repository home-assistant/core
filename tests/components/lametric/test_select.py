"""Tests for the LaMetric select platform."""

import copy
from dataclasses import replace
from datetime import time
from unittest.mock import MagicMock, call

from demetriek import (
    BrightnessMode,
    LaMetricConnectionError,
    LaMetricError,
    ScreensaverMode,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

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
from homeassistant.const import (
    STATE_UNAVAILABLE,
    EntityCategory,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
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


async def test_app(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the LaMetric app select."""
    state = hass.states.get("select.frenck_s_lametric_app")
    assert state
    assert (
        state.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == "Frenck's LaMetric App"
    )
    # The widgets are listed in their order on the device.
    assert state.attributes.get(SelectEntityCapabilityAttribute.OPTIONS) == [
        "Clock",
        "Weather",
        "Message Board",
        "Radio",
        "Stopwatch",
        "Timer",
    ]
    assert state.state == "Clock"
    entry = entity_registry.async_get(state.entity_id)
    assert entry
    assert entry.device_id
    assert entry.entity_category is None
    assert entry.unique_id == "SA110405124500W00BS9-app"

    # Simulate the device switching to the selected widget. Return a copy so
    # the mutation does not leak into the objects the coordinator caches.
    apps = copy.deepcopy(mock_lametric.apps.return_value)
    for app in apps.values():
        for widget in app.widgets.values():
            widget.visible = False
    weather = next(iter(apps["com.lametric.weather"].widgets.values()))
    weather.visible = True
    mock_lametric.apps.return_value = apps

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: "select.frenck_s_lametric_app",
            SelectServiceArgument.OPTION: "Weather",
        },
        blocking=True,
    )
    mock_lametric.activate_widget.assert_called_once_with(
        package="com.lametric.weather", widget_id="2_com.lametric.weather"
    )
    state = hass.states.get("select.frenck_s_lametric_app")
    assert state
    assert state.state == "Weather"


async def test_app_connection_error(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test connection error handling of the LaMetric app select."""
    mock_lametric.activate_widget.side_effect = LaMetricConnectionError

    state = hass.states.get("select.frenck_s_lametric_app")
    assert state
    assert state.state == "Clock"

    with pytest.raises(
        HomeAssistantError, match="Error communicating with the LaMetric device"
    ):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: "select.frenck_s_lametric_app",
                SelectServiceArgument.OPTION: "Weather",
            },
            blocking=True,
        )

    state = hass.states.get("select.frenck_s_lametric_app")
    assert state
    assert state.state == STATE_UNAVAILABLE
