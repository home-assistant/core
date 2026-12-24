"""The tests for the Netatmo climate platform."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from pyatmo.room import Room
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.netatmo.coordinator import HOME
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectEntityCapabilityAttribute,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import CONF_WEBHOOK_ID, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .common import (
    HOME_ID,
    fake_post_request,
    selected_platforms,
    simulate_webhook,
    snapshot_platform_entities,
)

SELECT_ENTITY = "select.myhome_schedule"


@contextmanager
def modified_backend(
    hass: HomeAssistant, modify: Callable[[dict[str, Any]], None]
) -> Iterator[None]:
    """Patch the API so the backend responses are modified by `modify`."""

    async def fake_post(*args: Any, **kwargs: Any):
        return await fake_post_request(hass, *args, msg_callback=modify, **kwargs)

    with patch(
        "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
    ) as mock_auth:
        mock_auth.return_value.async_post_request.side_effect = fake_post
        mock_auth.return_value.async_post_api_request.side_effect = fake_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        yield


async def test_entity(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    netatmo_auth: AsyncMock,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entities."""
    await snapshot_platform_entities(
        hass,
        config_entry,
        Platform.SELECT,
        entity_registry,
        snapshot,
    )


async def test_select_schedule_thermostats(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    netatmo_auth: AsyncMock,
) -> None:
    """Test service for selecting Netatmo schedule with thermostats."""
    with selected_platforms(["climate", "select"]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    webhook_id = config_entry.data[CONF_WEBHOOK_ID]

    # The home is in cooling mode, so only cooling schedules are offered
    assert hass.states.get(SELECT_ENTITY).state == "Default"
    assert hass.states.get(SELECT_ENTITY).attributes[
        SelectEntityCapabilityAttribute.OPTIONS
    ] == ["Default"]

    # Fake backend response changing the heating schedule
    response = {
        "event_type": "schedule",
        "schedule_id": "b1b54a2f45795764f59d50d8",
        "previous_schedule_id": "59d32176d183948b05ab4dce",
        "push_type": "home_event_changed",
    }
    await simulate_webhook(hass, webhook_id, response)
    await hass.async_block_till_done()

    assert hass.states.get(SELECT_ENTITY).state == "Default"

    # A heating schedule cannot be selected while cooling
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: SELECT_ENTITY,
                SelectServiceArgument.OPTION: "Winter",
            },
            blocking=True,
        )

    with patch("pyatmo.home.Home.async_switch_schedule") as mock_switch_home_schedule:
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: SELECT_ENTITY,
                SelectServiceArgument.OPTION: "Default",
            },
            blocking=True,
        )
        await hass.async_block_till_done()
        mock_switch_home_schedule.assert_called_once_with(
            schedule_id="591b54a2764ff4d50d8b5795"
        )

    # Fake backend response changing schedule
    response = {
        "event_type": "schedule",
        "schedule_id": "591b54a2764ff4d50d8b5795",
        "previous_schedule_id": "b1b54a2f45795764f59d50d8",
        "push_type": "home_event_changed",
    }
    await simulate_webhook(hass, webhook_id, response)

    assert hass.states.get(SELECT_ENTITY).state == "Default"


async def test_select_schedule_follows_temperature_control_mode(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the offered schedules follow a change of temperature control mode."""
    heating = False

    def set_heating_mode(payload: dict[str, Any]) -> None:
        """Put the home in heating mode with the heating schedule selected."""
        if not heating:
            return
        for home in payload.get("body", {}).get("homes", []):
            if home["id"] != HOME_ID:
                continue
            home["temperature_control_mode"] = "heating"
            for schedule in home["schedules"]:
                schedule["selected"] = schedule["id"] == "b1b54a2f45795764f59d50d8"

    with (
        selected_platforms(["climate", "select"]),
        modified_backend(hass, set_heating_mode),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        assert hass.states.get(SELECT_ENTITY).state == "Default"
        assert hass.states.get(SELECT_ENTITY).attributes[
            SelectEntityCapabilityAttribute.OPTIONS
        ] == ["Default"]

        # The home switches from cooling to heating in the backend
        heating = True
        freezer.tick(timedelta(hours=3))
        for _ in range(5):
            freezer.tick(timedelta(minutes=5))
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(SELECT_ENTITY).state == "Winter"
    assert hass.states.get(SELECT_ENTITY).attributes[
        SelectEntityCapabilityAttribute.OPTIONS
    ] == ["Winter"]

    with patch("pyatmo.home.Home.async_switch_schedule") as mock_switch_home_schedule:
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: SELECT_ENTITY,
                SelectServiceArgument.OPTION: "Winter",
            },
            blocking=True,
        )
        mock_switch_home_schedule.assert_called_once_with(
            schedule_id="b1b54a2f45795764f59d50d8"
        )


async def test_select_schedule_with_name_shared_across_modes(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test selecting a schedule whose name is also used by another mode."""

    def set_heating_mode(payload: dict[str, Any]) -> None:
        """Put the home in heating mode with a heating schedule named Default."""
        for home in payload.get("body", {}).get("homes", []):
            if home["id"] != HOME_ID:
                continue
            home["temperature_control_mode"] = "heating"
            for schedule in home["schedules"]:
                if schedule["id"] == "b1b54a2f45795764f59d50d8":
                    schedule["name"] = "Default"
                    schedule["selected"] = True

    with (
        selected_platforms(["climate", "select"]),
        modified_backend(hass, set_heating_mode),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get(SELECT_ENTITY).attributes[
        SelectEntityCapabilityAttribute.OPTIONS
    ] == ["Default"]

    # The cooling schedule named Default comes first, the heating one must be used
    with patch("pyatmo.home.Home.async_switch_schedule") as mock_switch_home_schedule:
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: SELECT_ENTITY,
                SelectServiceArgument.OPTION: "Default",
            },
            blocking=True,
        )
        mock_switch_home_schedule.assert_called_once_with(
            schedule_id="b1b54a2f45795764f59d50d8"
        )


