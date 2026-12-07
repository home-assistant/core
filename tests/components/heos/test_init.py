"""Tests for the init module."""

import asyncio
from collections.abc import Callable
from datetime import timedelta
from typing import cast
from unittest.mock import Mock

from freezegun.api import FrozenDateTimeFactory
from pyheos import (
    CommandAuthenticationError,
    ConnectionState,
    Credentials,
    HeosError,
    HeosOptions,
    HeosPlayer,
    PlayerUpdateResult,
    SignalHeosEvent,
    SignalType,
    const,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.heos.const import DOMAIN
from homeassistant.components.media_player import DOMAIN as MEDIA_PLAYER_DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, UnknownFlow
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from . import MockHeos


async def test_async_setup_entry_loads_platforms(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    controller: MockHeos,
) -> None:
    """Test load connects to heos, retrieves players, and loads platforms."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("media_player.test_player") is not None
    assert controller.connect.call_count == 1
    assert controller.get_players.call_count == 1
    assert controller.get_favorites.call_count == 1
    assert controller.get_input_sources.call_count == 1
    controller.disconnect.assert_not_called()


async def test_async_setup_entry_with_options_loads_platforms(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
    new_mock: Mock,
) -> None:
    """Test load connects to heos with options, retrieves players, and loads."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)

    # Assert options passed and methods called
    assert config_entry_options.state is ConfigEntryState.LOADED
    options = cast(HeosOptions, new_mock.call_args[0][0])
    assert options.host == config_entry_options.data[CONF_HOST]
    assert options.credentials is not None
    assert options.credentials.username == config_entry_options.options[CONF_USERNAME]
    assert options.credentials.password == config_entry_options.options[CONF_PASSWORD]
    assert controller.connect.call_count == 1
    assert controller.get_players.call_count == 1
    assert controller.get_favorites.call_count == 1
    assert controller.get_input_sources.call_count == 1
    controller.disconnect.assert_not_called()


async def test_async_setup_entry_auth_failure_starts_reauth(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
) -> None:
    """Test load with rejected credentials starts reauth, loads platforms."""
    config_entry_options.add_to_hass(hass)
    controller.sign_in.side_effect = CommandAuthenticationError(
        "sign_in", "Invalid credentials", 6
    )

    # Simulates what happens when the controller can't sign-in during connection
    async def connect_send_auth_failure() -> None:
        controller.mock_set_signed_in_username(None)
        await controller.dispatcher.wait_send(
            SignalType.HEOS_EVENT, SignalHeosEvent.USER_CREDENTIALS_INVALID
        )

    controller.connect.side_effect = connect_send_auth_failure

    assert await hass.config_entries.async_setup(config_entry_options.entry_id)

    # Assert entry loaded and reauth flow started
    assert controller.connect.call_count == 1
    assert controller.get_favorites.call_count == 0
    controller.disconnect.assert_not_called()
    assert config_entry_options.state is ConfigEntryState.LOADED
    assert any(
        config_entry_options.async_get_active_flows(hass, sources={SOURCE_REAUTH})
    )


async def test_auth_failure_signs_in_again_with_stored_credentials(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
) -> None:
    """Test an expired session signs in again with the stored credentials."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)

    await controller.dispatcher.wait_send(
        SignalType.HEOS_EVENT, SignalHeosEvent.USER_CREDENTIALS_INVALID
    )
    await hass.async_block_till_done()

    controller.sign_in.assert_awaited_once_with("user", "pass")
    assert controller.current_credentials is not None
    assert controller.current_credentials.username == "user"
    assert controller.current_credentials.password == "pass"
    assert config_entry_options.state is ConfigEntryState.LOADED
    assert not any(
        config_entry_options.async_get_active_flows(hass, sources={SOURCE_REAUTH})
    )


@pytest.mark.parametrize(
    "sign_in_error",
    [
        HeosError("Connection timed out"),
        CommandAuthenticationError("sign_in", "User not found", 10),
    ],
)
async def test_auth_failure_transient_error_does_not_start_reauth(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
    caplog: pytest.LogCaptureFixture,
    sign_in_error: Exception,
) -> None:
    """Test transient sign-in errors keep the entry loaded without reauth."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)
    controller.sign_in.side_effect = sign_in_error

    await controller.dispatcher.wait_send(
        SignalType.HEOS_EVENT, SignalHeosEvent.USER_CREDENTIALS_INVALID
    )
    await hass.async_block_till_done()

    controller.sign_in.assert_awaited_once_with("user", "pass")
    assert config_entry_options.state is ConfigEntryState.LOADED
    assert not any(
        config_entry_options.async_get_active_flows(hass, sources={SOURCE_REAUTH})
    )
    assert "Unable to sign in to the HEOS Account" in caplog.text


async def test_auth_failure_invalid_credentials_cancels_retry(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test rejected credentials cancel a previously scheduled sign-in retry."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)
    controller.sign_in.side_effect = CommandAuthenticationError(
        "sign_in", "User not found", 10
    )
    controller.mock_set_signed_in_username(None)

    await controller.dispatcher.wait_send(
        SignalType.HEOS_EVENT, SignalHeosEvent.USER_CREDENTIALS_INVALID
    )
    await hass.async_block_till_done()

    controller.sign_in.side_effect = CommandAuthenticationError(
        "sign_in", "Invalid credentials", 6
    )
    await controller.dispatcher.wait_send(
        SignalType.HEOS_EVENT, SignalHeosEvent.USER_CREDENTIALS_INVALID
    )
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert controller.sign_in.await_count == 2
    assert any(
        config_entry_options.async_get_active_flows(hass, sources={SOURCE_REAUTH})
    )


async def test_user_changed_signs_in_again_with_stored_credentials(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
) -> None:
    """Test logout via USER_CHANGED signs in again with stored credentials."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)
    controller.sign_in.reset_mock()
    controller.mock_set_signed_in_username(None)

    await controller.dispatcher.wait_send(
        SignalType.CONTROLLER_EVENT, const.EVENT_USER_CHANGED, None
    )
    await hass.async_block_till_done()

    controller.sign_in.assert_awaited_once_with("user", "pass")
    assert not any(
        config_entry_options.async_get_active_flows(hass, sources={SOURCE_REAUTH})
    )


async def test_successful_sign_in_aborts_reauth(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
) -> None:
    """Test a successful credential recovery aborts an active reauth flow."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)
    config_entry_options.async_start_reauth(hass)
    await hass.async_block_till_done()
    assert any(
        config_entry_options.async_get_active_flows(hass, sources={SOURCE_REAUTH})
    )

    await controller.dispatcher.wait_send(
        SignalType.HEOS_EVENT, SignalHeosEvent.USER_CREDENTIALS_INVALID
    )
    await hass.async_block_till_done()

    controller.sign_in.assert_awaited_with("user", "pass")
    assert not any(
        config_entry_options.async_get_active_flows(hass, sources={SOURCE_REAUTH})
    )


async def test_retry_while_signed_in_clears_reauth(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a scheduled retry aborts reauth when already signed in."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)
    controller.mock_set_signed_in_username(None)
    controller.sign_in.side_effect = CommandAuthenticationError(
        "sign_in", "User not found", 10
    )

    await controller.dispatcher.wait_send(
        SignalType.HEOS_EVENT, SignalHeosEvent.USER_CREDENTIALS_INVALID
    )
    await hass.async_block_till_done()
    config_entry_options.async_start_reauth(hass)
    await hass.async_block_till_done()

    controller.mock_set_signed_in_username("user")
    controller.sign_in.reset_mock()
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    controller.sign_in.assert_not_called()
    assert not any(
        config_entry_options.async_get_active_flows(hass, sources={SOURCE_REAUTH})
    )


async def test_abort_reauth_ignores_unknown_flow(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test aborting reauth continues when a flow is already gone."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)
    config_entry_options.async_start_reauth(hass)
    await hass.async_block_till_done()
    coordinator = config_entry_options.runtime_data

    def raise_unknown(_flow_id: str) -> None:
        raise UnknownFlow

    monkeypatch.setattr(hass.config_entries.flow, "async_abort", raise_unknown)
    coordinator._async_abort_reauth()


async def test_reconnected_signs_in_with_stored_credentials(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
) -> None:
    """Test a signed-out reconnect restores the account from stored credentials."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)
    controller.sign_in.reset_mock()
    controller.mock_set_signed_in_username(None)

    await controller.dispatcher.wait_send(
        SignalType.HEOS_EVENT, SignalHeosEvent.CONNECTED
    )
    await hass.async_block_till_done()

    controller.sign_in.assert_awaited_once_with("user", "pass")
    assert not any(
        config_entry_options.async_get_active_flows(hass, sources={SOURCE_REAUTH})
    )


async def test_reconnected_invalid_credentials_starts_reauth(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test invalid credentials on reconnect start reauth and do not retry."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)
    controller.sign_in.side_effect = CommandAuthenticationError(
        "sign_in", "Invalid credentials", 6
    )
    controller.mock_set_signed_in_username(None)

    await controller.dispatcher.wait_send(
        SignalType.HEOS_EVENT, SignalHeosEvent.CONNECTED
    )
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    controller.sign_in.assert_awaited_once_with("user", "pass")
    assert any(
        config_entry_options.async_get_active_flows(hass, sources={SOURCE_REAUTH})
    )


async def test_reconnected_transient_failure_retries(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a transient sign-in failure on reconnect is retried once."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)
    controller.sign_in.reset_mock()
    controller.sign_in.side_effect = CommandAuthenticationError(
        "sign_in", "User not found", 10
    )
    controller.mock_set_signed_in_username(None)

    await controller.dispatcher.wait_send(
        SignalType.HEOS_EVENT, SignalHeosEvent.CONNECTED
    )
    await hass.async_block_till_done()
    assert not any(
        config_entry_options.async_get_active_flows(hass, sources={SOURCE_REAUTH})
    )

    controller.sign_in.side_effect = None
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert controller.sign_in.await_count == 2
    assert not any(
        config_entry_options.async_get_active_flows(hass, sources={SOURCE_REAUTH})
    )


async def test_reconnected_resets_retry_budget(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test reconnect clears an exhausted sign-in retry budget."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)
    controller.sign_in.side_effect = CommandAuthenticationError(
        "sign_in", "User not found", 10
    )
    controller.mock_set_signed_in_username(None)

    await controller.dispatcher.wait_send(
        SignalType.HEOS_EVENT, SignalHeosEvent.USER_CREDENTIALS_INVALID
    )
    await hass.async_block_till_done()
    for _ in range(3):
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert controller.sign_in.await_count == 4

    controller.sign_in.reset_mock()
    await controller.dispatcher.wait_send(
        SignalType.HEOS_EVENT, SignalHeosEvent.CONNECTED
    )
    await hass.async_block_till_done()
    assert controller.sign_in.await_count == 1

    controller.sign_in.side_effect = None
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert controller.sign_in.await_count == 2


async def test_credentials_invalid_resets_retry_budget(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new credentials-invalid event restores the retry budget."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)
    controller.sign_in.side_effect = CommandAuthenticationError(
        "sign_in", "User not found", 10
    )
    controller.mock_set_signed_in_username(None)

    await controller.dispatcher.wait_send(
        SignalType.HEOS_EVENT, SignalHeosEvent.USER_CREDENTIALS_INVALID
    )
    await hass.async_block_till_done()
    for _ in range(3):
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert controller.sign_in.await_count == 4

    controller.sign_in.reset_mock()
    await controller.dispatcher.wait_send(
        SignalType.HEOS_EVENT, SignalHeosEvent.USER_CREDENTIALS_INVALID
    )
    await hass.async_block_till_done()
    assert controller.sign_in.await_count == 1

    controller.sign_in.side_effect = None
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert controller.sign_in.await_count == 2


async def test_user_changed_resets_retry_budget(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new USER_CHANGED logout restores the retry budget."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)
    controller.sign_in.side_effect = CommandAuthenticationError(
        "sign_in", "User not found", 10
    )
    controller.mock_set_signed_in_username(None)

    await controller.dispatcher.wait_send(
        SignalType.HEOS_EVENT, SignalHeosEvent.USER_CREDENTIALS_INVALID
    )
    await hass.async_block_till_done()
    for _ in range(3):
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert controller.sign_in.await_count == 4

    controller.sign_in.reset_mock()
    await controller.dispatcher.wait_send(
        SignalType.CONTROLLER_EVENT, const.EVENT_USER_CHANGED, None
    )
    await hass.async_block_till_done()
    assert controller.sign_in.await_count == 1

    controller.sign_in.side_effect = None
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert controller.sign_in.await_count == 2


@pytest.mark.parametrize(
    ("signal_type", "signal_event", "signed_in_username"),
    [
        (SignalType.HEOS_EVENT, SignalHeosEvent.CONNECTED, "user"),
        (SignalType.CONTROLLER_EVENT, const.EVENT_USER_CHANGED, "user@user.com"),
    ],
)
async def test_signed_in_event_clears_reauth(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
    signal_type: SignalType,
    signal_event: SignalHeosEvent | str,
    signed_in_username: str,
) -> None:
    """Test signed-in reconnect and external sign-in clear an active reauth flow."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)
    config_entry_options.async_start_reauth(hass)
    await hass.async_block_till_done()
    controller.sign_in.reset_mock()
    controller.mock_set_signed_in_username(signed_in_username)

    if signal_type is SignalType.HEOS_EVENT:
        await controller.dispatcher.wait_send(signal_type, signal_event)
    else:
        await controller.dispatcher.wait_send(signal_type, signal_event, None)
    await hass.async_block_till_done()

    controller.sign_in.assert_not_called()
    assert not any(
        config_entry_options.async_get_active_flows(hass, sources={SOURCE_REAUTH})
    )


async def test_auth_failure_without_stored_credentials_starts_reauth(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    controller: MockHeos,
) -> None:
    """Test an auth failure without stored credentials starts reauth."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    await controller.dispatcher.wait_send(
        SignalType.HEOS_EVENT, SignalHeosEvent.USER_CREDENTIALS_INVALID
    )
    await hass.async_block_till_done()

    controller.sign_in.assert_not_called()
    assert any(config_entry.async_get_active_flows(hass, sources={SOURCE_REAUTH}))


async def test_async_setup_entry_not_signed_in_loads_platforms(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    controller: MockHeos,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test setup does not retrieve favorites when not logged in."""
    config_entry.add_to_hass(hass)
    controller.mock_set_signed_in_username(None)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    assert controller.connect.call_count == 1
    assert controller.get_players.call_count == 1
    assert controller.get_favorites.call_count == 0
    assert controller.get_input_sources.call_count == 1
    controller.disconnect.assert_not_called()
    assert (
        "The HEOS System is not logged in: Enter credentials in"
        " the integration options to access favorites and"
        " streaming services" in caplog.text
    )


async def test_async_setup_entry_connect_failure(
    hass: HomeAssistant, config_entry: MockConfigEntry, controller: MockHeos
) -> None:
    """Connection failure raises ConfigEntryNotReady."""
    config_entry.add_to_hass(hass)
    controller.connect.side_effect = HeosError()
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    assert controller.connect.call_count == 1
    assert controller.disconnect.call_count == 1
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_async_setup_entry_player_failure(
    hass: HomeAssistant, config_entry: MockConfigEntry, controller: MockHeos
) -> None:
    """Failure to retrieve players raises ConfigEntryNotReady."""
    config_entry.add_to_hass(hass)
    controller.get_players.side_effect = HeosError()
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    assert controller.connect.call_count == 1
    assert controller.disconnect.call_count == 1
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_async_setup_entry_favorites_failure(
    hass: HomeAssistant, config_entry: MockConfigEntry, controller: MockHeos
) -> None:
    """Failure to retrieve favorites loads."""
    config_entry.add_to_hass(hass)
    controller.get_favorites.side_effect = HeosError()
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.LOADED


async def test_async_setup_entry_inputs_failure(
    hass: HomeAssistant, config_entry: MockConfigEntry, controller: MockHeos
) -> None:
    """Failure to retrieve inputs loads."""
    config_entry.add_to_hass(hass)
    controller.get_input_sources.side_effect = HeosError()
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.LOADED


async def test_unload_entry(
    hass: HomeAssistant, config_entry: MockConfigEntry, controller: MockHeos
) -> None:
    """Test entries are unloaded correctly."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert controller.disconnect.call_count == 1


async def test_suppressed_recovery_undos_late_sign_in(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
) -> None:
    """Test a late recovery sign-in is undone when recovery was suppressed."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)
    coordinator = config_entry_options.runtime_data
    controller.mock_set_signed_in_username(None)

    entered = asyncio.Event()
    release = asyncio.Event()

    async def hanging_sign_in(
        username: str, password: str, *, update_credential: bool = True
    ) -> str:
        entered.set()
        await release.wait()
        if update_credential:
            controller.current_credentials = Credentials(username, password)
        controller.mock_set_signed_in_username(username)
        return username

    controller.sign_in.side_effect = hanging_sign_in
    recovery_task = hass.async_create_task(
        coordinator._async_sign_in_with_stored_credentials()
    )
    await entered.wait()
    coordinator.suppress_stored_credential_recovery()
    release.set()
    await recovery_task
    await hass.async_block_till_done()

    controller.sign_out.assert_awaited()
    assert controller.signed_in_username is None


async def test_suppressed_recovery_skips_sign_in(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
) -> None:
    """Test recovery does nothing while suppressed."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)
    coordinator = config_entry_options.runtime_data
    controller.sign_in.reset_mock()
    coordinator.suppress_stored_credential_recovery()

    await coordinator._async_sign_in_with_stored_credentials()

    controller.sign_in.assert_not_called()


async def test_suppressed_recovery_ignores_undo_sign_out_error(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
) -> None:
    """Test undo failures after a late recovery sign-in are ignored."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)
    coordinator = config_entry_options.runtime_data
    controller.mock_set_signed_in_username(None)

    entered = asyncio.Event()
    release = asyncio.Event()

    async def hanging_sign_in(
        username: str, password: str, *, update_credential: bool = True
    ) -> str:
        entered.set()
        await release.wait()
        if update_credential:
            controller.current_credentials = Credentials(username, password)
        controller.mock_set_signed_in_username(username)
        return username

    controller.sign_in.side_effect = hanging_sign_in
    controller.sign_out.side_effect = HeosError("sign_out failed")
    recovery_task = hass.async_create_task(
        coordinator._async_sign_in_with_stored_credentials()
    )
    await entered.wait()
    coordinator.suppress_stored_credential_recovery()
    release.set()
    await recovery_task
    await hass.async_block_till_done()

    controller.sign_out.assert_awaited()


async def test_failed_sign_out_resumes_credential_recovery(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failed sign-out restores scheduled credential recovery."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)
    controller.mock_set_connection_state(ConnectionState.CONNECTED)
    controller.mock_set_signed_in_username(None)
    controller.sign_in.side_effect = CommandAuthenticationError(
        "sign_in", "User not found", 10
    )

    await controller.dispatcher.wait_send(
        SignalType.HEOS_EVENT, SignalHeosEvent.USER_CREDENTIALS_INVALID
    )
    await hass.async_block_till_done()
    assert controller.sign_in.await_count == 1

    controller.sign_out.side_effect = HeosError("sign_out failed")
    result = await hass.config_entries.options.async_init(config_entry_options.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unknown"}

    controller.sign_in.side_effect = None
    controller.sign_in.reset_mock()
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    controller.sign_in.assert_awaited_once_with("user", "pass")


async def test_cancelled_sign_out_resumes_credential_recovery(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
) -> None:
    """Test cancelling sign-out restores automatic credential recovery."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)
    controller.mock_set_connection_state(ConnectionState.CONNECTED)

    result = await hass.config_entries.options.async_init(config_entry_options.entry_id)
    controller.sign_out.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await hass.config_entries.options.async_configure(result["flow_id"], {})

    controller.sign_in.reset_mock()
    controller.mock_set_signed_in_username(None)
    await controller.dispatcher.wait_send(
        SignalType.CONTROLLER_EVENT, const.EVENT_USER_CHANGED, None
    )
    await hass.async_block_till_done()

    controller.sign_in.assert_awaited_once_with("user", "pass")


async def test_cancelled_sign_in_resumes_credential_recovery(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
) -> None:
    """Test cancelling sign-in restores automatic credential recovery."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)
    controller.mock_set_connection_state(ConnectionState.CONNECTED)

    result = await hass.config_entries.options.async_init(config_entry_options.entry_id)
    controller.sign_in.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await hass.config_entries.options.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "user", CONF_PASSWORD: "new-pass"},
        )

    controller.sign_in.side_effect = None
    controller.sign_in.reset_mock()
    controller.mock_set_signed_in_username(None)
    await controller.dispatcher.wait_send(
        SignalType.CONTROLLER_EVENT, const.EVENT_USER_CHANGED, None
    )
    await hass.async_block_till_done()

    controller.sign_in.assert_awaited_once_with("user", "pass")


async def test_disconnected_sign_out_suppresses_pending_retry_reauth(
    hass: HomeAssistant,
    config_entry_options: MockConfigEntry,
    controller: MockHeos,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test clearing credentials while disconnected cancels recovery reauth."""
    config_entry_options.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry_options.entry_id)
    controller.mock_set_signed_in_username(None)
    controller.sign_in.side_effect = CommandAuthenticationError(
        "sign_in", "User not found", 10
    )

    await controller.dispatcher.wait_send(
        SignalType.HEOS_EVENT, SignalHeosEvent.USER_CREDENTIALS_INVALID
    )
    await hass.async_block_till_done()

    controller.mock_set_connection_state(ConnectionState.RECONNECTING)
    result = await hass.config_entries.options.async_init(config_entry_options.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry_options.options == {}

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert not any(
        config_entry_options.async_get_active_flows(hass, sources={SOURCE_REAUTH})
    )


async def test_device_info(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
) -> None:
    """Test device information populates correctly."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "1"), config_entry.entry_id
    )
    assert device is not None
    assert device.manufacturer == "HEOS"
    assert device.model == "Drive HS2"
    assert device.name == "Test Player"
    assert device.serial_number == "123456"
    assert device.sw_version == "1.0.0"
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "2"), config_entry.entry_id
    )
    assert device is not None
    assert device.manufacturer == "HEOS"
    assert device.model == "Speaker"


async def test_remove_config_entry_device_rejects_child_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    controller: MockHeos,
) -> None:
    """Test removing an unexpected child device is rejected."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    assert await async_setup_component(hass, "config", {})

    parent_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "1"), config_entry.entry_id
    )
    assert parent_device is not None
    child_device = device_registry.async_get_or_create_child(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, "test_child_device")},
        parent_device_id=parent_device.id,
    )

    client = await hass_ws_client(hass)
    response = await client.remove_device(child_device.id)
    assert not response["success"]
    assert (
        response["error"]["message"]
        == "Failed to remove device entry, rejected by integration"
    )
    assert device_registry.async_get(child_device.id)


async def test_device_id_migration(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
) -> None:
    """Test that legacy non-string device identifiers are migrated to strings."""
    config_entry.add_to_hass(hass)
    # Create a device with a legacy identifier
    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, 1), ("Other", "1")},  # type: ignore[arg-type]
    )
    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("Other", 1)},  # type: ignore[arg-type]
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (
        device_registry.async_get_device_by_identifier(
            ("Other", 1),  # type: ignore[arg-type]
            config_entry.entry_id,
        )
        is not None
    )
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, 1),  # type: ignore[arg-type]
            config_entry.entry_id,
        )
        is None
    )
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "1"), config_entry.entry_id
        )
        is not None
    )
    assert (
        device_registry.async_get_device_by_identifier(
            ("Other", "1"), config_entry.entry_id
        )
        is not None
    )


async def test_device_id_migration_both_present(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
) -> None:
    """Test that legacy non-string devices are removed when both devices present."""
    config_entry.add_to_hass(hass)
    # Create a device with a legacy identifier AND a new identifier
    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, 1)},  # type: ignore[arg-type]
    )
    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={(DOMAIN, "1")}
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, 1),  # type: ignore[arg-type]
            config_entry.entry_id,
        )
        is None
    )
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "1"), config_entry.entry_id
        )
        is not None
    )


@pytest.mark.parametrize(
    ("player_id", "expected_result"),
    [("1", False), ("5", True)],
    ids=("Present device", "Stale device"),
)
async def test_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
    player_id: str,
    expected_result: bool,
) -> None:
    """Test manually removing an stale device."""
    assert await async_setup_component(hass, "config", {})
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={(DOMAIN, player_id)}
    )

    ws_client = await hass_ws_client(hass)
    response = await ws_client.remove_device(device_entry.id)
    assert response["success"] == expected_result


async def test_reconnected_new_entities_created(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    config_entry: MockConfigEntry,
    controller: MockHeos,
    player_factory: Callable[[int, str, str], HeosPlayer],
) -> None:
    """Test new entities are created for new players after reconnecting."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    # Assert initial entity doesn't exist
    assert not entity_registry.async_get_entity_id(MEDIA_PLAYER_DOMAIN, DOMAIN, "3")

    # Create player
    players = controller.players.copy()
    players[3] = player_factory(3, "Test Player 3", "HEOS Link")
    controller.mock_set_players(players)
    update = PlayerUpdateResult([3], [], {})

    # Simulate reconnection
    await controller.dispatcher.wait_send(
        SignalType.CONTROLLER_EVENT, const.EVENT_PLAYERS_CHANGED, update
    )
    await hass.async_block_till_done()

    # Assert new entity created
    assert entity_registry.async_get_entity_id(MEDIA_PLAYER_DOMAIN, DOMAIN, "3")


async def test_reconnected_failover_updates_host(
    hass: HomeAssistant, config_entry: MockConfigEntry, controller: MockHeos
) -> None:
    """Test the config entry host is updated after failover."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.data[CONF_HOST] == "127.0.0.1"

    # Simulate reconnection
    controller.mock_set_current_host("127.0.0.2")
    await controller.dispatcher.wait_send(
        SignalType.HEOS_EVENT, SignalHeosEvent.CONNECTED
    )
    await hass.async_block_till_done()

    # Assert config entry host updated
    assert config_entry.data[CONF_HOST] == "127.0.0.2"


async def test_players_changed_new_entities_created(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    config_entry: MockConfigEntry,
    controller: MockHeos,
    player_factory: Callable[[int, str, str], HeosPlayer],
) -> None:
    """Test new entities are created for new players on change event."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    # Assert initial entity doesn't exist
    assert not entity_registry.async_get_entity_id(MEDIA_PLAYER_DOMAIN, DOMAIN, "3")

    # Create player
    players = controller.players.copy()
    players[3] = player_factory(3, "Test Player 3", "HEOS Link")
    controller.mock_set_players(players)

    # Simulate players changed event
    await controller.dispatcher.wait_send(
        SignalType.CONTROLLER_EVENT,
        const.EVENT_PLAYERS_CHANGED,
        PlayerUpdateResult([3], [], {}),
    )
    await hass.async_block_till_done()

    # Assert new entity created
    assert entity_registry.async_get_entity_id(MEDIA_PLAYER_DOMAIN, DOMAIN, "3")
