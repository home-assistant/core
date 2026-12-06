"""Tests for the Mikrotik update platform."""

from copy import deepcopy
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, call, patch

from freezegun.api import FrozenDateTimeFactory
from librouteros.exceptions import LibRouterosError
import pytest
from pytest_homeassistant.common import async_fire_time_changed, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.update import DOMAIN as UPDATE_DOMAIN, UpdateService
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import UpdateFailed

from . import create_mock_config_entry, setup_mikrotik_entry
from .const import ROUTERBOARD_DATA, TEST_FIRMWARE, TEST_INSTALLED_VERSION, UPDATE_DATA

FW_UPDATE_ENTITY_ID = "update.mikrotik_routeros"
ROUTERBOARD_UPDATE_ENTITY_ID = "update.mikrotik_routerboard"


@pytest.mark.parametrize(
    "setup_kwargs",
    [
        pytest.param({}, id="no_update"),
        pytest.param(UPDATE_DATA[0], id="firmware_update_available"),
        pytest.param(ROUTERBOARD_DATA[0], id="routerboard_update_available"),
    ],
)
async def test_update_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    setup_kwargs: dict[str, Any],
) -> None:
    """Test Mikrotik update entities are created with expected values."""
    with patch("homeassistant.components.mikrotik.PLATFORMS", [Platform.UPDATE]):
        config_entry = await setup_mikrotik_entry(hass, **setup_kwargs)

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.parametrize(
    ("setup_kwargs", "entity_id", "expected_command"),
    [
        pytest.param(
            UPDATE_DATA[0],
            FW_UPDATE_ENTITY_ID,
            "/system/package/update/install",
            id="firmware",
        ),
        pytest.param(
            ROUTERBOARD_DATA[0],
            ROUTERBOARD_UPDATE_ENTITY_ID,
            "/system/routerboard/upgrade",
            id="routerboard",
        ),
    ],
)
async def test_update_install(
    hass: HomeAssistant,
    mock_api: MagicMock,
    setup_kwargs: dict[str, Any],
    entity_id: str,
    expected_command: str,
) -> None:
    """Test installing a Mikrotik firmware update."""
    await setup_mikrotik_entry(hass, **setup_kwargs)

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    mock_api.assert_called_with(expected_command)


async def test_firmware_update_install_with_backup(
    hass: HomeAssistant, mock_api: MagicMock
) -> None:
    """Test installing a RouterOS firmware update with a backup beforehand."""
    await setup_mikrotik_entry(hass, **UPDATE_DATA[0])

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: FW_UPDATE_ENTITY_ID, "backup": True},
        blocking=True,
    )

    assert mock_api.call_args_list[-2].args == ("/system/backup/save",)
    assert mock_api.call_args_list[-1].args == ("/system/package/update/install",)


@pytest.mark.parametrize(
    ("entity_id", "expected_version"),
    [
        pytest.param(FW_UPDATE_ENTITY_ID, TEST_INSTALLED_VERSION, id="firmware"),
        pytest.param(ROUTERBOARD_UPDATE_ENTITY_ID, TEST_FIRMWARE, id="routerboard"),
    ],
)
async def test_no_update_available(
    hass: HomeAssistant, entity_id: str, expected_version: str
) -> None:
    """Test update entities report no update available by default."""
    update_data = deepcopy(UPDATE_DATA[0])
    update_data.pop("latest-version", None)

    routerboard_data = deepcopy(ROUTERBOARD_DATA[0])
    routerboard_data.pop("upgrade-firmware", None)

    await setup_mikrotik_entry(
        hass,
        update_data=[update_data],
        routerboard_data=[routerboard_data],
    )

    assert (state := hass.states.get(entity_id))
    assert state.attributes["installed_version"] == expected_version
    assert state.attributes["latest_version"] == expected_version
    assert state.state == STATE_OFF


@pytest.mark.parametrize("check_fails", [False, True])
async def test_periodic_routeros_update_check(
    hass: HomeAssistant,
    mock_api: MagicMock,
    freezer: FrozenDateTimeFactory,
    check_fails: bool,
) -> None:
    """Check at setup and every six hours without disrupting normal polling."""
    check_command = "/system/package/update/check-for-updates"
    update_command = "/system/package/update/print"
    checked = False

    def respond(cmd: str, **params: Any) -> list[dict[str, Any]]:
        nonlocal checked
        if cmd == check_command:
            if check_fails:
                raise LibRouterosError("permission denied")
            checked = True
        if cmd == update_command:
            data = deepcopy(UPDATE_DATA[0])
            if not checked:
                data.pop("latest-version", None)
            return [data]
        if cmd == "/system/identity/getall":
            return [{"name": "Mikrotik"}]
        if cmd == "/system/routerboard/getall":
            return ROUTERBOARD_DATA
        return []

    mock_api.side_effect = respond
    entry = create_mock_config_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    expected_call = call(check_command, once="")
    assert mock_api.call_args_list.count(expected_call) == 1
    assert entry.runtime_data.last_update_success
    assert hass.states.get(FW_UPDATE_ENTITY_ID).state == (
        STATE_OFF if check_fails else STATE_ON
    )

    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_api.call_args_list.count(expected_call) == 1

    freezer.tick(timedelta(hours=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_api.call_args_list.count(expected_call) == 2
    assert entry.runtime_data.last_update_success
    assert call("/system/package/update/install") not in mock_api.call_args_list


async def test_routeros_update_check_polling_disabled(
    hass: HomeAssistant, mock_api: MagicMock
) -> None:
    """Do not initiate update checks when automatic polling is disabled."""
    entry = create_mock_config_entry()
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, pref_disable_polling=True)
    mock_api.side_effect = lambda cmd, **params: (
        [{"name": "Mikrotik"}] if cmd == "/system/identity/getall" else []
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.last_update_success
    assert call("/system/package/update/check-for-updates", once="") not in (
        mock_api.call_args_list
    )


async def test_routeros_update_check_connection_error(
    hass: HomeAssistant, mock_api: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Preserve normal coordinator failure handling if the router disconnects."""
    entry = await setup_mikrotik_entry(hass)

    def respond(cmd: str, **params: Any) -> list[dict[str, Any]]:
        if cmd == "/system/package/update/check-for-updates":
            raise OSError("connection lost")
        return []

    mock_api.side_effect = respond
    freezer.tick(timedelta(hours=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert not entry.runtime_data.last_update_success
    assert isinstance(entry.runtime_data.last_exception, UpdateFailed)
