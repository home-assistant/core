"""Tests for the Mikrotik update platform."""

from asyncio import CancelledError, Event, sleep, wait_for
from copy import deepcopy
from datetime import timedelta
from threading import Event as ThreadEvent
from typing import Any
from unittest.mock import MagicMock, call, patch

from freezegun.api import FrozenDateTimeFactory
from librouteros.exceptions import ConnectionClosed, LibRouterosError
import pytest
from pytest_homeassistant.common import async_fire_time_changed, snapshot_platform
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.update import DOMAIN as UPDATE_DOMAIN, UpdateService
from homeassistant.config_entries import ConfigEntryState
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
from homeassistant.util import dt as dt_util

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


@pytest.mark.parametrize("disable_polling", [False, True])
@pytest.mark.parametrize(
    ("firmware", "connect_error", "expected_state"),
    [
        pytest.param(TEST_LATEST_VERSION, None, STATE_OFF, id="confirmed"),
        pytest.param(
            TEST_FIRMWARE,
            None,
            STATE_ON,
            id="unchanged",
        ),
        pytest.param(
            TEST_FIRMWARE,
            OSError("offline"),
            STATE_UNAVAILABLE,
            id="offline",
        ),
    ],
)
async def test_routerboard_reboot_disconnect_is_not_retried(
    hass: HomeAssistant,
    mock_api: MagicMock,
    freezer: FrozenDateTimeFactory,
    firmware: str,
    connect_error: OSError | None,
    expected_state: str,
    disable_polling: bool,
) -> None:
    """Test a disconnected reboot is confirmed without sending it twice."""
    await setup_mikrotik_entry(
        hass, pref_disable_polling=disable_polling, **ROUTERBOARD_DATA[0]
    )
    mock_api.reset_mock()
    waiting = Event()

    async def wait_before_refresh(delay: float) -> None:
        waiting.set()
        await sleep(delay)

    mock_api.side_effect = [[], ConnectionClosed()]

    routerboard_data = deepcopy(ROUTERBOARD_DATA[0])
    routerboard_data["current-firmware"] = firmware
    new_api = MagicMock(
        side_effect=lambda cmd, **params: (
            [routerboard_data] if cmd == "/system/routerboard/getall" else []
        )
    )

    with (
        patch(
            "librouteros.connect",
            return_value=new_api,
            side_effect=connect_error,
        ) as reconnect,
        patch(
            "homeassistant.components.mikrotik.update.sleep",
            side_effect=wait_before_refresh,
        ),
    ):
        install_task = hass.async_create_background_task(
            hass.services.async_call(
                UPDATE_DOMAIN,
                UpdateService.INSTALL,
                {TargetKey.ENTITY_ID: ROUTERBOARD_UPDATE_ENTITY_ID},
                blocking=True,
            ),
            "RouterBOARD install",
        )
        await wait_for(waiting.wait(), timeout=5)
        waiting.clear()
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
        if expected_state == STATE_OFF:
            await wait_for(install_task, timeout=5)
        else:
            # Wait for the first refresh to finish before advancing the timeout.
            await wait_for(waiting.wait(), timeout=5)
            freezer.tick(timedelta(seconds=180))
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=180))
            with pytest.raises(HomeAssistantError) as exc_info:
                await wait_for(install_task, timeout=5)
            assert exc_info.value.translation_key == "reboot_not_confirmed"

        await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_api.call_args_list == [
        call("/system/routerboard/upgrade"),
        call("/system/reboot"),
    ]
    mock_api.close.assert_called_once()
    assert reconnect.called
    assert call("/system/reboot") not in new_api.call_args_list
    assert (state := hass.states.get(ROUTERBOARD_UPDATE_ENTITY_ID))
    assert state.state == expected_state


