"""Test the Seafile number platform."""

import dataclasses
from unittest.mock import AsyncMock, patch

from aioseafile import (
    SeafileConnectionError,
    SeafileError,
    SeafileNotFoundError,
    SeafilePermissionError,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.components.seafile.coordinator import UPDATE_INTERVAL
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .conftest import LIBRARY_ID

HISTORY = "select.documents_history"
HISTORY_DAYS = "number.documents_history_days"
AUTO_DELETE_DAYS = "number.documents_auto_delete_days"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_seafile_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all number entities."""
    mock_seafile_client.get_library_history_limit.return_value = 45
    mock_seafile_client.get_library_auto_delete_days.return_value = 60
    with patch("homeassistant.components.seafile.PLATFORMS", [Platform.NUMBER]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    "keep_days",
    [
        pytest.param(-1, id="keep_all"),
        pytest.param(0, id="keep_none"),
    ],
)
async def test_unavailable_without_period(
    hass: HomeAssistant,
    mock_seafile_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    keep_days: int,
) -> None:
    """Test the days are unavailable when the library doesn't keep a period."""
    mock_seafile_client.get_library_history_limit.return_value = keep_days
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(HISTORY_DAYS))
    assert state.state == STATE_UNAVAILABLE


async def test_set_value(
    hass: HomeAssistant,
    mock_seafile_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting the days of history to keep."""
    mock_seafile_client.get_library_history_limit.return_value = 45
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: HISTORY_DAYS,
            NumberServiceArgument.VALUE: 90,
        },
        blocking=True,
    )

    mock_seafile_client.set_library_history_limit.assert_awaited_once_with(
        LIBRARY_ID, 90
    )
    assert (state := hass.states.get(HISTORY_DAYS))
    assert state.state == "90"


async def test_set_value_error(
    hass: HomeAssistant,
    mock_seafile_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a failed change is raised as a translated error."""
    mock_seafile_client.get_library_history_limit.return_value = 45
    await setup_integration(hass, mock_config_entry)
    mock_seafile_client.set_library_history_limit.side_effect = SeafileConnectionError

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: HISTORY_DAYS,
                NumberServiceArgument.VALUE: 90,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "api_error"
    assert (state := hass.states.get(HISTORY_DAYS))
    assert state.state == "45"


@pytest.mark.parametrize(
    ("keep_days", "option", "days_state"),
    [
        pytest.param(-1, "limited", "30", id="to_limited"),
        pytest.param(45, "keep_all", STATE_UNAVAILABLE, id="to_keep_all"),
    ],
)
async def test_follows_history_select(
    hass: HomeAssistant,
    mock_seafile_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    keep_days: int,
    option: str,
    days_state: str,
) -> None:
    """Test the days update right away when the history mode changes."""
    mock_seafile_client.get_library_history_limit.return_value = keep_days
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: HISTORY,
            SelectServiceArgument.OPTION: option,
        },
        blocking=True,
    )

    assert (state := hass.states.get(HISTORY_DAYS))
    assert state.state == days_state


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_no_number_for_shared_library(
    hass: HomeAssistant,
    mock_seafile_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a library shared with the account without admin rights has no days."""
    mock_seafile_client.get_libraries.return_value = [
        dataclasses.replace(library, type="srepo", permission="rw")
        for library in mock_seafile_client.get_libraries.return_value
    ]
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(HISTORY_DAYS) is None
    assert hass.states.get(AUTO_DELETE_DAYS) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_number_added_when_shared_as_admin(
    hass: HomeAssistant,
    mock_seafile_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the days are added once the library is shared with the account as admin."""
    mock_seafile_client.get_library_history_limit.return_value = 45
    libraries = mock_seafile_client.get_libraries.return_value
    mock_seafile_client.get_libraries.return_value = [
        dataclasses.replace(library, type="srepo", permission="rw")
        for library in libraries
    ]
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(HISTORY_DAYS) is None
    assert hass.states.get(AUTO_DELETE_DAYS) is None

    mock_seafile_client.get_libraries.return_value = [
        dataclasses.replace(library, type="srepo", permission="admin")
        for library in libraries
    ]
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(HISTORY_DAYS))
    assert state.state == "45"
    assert (state := hass.states.get(AUTO_DELETE_DAYS))
    assert state.state == "0"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_set_auto_delete_days(
    hass: HomeAssistant,
    mock_seafile_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting after how many days unchanged files are deleted."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: AUTO_DELETE_DAYS,
            NumberServiceArgument.VALUE: 30,
        },
        blocking=True,
    )

    mock_seafile_client.set_library_auto_delete_days.assert_awaited_once_with(
        LIBRARY_ID, 30
    )
    assert (state := hass.states.get(AUTO_DELETE_DAYS))
    assert state.state == "30"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_set_auto_delete_days_error(
    hass: HomeAssistant,
    mock_seafile_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a failed change of the auto-delete days is raised as a translated error."""
    await setup_integration(hass, mock_config_entry)
    mock_seafile_client.set_library_auto_delete_days.side_effect = (
        SeafileConnectionError
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: AUTO_DELETE_DAYS,
                NumberServiceArgument.VALUE: 30,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "api_error"
    assert (state := hass.states.get(AUTO_DELETE_DAYS))
    assert state.state == "0"


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(SeafileNotFoundError("Not found"), id="not_found"),
        pytest.param(SeafilePermissionError("Permission denied"), id="permission"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_no_auto_delete_days_without_setting(
    hass: HomeAssistant,
    mock_seafile_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    error: SeafileError,
) -> None:
    """Test a server without the auto-delete setting keeps the other entities."""
    mock_seafile_client.get_library_history_limit.return_value = 45
    mock_seafile_client.get_library_auto_delete_days.side_effect = error
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(AUTO_DELETE_DAYS) is None
    assert (state := hass.states.get(HISTORY_DAYS))
    assert state.state == "45"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_auto_delete_days_unavailable_when_no_longer_owned(
    hass: HomeAssistant,
    mock_seafile_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the auto-delete days become unavailable when the library is no longer owned."""
    await setup_integration(hass, mock_config_entry)
    assert (state := hass.states.get(AUTO_DELETE_DAYS))
    assert state.state == "0"

    mock_seafile_client.get_libraries.return_value = [
        dataclasses.replace(library, type="srepo", permission="rw")
        for library in mock_seafile_client.get_libraries.return_value
    ]
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(AUTO_DELETE_DAYS))
    assert state.state == STATE_UNAVAILABLE