async def test_select_schedule_webhook_within_control_mode(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test a webhook selecting another schedule of the current mode is applied."""

    def add_cooling_schedule(payload: dict[str, Any]) -> None:
        """Add a second cooling schedule to the home."""
        for home in payload.get("body", {}).get("homes", []):
            if home["id"] != HOME_ID:
                continue
            cooling = next(s for s in home["schedules"] if s["type"] == "cooling")
            home["schedules"].append(
                {
                    **cooling,
                    "id": "c2c54a2f45795764f59d50d8",
                    "name": "Summer",
                    "selected": False,
                }
            )

    with (
        selected_platforms(["climate", "select"]),
        modified_backend(hass, add_cooling_schedule),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    webhook_id = config_entry.data[CONF_WEBHOOK_ID]
    assert hass.states.get(SELECT_ENTITY).state == "Default"
    assert hass.states.get(SELECT_ENTITY).attributes[
        SelectEntityCapabilityAttribute.OPTIONS
    ] == [
        "Default",
        "Summer",
    ]

    response = {
        "event_type": "schedule",
        "schedule_id": "c2c54a2f45795764f59d50d8",
        "previous_schedule_id": "591b54a2764ff4d50d8b5795",
        "push_type": "home_event_changed",
    }
    await simulate_webhook(hass, webhook_id, response)
    await hass.async_block_till_done()

    assert hass.states.get(SELECT_ENTITY).state == "Summer"


async def test_select_schedule_unknown_schedule_id(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    netatmo_auth: AsyncMock,
) -> None:
    """Test webhook with unknown schedule_id is silently ignored."""
    with selected_platforms(["climate", "select"]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    webhook_id = config_entry.data[CONF_WEBHOOK_ID]
    original_state = hass.states.get(SELECT_ENTITY).state

    response = {
        "event_type": "schedule",
        "schedule_id": "unknown000000000000000000",
        "previous_schedule_id": "591b54a2764ff4d50d8b5795",
        "push_type": "home_event_changed",
    }
    await simulate_webhook(hass, webhook_id, response)
    await hass.async_block_till_done()

    assert hass.states.get(SELECT_ENTITY).state == original_state


async def test_select_without_selected_schedule_at_setup(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test the select is created when no schedule is selected for the mode."""

    def unselect_schedules(payload: dict[str, Any]) -> None:
        body = payload.get("body")
        if not isinstance(body, dict):
            return
        for home in body.get("homes", []):
            if home["id"] != HOME_ID:
                continue
            for schedule in home.get("schedules", []):
                schedule.pop("selected", None)

    async def fake_post(*args: Any, **kwargs: Any):
        return await fake_post_request(
            hass, *args, msg_callback=unselect_schedules, **kwargs
        )

    with (
        selected_platforms([Platform.SELECT]),
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
    ):
        mock_auth.return_value.async_post_api_request.side_effect = fake_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get(SELECT_ENTITY)
    assert state.state == STATE_UNKNOWN
    assert state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == ["Default"]


@pytest.mark.usefixtures("netatmo_auth")
async def test_select_survives_selected_schedule_disappearing(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test an update without a selected schedule does not break polling."""
    with selected_platforms([Platform.SELECT]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    data_handler = config_entry.runtime_data
    signal_name = f"{HOME}-{HOME_ID}"

    assert hass.states.get(SELECT_ENTITY).state == "Default"

    # Raising here would abort the update round for every other publisher too
    with patch("pyatmo.home.Home.get_selected_schedule", return_value=None):
        await data_handler.async_fetch_data(signal_name)

    assert hass.states.get(SELECT_ENTITY).state == STATE_UNKNOWN

    await data_handler.async_fetch_data(signal_name)

    assert hass.states.get(SELECT_ENTITY).state == "Default"


class _ClimateLastFeatures(set[str]):
    """Room features iterating with the climate feature last."""

    def __iter__(self) -> Iterator[str]:
        """Iterate over the features with climate last."""
        return iter(
            sorted(super().__iter__(), key=lambda feature: feature == "climate")
        )


class _ClimateLastRoom(Room):
    """Netatmo room iterating over its features with climate last.

    pyatmo keeps the room features in a set, so their iteration order
    changes with the hash seed of the process.
    """

    def evaluate_device_type(self) -> None:
        """Evaluate the device type keeping the features ordered."""
        self.features = _ClimateLastFeatures(self.features)
        super().evaluate_device_type()


async def test_select_created_when_climate_is_not_first_room_feature(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test the schedule select does not depend on the room features order.

    Simulate a home whose only climate room has a Smarther (BNS), which also
    reports humidity, with the climate feature iterated last.
    """

    def keep_only_smarther_climate_room(payload: dict[str, Any]) -> None:
        body = payload.get("body")
        if not isinstance(body, dict):
            return
        for home in body.get("homes", []):
            if home["id"] != HOME_ID:
                continue
            module_types = {module["id"]: module["type"] for module in home["modules"]}
            for room in home["rooms"]:
                room["module_ids"] = [
                    module_id
                    for module_id in room.get("module_ids", [])
                    if module_types[module_id] not in {"NATherm1", "NRV", "OTH", "OTM"}
                ]

    async def fake_post(*args: Any, **kwargs: Any):
        return await fake_post_request(
            hass, *args, msg_callback=keep_only_smarther_climate_room, **kwargs
        )

    with (
        selected_platforms([Platform.SELECT]),
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("pyatmo.home.Room", _ClimateLastRoom),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = fake_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get(SELECT_ENTITY).state == "Default"