async def test_routerboard_release_notes(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test the reboot warning is exposed in the update dialog."""
    await setup_mikrotik_entry(hass, **ROUTERBOARD_DATA[0])
    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "update/release_notes",
            "entity_id": ROUTERBOARD_UPDATE_ENTITY_ID,
        }
    )
    result = await client.receive_json()
    assert result["success"]
    assert result["result"] == {
        "release_notes": None,
        "messages": [
            {
                "severity": "warning",
                "message": (
                    "Installing this update automatically restarts the router "
                    "and temporarily interrupts network connectivity for all "
                    "connected devices."
                ),
            }
        ],
    }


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


@pytest.mark.parametrize("unload", [False, True])
async def test_routerboard_confirmation_timeout_keeps_refresh_alive(
    hass: HomeAssistant,
    mock_api: MagicMock,
    freezer: FrozenDateTimeFactory,
    unload: bool,
) -> None:
    """Drain a real refresh even if the installation deadline expires."""
    entry = await setup_mikrotik_entry(
        hass, pref_disable_polling=True, **ROUTERBOARD_DATA[0]
    )
    mock_api.reset_mock()
    mock_api.side_effect = [[], ConnectionClosed()]
    waiting = Event()
    refreshing = Event()
    release = ThreadEvent()
    routerboard_data = {**ROUTERBOARD_DATA[0], "current-firmware": TEST_LATEST_VERSION}

    async def wait_before_refresh(delay: float) -> None:
        waiting.set()
        await sleep(delay)

    def respond(cmd: str, **params: Any) -> list[dict[str, Any]]:
        if cmd == "/system/routerboard/getall":
            hass.loop.call_soon_threadsafe(refreshing.set)
            assert release.wait(5)
            return [routerboard_data]
        return []

    new_api = MagicMock(side_effect=respond)
    with (
        patch("librouteros.connect", return_value=new_api) as reconnect,
        patch(
            "homeassistant.components.mikrotik.update.sleep",
            side_effect=wait_before_refresh,
        ),
    ):
        install_task = hass.async_create_background_task(
            hass.services.async_call(
                UPDATE_DOMAIN,
                UpdateService.INSTALL,
                {TargetKey.ENTITY_ID: ROUTERBOARD_UPDATE_ENTITY_ID},
                blocking=True,
            ),
            "RouterBOARD install",
        )
        try:
            await wait_for(waiting.wait(), timeout=5)
            freezer.tick(timedelta(seconds=10))
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
            await wait_for(refreshing.wait(), timeout=5)
            freezer.tick(timedelta(seconds=180))
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=180))
            with pytest.raises(HomeAssistantError) as exc_info:
                await wait_for(install_task, timeout=5)
            assert exc_info.value.translation_key == "reboot_not_confirmed"
            if unload:
                unload_task = hass.async_create_background_task(
                    hass.config_entries.async_unload(entry.entry_id),
                    "Unload MikroTik",
                )
                await sleep(0)
                assert not unload_task.done()
                new_api.close.assert_not_called()
        finally:
            release.set()
        if unload:
            assert await wait_for(unload_task, timeout=5)
            assert entry.state is ConfigEntryState.NOT_LOADED
            new_api.close.assert_called_once()
            assert new_api.mock_calls[-1] == call.close()
        else:
            await hass.async_block_till_done(wait_background_tasks=True)
            assert (state := hass.states.get(ROUTERBOARD_UPDATE_ENTITY_ID))
            assert state.state == STATE_OFF
            assert state.attributes["installed_version"] == TEST_LATEST_VERSION

        assert reconnect.call_count == 1

    assert mock_api.call_args_list == [
        call("/system/routerboard/upgrade"),
        call("/system/reboot"),
    ]


@pytest.mark.parametrize("disconnect", [False, True])
async def test_parallel_routerboard_install_is_serialized(
    hass: HomeAssistant,
    mock_api: MagicMock,
    freezer: FrozenDateTimeFactory,
    disconnect: bool,
) -> None:
    """Do not reboot twice when another install is queued during confirmation."""
    await setup_mikrotik_entry(hass, pref_disable_polling=True, **ROUTERBOARD_DATA[0])
    mock_api.reset_mock()
    waiting = Event()
    refreshing = Event()
    release = ThreadEvent()
    second_started = Event()
    routerboard_data = {**ROUTERBOARD_DATA[0], "current-firmware": TEST_LATEST_VERSION}

    async def wait_before_refresh(delay: float) -> None:
        waiting.set()
        await sleep(delay)

    def respond(cmd: str, **params: Any) -> list[dict[str, Any]]:
        if cmd == "/system/reboot" and disconnect:
            raise ConnectionClosed
        if cmd == "/system/routerboard/getall":
            hass.loop.call_soon_threadsafe(refreshing.set)
            assert release.wait(5)
            return [routerboard_data]
        return []

    async def second_install() -> None:
        second_started.set()
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: ROUTERBOARD_UPDATE_ENTITY_ID},
            blocking=True,
        )

    mock_api.side_effect = respond
    new_api = MagicMock(side_effect=respond)
    with (
        patch("librouteros.connect", return_value=new_api),
        patch(
            "homeassistant.components.mikrotik.update.sleep",
            side_effect=wait_before_refresh,
        ),
    ):
        first = hass.async_create_background_task(
            hass.services.async_call(
                UPDATE_DOMAIN,
                UpdateService.INSTALL,
                {TargetKey.ENTITY_ID: ROUTERBOARD_UPDATE_ENTITY_ID},
                blocking=True,
            ),
            "First RouterBOARD install",
        )
        try:
            await wait_for(waiting.wait(), timeout=5)
            freezer.tick(timedelta(seconds=10))
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
            await wait_for(refreshing.wait(), timeout=5)
            second = hass.async_create_background_task(
                second_install(), "Second RouterBOARD install"
            )
            await wait_for(second_started.wait(), timeout=5)
            await sleep(0)
            assert not second.done()
            assert (
                mock_api.call_args_list.count(call("/system/routerboard/upgrade")) == 1
            )
            assert mock_api.call_args_list.count(call("/system/reboot")) == 1
        finally:
            release.set()
        await wait_for(first, timeout=5)
        with pytest.raises(HomeAssistantError) as exc_info:
            await wait_for(second, timeout=5)
        assert exc_info.value.translation_key == "no_update_available"

    assert mock_api.call_args_list.count(call("/system/routerboard/upgrade")) == 1
    assert mock_api.call_args_list.count(call("/system/reboot")) == 1
    assert (state := hass.states.get(ROUTERBOARD_UPDATE_ENTITY_ID))
    assert state.state == STATE_OFF
    assert call("/system/routerboard/upgrade") not in new_api.call_args_list
    assert call("/system/reboot") not in new_api.call_args_list


@pytest.mark.parametrize(
    ("unload", "cancel_count"),
    [
        pytest.param(True, 0, id="unload"),
        pytest.param(False, 1, id="cancel"),
        pytest.param(False, 2, id="repeated_cancel"),
    ],
)
async def test_routerboard_install_survives_interruption(
    hass: HomeAssistant,
    mock_api: MagicMock,
    freezer: FrozenDateTimeFactory,
    unload: bool,
    cancel_count: int,
) -> None:
    """Finish a staged upgrade before cancellation or entry removal."""
    entry = await setup_mikrotik_entry(
        hass, pref_disable_polling=True, **ROUTERBOARD_DATA[0]
    )
    mock_api.reset_mock()
    upgrading = Event()
    waiting = Event()
    release = ThreadEvent()
    routerboard_data = {**ROUTERBOARD_DATA[0], "current-firmware": TEST_LATEST_VERSION}

    def respond(cmd: str, **params: Any) -> list[dict[str, Any]]:
        if cmd == "/system/routerboard/upgrade":
            hass.loop.call_soon_threadsafe(upgrading.set)
            assert release.wait(5)
        if cmd == "/system/routerboard/getall":
            return [routerboard_data]
        return []

    async def wait_before_refresh(delay: float) -> None:
        waiting.set()
        await sleep(delay)

    mock_api.side_effect = respond
    with patch(
        "homeassistant.components.mikrotik.update.sleep",
        side_effect=wait_before_refresh,
    ):
        install = hass.async_create_background_task(
            hass.services.async_call(
                UPDATE_DOMAIN,
                UpdateService.INSTALL,
                {TargetKey.ENTITY_ID: ROUTERBOARD_UPDATE_ENTITY_ID},
                blocking=True,
            ),
            "RouterBOARD install",
        )
        try:
            await wait_for(upgrading.wait(), timeout=5)
            if unload:
                removal = hass.async_create_background_task(
                    hass.config_entries.async_unload(entry.entry_id),
                    "Unload MikroTik",
                )
            else:
                for _ in range(cancel_count):
                    install.cancel()
                    await sleep(0)
                assert not install.done()
            await sleep(0)
            mock_api.close.assert_not_called()
        finally:
            release.set()
        await wait_for(waiting.wait(), timeout=5)
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
        if unload:
            await wait_for(install, timeout=5)
            assert await wait_for(removal, timeout=5)
            assert entry.state is ConfigEntryState.NOT_LOADED
            mock_api.close.assert_called_once()
            assert mock_api.mock_calls[-1] == call.close()
        else:
            with pytest.raises(CancelledError):
                await wait_for(install, timeout=5)
            assert (state := hass.states.get(ROUTERBOARD_UPDATE_ENTITY_ID))
            assert state.state == STATE_OFF
    assert mock_api.call_args_list.count(call("/system/routerboard/upgrade")) == 1
    assert mock_api.call_args_list.count(call("/system/reboot")) == 1


async def test_cancelled_routerboard_install_failure(
    hass: HomeAssistant, mock_api: MagicMock
) -> None:
    """Drain a cancelled installation even if the upgrade ultimately fails."""
    await setup_mikrotik_entry(hass, pref_disable_polling=True, **ROUTERBOARD_DATA[0])
    mock_api.reset_mock()
    upgrading = Event()
    release = ThreadEvent()

    def respond(cmd: str, **params: Any) -> list[dict[str, Any]]:
        if cmd == "/system/routerboard/upgrade":
            hass.loop.call_soon_threadsafe(upgrading.set)
            assert release.wait(5)
            raise LibRouterosError("upgrade failed")
        return []

    mock_api.side_effect = respond
    install = hass.async_create_background_task(
        hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: ROUTERBOARD_UPDATE_ENTITY_ID},
            blocking=True,
        ),
        "RouterBOARD install",
    )
    try:
        await wait_for(upgrading.wait(), timeout=5)
        install.cancel()
        await sleep(0)
        assert not install.done()
    finally:
        release.set()

    with pytest.raises(CancelledError):
        await wait_for(install, timeout=5)
    assert mock_api.call_args_list == [call("/system/routerboard/upgrade")]
    assert (state := hass.states.get(ROUTERBOARD_UPDATE_ENTITY_ID))
    assert state.state == STATE_ON
