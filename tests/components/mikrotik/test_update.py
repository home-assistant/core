"""Tests for the Mikrotik update platform."""

from asyncio import timeout
from collections.abc import AsyncIterator
from contextlib import AbstractContextManager, asynccontextmanager, nullcontext
from copy import deepcopy
from typing import Any
from unittest.mock import MagicMock, call, patch

from librouteros.exceptions import ConnectionClosed, LibRouterosError
import pytest
from pytest_homeassistant.common import snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.update import DOMAIN as UPDATE_DOMAIN, UpdateService
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import UpdateFailed

from . import setup_mikrotik_entry
from .const import (
    ROUTERBOARD_DATA,
    TEST_FIRMWARE,
    TEST_INSTALLED_VERSION,
    TEST_LATEST_VERSION,
    UPDATE_DATA,
)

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
    ("setup_kwargs", "entity_id", "expected_commands"),
    [
        pytest.param(
            UPDATE_DATA[0],
            FW_UPDATE_ENTITY_ID,
            ["/system/package/update/install"],
            id="firmware",
        ),
        pytest.param(
            ROUTERBOARD_DATA[0],
            ROUTERBOARD_UPDATE_ENTITY_ID,
            ["/system/routerboard/upgrade", "/system/reboot"],
            id="routerboard",
        ),
    ],
)
async def test_update_install(
    hass: HomeAssistant,
    mock_api: MagicMock,
    setup_kwargs: dict[str, Any],
    entity_id: str,
    expected_commands: list[str],
) -> None:
    """Test installing a Mikrotik firmware update."""
    await setup_mikrotik_entry(hass, **setup_kwargs)
    mock_api.reset_mock()

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert mock_api.call_args_list == [call(command) for command in expected_commands]


async def test_routerboard_upgrade_failure_does_not_reboot(
    hass: HomeAssistant, mock_api: MagicMock
) -> None:
    """Test a failed RouterBOARD upgrade does not reboot the router."""
    await setup_mikrotik_entry(hass, **ROUTERBOARD_DATA[0])
    mock_api.reset_mock()
    mock_api.side_effect = LibRouterosError("upgrade failed")

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: ROUTERBOARD_UPDATE_ENTITY_ID},
            blocking=True,
        )

    assert mock_api.call_args_list == [call("/system/routerboard/upgrade")]


@pytest.mark.parametrize(
    ("firmware", "connect_error", "expected_state", "expectation"),
    [
        pytest.param(
            TEST_LATEST_VERSION, None, STATE_OFF, nullcontext(), id="confirmed"
        ),
        pytest.param(
            TEST_FIRMWARE,
            None,
            STATE_ON,
            pytest.raises(UpdateFailed),
            id="unchanged",
        ),
        pytest.param(
            TEST_FIRMWARE,
            OSError("offline"),
            STATE_UNAVAILABLE,
            pytest.raises(UpdateFailed),
            id="offline",
        ),
    ],
)
async def test_routerboard_reboot_disconnect_is_not_retried(
    hass: HomeAssistant,
    mock_api: MagicMock,
    firmware: str,
    connect_error: OSError | None,
    expected_state: str,
    expectation: AbstractContextManager,
) -> None:
    """Test a disconnected reboot is confirmed without sending it twice."""
    entry = await setup_mikrotik_entry(hass, **ROUTERBOARD_DATA[0])
    mock_api.reset_mock()
    mock_api.side_effect = [[], ConnectionClosed()]

    routerboard_data = deepcopy(ROUTERBOARD_DATA[0])
    routerboard_data["current-firmware"] = firmware
    new_api = MagicMock(
        side_effect=lambda cmd, **params: (
            [routerboard_data] if cmd == "/system/routerboard/getall" else []
        )
    )

    @asynccontextmanager
    async def confirm_timeout(seconds: float) -> AsyncIterator[None]:
        assert seconds == 180
        await entry.runtime_data.async_refresh()
        async with timeout(0):
            yield

    with (
        patch(
            "librouteros.connect",
            return_value=new_api,
            side_effect=connect_error,
        ) as reconnect,
        patch(
            "homeassistant.components.mikrotik.update.timeout",
            side_effect=confirm_timeout,
        ),
        expectation,
    ):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: ROUTERBOARD_UPDATE_ENTITY_ID},
            blocking=True,
        )

    assert mock_api.call_args_list == [
        call("/system/routerboard/upgrade"),
        call("/system/reboot"),
    ]
    mock_api.close.assert_called_once()
    reconnect.assert_called_once()
    assert call("/system/reboot") not in new_api.call_args_list
    assert (state := hass.states.get(ROUTERBOARD_UPDATE_ENTITY_ID))
    assert state.state == expected_state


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
