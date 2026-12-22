"""Tests for the LaMetric button platform."""

import asyncio
from unittest.mock import MagicMock

from demetriek import LaMetricConnectionError, LaMetricError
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
from homeassistant.const import (
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

pytestmark = [
    pytest.mark.usefixtures("init_integration"),
    pytest.mark.freeze_time("2022-09-19 12:07:30"),
]


@pytest.mark.parametrize("init_integration", [Platform.BUTTON], indirect=True)
async def test_button_app_next(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the LaMetric next app button."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)

    entry = entity_registry.async_get("button.frenck_s_lametric_next_app")
    assert entry

    assert entry.device_id
    device_entry = device_registry.async_get(entry.device_id)
    assert device_entry
    assert device_entry.configuration_url == "https://127.0.0.1/"
    assert device_entry.connections == {
        (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:ff"),
        (dr.CONNECTION_BLUETOOTH, "aa:bb:cc:dd:ee:ee"),
    }
    assert device_entry.entry_type is None
    assert device_entry.identifiers == {(DOMAIN, "SA110405124500W00BS9")}
    assert device_entry.manufacturer == "LaMetric Inc."
    assert device_entry.model_id == "LM 37X8"
    assert device_entry.name == "Frenck's LaMetric"
    assert device_entry.sw_version == "2.2.2"
    assert device_entry.serial_number == "SA110405124500W00BS9"
    assert device_entry.hw_version is None

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.frenck_s_lametric_next_app"},
        blocking=True,
    )

    assert len(mock_lametric.app_next.mock_calls) == 1
    mock_lametric.app_next.assert_called_with()

    state = hass.states.get("button.frenck_s_lametric_next_app")
    assert state
    assert state.state == "2022-09-19T12:07:30+00:00"


async def test_button_app_previous(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the LaMetric previous app button."""
    state = hass.states.get("button.frenck_s_lametric_previous_app")
    assert state
    assert state.state == STATE_UNKNOWN

    entry = entity_registry.async_get("button.frenck_s_lametric_previous_app")
    assert entry
    assert entry.unique_id == "SA110405124500W00BS9-app_previous"
    assert entry.entity_category == EntityCategory.CONFIG

    assert entry.device_id
    device_entry = device_registry.async_get(entry.device_id)
    assert device_entry
    assert device_entry.configuration_url == "https://127.0.0.1/"
    assert device_entry.connections == {
        (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:ff"),
        (dr.CONNECTION_BLUETOOTH, "aa:bb:cc:dd:ee:ee"),
    }
    assert device_entry.entry_type is None
    assert device_entry.identifiers == {(DOMAIN, "SA110405124500W00BS9")}
    assert device_entry.manufacturer == "LaMetric Inc."
    assert device_entry.model_id == "LM 37X8"
    assert device_entry.name == "Frenck's LaMetric"
    assert device_entry.sw_version == "2.2.2"
    assert device_entry.hw_version is None

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.frenck_s_lametric_previous_app"},
        blocking=True,
    )

    assert len(mock_lametric.app_previous.mock_calls) == 1
    mock_lametric.app_previous.assert_called_with()

    state = hass.states.get("button.frenck_s_lametric_previous_app")
    assert state
    assert state.state == "2022-09-19T12:07:30+00:00"


async def test_button_dismiss_current_notification(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the LaMetric dismiss current notification button."""
    state = hass.states.get("button.frenck_s_lametric_dismiss_current_notification")
    assert state
    assert state.state == STATE_UNKNOWN

    entry = entity_registry.async_get(
        "button.frenck_s_lametric_dismiss_current_notification"
    )
    assert entry
    assert entry.unique_id == "SA110405124500W00BS9-dismiss_current"
    assert entry.entity_category == EntityCategory.CONFIG

    assert entry.device_id
    device_entry = device_registry.async_get(entry.device_id)
    assert device_entry
    assert device_entry.configuration_url == "https://127.0.0.1/"
    assert device_entry.connections == {
        (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:ff"),
        (dr.CONNECTION_BLUETOOTH, "aa:bb:cc:dd:ee:ee"),
    }
    assert device_entry.entry_type is None
    assert device_entry.identifiers == {(DOMAIN, "SA110405124500W00BS9")}
    assert device_entry.manufacturer == "LaMetric Inc."
    assert device_entry.model_id == "LM 37X8"
    assert device_entry.name == "Frenck's LaMetric"
    assert device_entry.sw_version == "2.2.2"
    assert device_entry.hw_version is None

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.frenck_s_lametric_dismiss_current_notification"},
        blocking=True,
    )

    assert len(mock_lametric.dismiss_current_notification.mock_calls) == 1
    mock_lametric.dismiss_current_notification.assert_called_with()

    state = hass.states.get("button.frenck_s_lametric_dismiss_current_notification")
    assert state
    assert state.state == "2022-09-19T12:07:30+00:00"


async def test_button_dismiss_all_notifications(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the LaMetric dismiss all notifications button."""
    state = hass.states.get("button.frenck_s_lametric_dismiss_all_notifications")
    assert state
    assert state.state == STATE_UNKNOWN

    entry = entity_registry.async_get(
        "button.frenck_s_lametric_dismiss_all_notifications"
    )
    assert entry
    assert entry.unique_id == "SA110405124500W00BS9-dismiss_all"
    assert entry.entity_category == EntityCategory.CONFIG

    assert entry.device_id
    device_entry = device_registry.async_get(entry.device_id)
    assert device_entry
    assert device_entry.configuration_url == "https://127.0.0.1/"
    assert device_entry.connections == {
        (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:ff"),
        (dr.CONNECTION_BLUETOOTH, "aa:bb:cc:dd:ee:ee"),
    }
    assert device_entry.entry_type is None
    assert device_entry.identifiers == {(DOMAIN, "SA110405124500W00BS9")}
    assert device_entry.manufacturer == "LaMetric Inc."
    assert device_entry.model_id == "LM 37X8"
    assert device_entry.name == "Frenck's LaMetric"
    assert device_entry.sw_version == "2.2.2"
    assert device_entry.hw_version is None

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.frenck_s_lametric_dismiss_all_notifications"},
        blocking=True,
    )

    assert len(mock_lametric.dismiss_all_notifications.mock_calls) == 1
    mock_lametric.dismiss_all_notifications.assert_called_with()

    state = hass.states.get("button.frenck_s_lametric_dismiss_all_notifications")
    assert state
    assert state.state == "2022-09-19T12:07:30+00:00"


async def test_button_error(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test error handling of the LaMetric buttons."""
    mock_lametric.app_next.side_effect = LaMetricError

    with pytest.raises(
        HomeAssistantError, match="Invalid response from the LaMetric device"
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.frenck_s_lametric_next_app"},
            blocking=True,
        )

    state = hass.states.get("button.frenck_s_lametric_next_app")
    assert state
    assert state.state == "2022-09-19T12:07:30+00:00"


async def test_button_connection_error(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test connection error handling of the LaMetric buttons."""
    mock_lametric.app_next.side_effect = LaMetricConnectionError

    with pytest.raises(
        HomeAssistantError, match="Error communicating with the LaMetric device"
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.frenck_s_lametric_next_app"},
            blocking=True,
        )

    state = hass.states.get("button.frenck_s_lametric_next_app")
    assert state
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("button", "app"),
    [
        ("button.frenck_s_lametric_next_app", "Weather"),
        # Previous wraps around, from the first app to the last.
        ("button.frenck_s_lametric_previous_app", "Timer"),
    ],
)
async def test_button_app_step_updates_app_select(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
    button: str,
    app: str,
) -> None:
    """Test the next and previous app buttons show the new app right away.

    The device still reports the previous app for a moment after switching,
    and does not say which app it switched to.
    """
    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: button},
        blocking=True,
    )

    state = hass.states.get("select.frenck_s_lametric_app")
    assert state
    assert state.state == app
    assert len(mock_lametric.apps.mock_calls) == 1


async def test_button_app_step_nothing_visible(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test the app select waits for the device when no app was on screen."""
    clock = mock_lametric.apps.return_value["com.lametric.clock"]
    clock.widgets["1_com.lametric.clock"].visible = False

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.frenck_s_lametric_next_app"},
        blocking=True,
    )

    mock_lametric.app_next.assert_called_once_with()
    state = hass.states.get("select.frenck_s_lametric_app")
    assert state
    assert state.state == "unknown"


async def test_button_app_step_poll_during_press(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_lametric: MagicMock,
) -> None:
    """Test a poll that sees the switch during the press is not stepped past."""
    apps = mock_lametric.apps.return_value

    async def app_next() -> None:
        """Switch to the weather, and have a poll see it before answering."""
        apps["com.lametric.clock"].widgets["1_com.lametric.clock"].visible = False
        apps["com.lametric.weather"].widgets["2_com.lametric.weather"].visible = True
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        # Waiting for everything would wait for this press too, so only wait
        # for the poll to show the weather.
        for _ in range(100):
            await asyncio.sleep(0)
            state = hass.states.get("select.frenck_s_lametric_app")
            if state and state.state == "Weather":
                return
        pytest.fail("The poll did not run during the press")

    mock_lametric.app_next.side_effect = app_next

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.frenck_s_lametric_next_app"},
        blocking=True,
    )

    state = hass.states.get("select.frenck_s_lametric_app")
    assert state
    assert state.state == "Weather"
