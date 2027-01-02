"""Test coordinator error handling."""

from unittest.mock import AsyncMock, MagicMock

from aiohttp import ClientError
from freezegun.api import FrozenDateTimeFactory
from pynintendoauth.exceptions import (
    HttpException,
    InvalidOAuthConfigurationException,
    InvalidSessionTokenException,
)
from pynintendoparental.device import Device
from pynintendoparental.exceptions import NoDevicesFoundException
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.nintendo_parental_controls.const import DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import setup_integration


@pytest.mark.parametrize(
    ("exception", "translation_key", "expected_state", "expected_log_message"),
    [
        (
            InvalidOAuthConfigurationException(
                status_code=401, message="Authentication failed"
            ),
            "invalid_auth",
            ConfigEntryState.SETUP_ERROR,
            None,
        ),
        (
            NoDevicesFoundException(),
            "no_devices_found",
            ConfigEntryState.SETUP_ERROR,
            None,
        ),
        (
            HttpException(
                status_code=400, error_code="update_required", message="Update required"
            ),
            "update_required",
            ConfigEntryState.SETUP_ERROR,
            None,
        ),
        (
            HttpException(
                status_code=500, error_code="unknown", message="Unknown error"
            ),
            None,
            ConfigEntryState.SETUP_RETRY,
            None,
        ),
        (
            InvalidSessionTokenException(
                status_code=403, error_code="invalid_token", message="Invalid token"
            ),
            None,
            ConfigEntryState.SETUP_RETRY,
            "Session token invalid, will renew on next update",
        ),
    ],
)
async def test_update_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    exception: Exception,
    translation_key: str,
    expected_state: ConfigEntryState,
    expected_log_message: str | None,
) -> None:
    """Test handling of update errors."""
    mock_nintendo_client.discover_devices.side_effect = exception

    await setup_integration(hass, mock_config_entry)

    # Ensure no entities are created
    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert len(entries) == 0

    # Ensure the config entry is marked as expected state
    assert mock_config_entry.state is expected_state

    # Ensure the correct translation key is used in the error
    assert mock_config_entry.error_reason_translation_key == translation_key

    # If there's an expected log message, check that it was logged
    if expected_log_message:
        assert expected_log_message in caplog.text


@pytest.mark.parametrize(
    "exception",
    [
        HttpException(status_code=500, error_code="unknown", message="Unknown error"),
        TimeoutError(),
        ClientError(),
    ],
)
async def test_device_update_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    mock_nintendo_device: AsyncMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    exception: Exception,
) -> None:
    """Test entities are unavailable when their device fails to update."""
    await setup_integration(hass, mock_config_entry)
    entity_ids = [
        entry.entity_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
    ]
    assert entity_ids
    for entity_id in entity_ids:
        assert hass.states.get(entity_id).state != STATE_UNAVAILABLE

    mock_nintendo_device.update.side_effect = exception
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    for entity_id in entity_ids:
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert mock_config_entry.runtime_data.last_update_success
    assert (
        "Updating Nintendo device Home Assistant Test failed, marking it unavailable"
        in caplog.text
    )

    mock_nintendo_device.update.side_effect = None
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    for entity_id in entity_ids:
        assert hass.states.get(entity_id).state != STATE_UNAVAILABLE
    assert "Nintendo device Home Assistant Test is available again" in caplog.text


async def test_device_update_failure_on_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    mock_nintendo_device: AsyncMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test entities start unavailable when their device fails to update on setup."""
    # Without a first update, extra is still the device list's entry.
    mock_nintendo_device.extra = {
        "deviceId": "testdevid",
        "device": mock_nintendo_device.extra,
    }
    mock_nintendo_device.update.side_effect = HttpException(
        status_code=500, error_code="unknown", message="Unknown error"
    )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    entity_ids = [
        entry.entity_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
    ]
    assert entity_ids
    for entity_id in entity_ids:
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_nintendo_device.device_id), mock_config_entry.entry_id
    )
    assert device_entry
    assert device_entry.serial_number == "SN12345678"
    assert device_entry.sw_version == "99.99.99"


async def test_device_registry_updated_after_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    mock_nintendo_device: AsyncMock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test device details are written once updates succeed and when they change."""
    details = mock_nintendo_device.extra
    # The device list's entry for this console has no firmware or serial.
    mock_nintendo_device.extra = {"deviceId": "testdevid", "device": {}}
    mock_nintendo_device.update.side_effect = HttpException(
        status_code=500, error_code="unknown", message="Unknown error"
    )

    await setup_integration(hass, mock_config_entry)

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_nintendo_device.device_id), mock_config_entry.entry_id
    )
    assert device_entry
    assert device_entry.sw_version is None
    assert device_entry.serial_number is None

    async def _update() -> None:
        mock_nintendo_device.extra = details

    mock_nintendo_device.update.side_effect = _update
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_nintendo_device.device_id), mock_config_entry.entry_id
    )
    assert device_entry
    assert device_entry.sw_version == "99.99.99"
    assert device_entry.serial_number == "SN12345678"

    details["firmwareVersion"] = {"displayedVersion": "100.0.0"}
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_nintendo_device.device_id), mock_config_entry.entry_id
    )
    assert device_entry
    assert device_entry.sw_version == "100.0.0"
    assert device_entry.serial_number == "SN12345678"


@pytest.mark.usefixtures("mock_nintendo_client")
async def test_device_registry_keeps_known_details(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_device: AsyncMock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test details that an update leaves out are kept."""
    await setup_integration(hass, mock_config_entry)

    mock_nintendo_device.name = ""
    mock_nintendo_device.model = None
    mock_nintendo_device.generation = None
    mock_nintendo_device.extra = {}
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_nintendo_device.device_id), mock_config_entry.entry_id
    )
    assert device_entry
    assert device_entry.name == "Home Assistant Test"
    assert device_entry.sw_version == "99.99.99"
    assert device_entry.model == "Test Model"
    assert device_entry.model_id == "P00"
    assert device_entry.serial_number == "SN12345678"
    assert "deprecated" not in caplog.text


async def test_device_update_invalid_session_token(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    mock_nintendo_device: AsyncMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a token rejected while updating a device fails the whole update."""
    await setup_integration(hass, mock_config_entry)

    mock_nintendo_device.update.side_effect = InvalidSessionTokenException(
        status_code=401, message="invalid_token"
    )
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert not mock_config_entry.runtime_data.last_update_success
    assert "Session token invalid, will renew on next update" in caplog.text


def _second_device(device: Device) -> Device:
    """Return a second console like the first, with its own id and name."""
    second = AsyncMock(spec=Device)
    for attr in (
        "extra",
        "limit_time",
        "today_playing_time",
        "today_time_remaining",
        "bedtime_end",
        "bedtime_alarm",
        "timer_mode",
        "extra_playing_time",
        "last_sync",
        "forced_termination_mode",
        "model",
        "generation",
        "applications",
        "players",
        "get_player",
    ):
        setattr(second, attr, getattr(device, attr))
    second.device_id = "testdevid2"
    second.name = "Second Test"
    return second


def _states_for_device(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    device_id: str,
) -> list[str]:
    """Return the states of one console's entities."""
    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, device_id), entry.entry_id
    )
    assert device_entry
    entries = er.async_entries_for_device(entity_registry, device_entry.id)
    assert entries
    return [hass.states.get(entry.entity_id).state for entry in entries]


async def test_device_update_failure_isolated(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    mock_nintendo_device: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test one console failing leaves the other console's entities available."""
    second = _second_device(mock_nintendo_device)
    mock_nintendo_client.devices[second.device_id] = second
    await setup_integration(hass, mock_config_entry)

    for device_id in (mock_nintendo_device.device_id, second.device_id):
        states = _states_for_device(hass, mock_config_entry, device_id)
        assert STATE_UNAVAILABLE not in states

    second.update.side_effect = TimeoutError()
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    states = _states_for_device(hass, mock_config_entry, mock_nintendo_device.device_id)
    assert STATE_UNAVAILABLE not in states
    states = _states_for_device(hass, mock_config_entry, second.device_id)
    assert set(states) == {STATE_UNAVAILABLE}

    second.update.side_effect = None
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    for device_id in (mock_nintendo_device.device_id, second.device_id):
        states = _states_for_device(hass, mock_config_entry, device_id)
        assert STATE_UNAVAILABLE not in states


async def test_device_failure_kept_when_poll_aborts(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    mock_nintendo_device: AsyncMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failure is kept when a later console's token error aborts the poll."""
    second = _second_device(mock_nintendo_device)
    mock_nintendo_client.devices[second.device_id] = second
    await setup_integration(hass, mock_config_entry)

    mock_nintendo_device.update.side_effect = TimeoutError()
    second.update.side_effect = InvalidSessionTokenException(
        status_code=401, message="invalid_token"
    )
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert not mock_config_entry.runtime_data.last_update_success

    second.update.side_effect = None
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_config_entry.runtime_data.last_update_success
    assert not mock_config_entry.runtime_data.device_available(
        mock_nintendo_device.device_id
    )
    assert caplog.text.count("Updating Nintendo device Home Assistant Test failed") == 1


_INVALID_GRANT = InvalidSessionTokenException(
    status_code=400, message="Invalid grant", error_code="invalid_grant"
)
_UNAUTHORIZED = HttpException(
    status_code=401, message="Unauthorized", error_code="invalid_token"
)


@pytest.mark.parametrize(
    ("mock_fixture", "method", "exception"),
    [
        pytest.param(
            "mock_nintendo_client",
            "discover_devices",
            _INVALID_GRANT,
            id="discovery_session_token",
        ),
        pytest.param(
            "mock_nintendo_client",
            "discover_devices",
            _UNAUTHORIZED,
            id="discovery_401",
        ),
        pytest.param(
            "mock_nintendo_device",
            "update",
            InvalidSessionTokenException(
                status_code=401, message="Unauthorized", error_code="invalid_token"
            ),
            id="device_session_token",
        ),
        pytest.param(
            "mock_nintendo_device",
            "update",
            _UNAUTHORIZED,
            id="device_401",
        ),
    ],
)
@pytest.mark.usefixtures("mock_nintendo_client")
async def test_session_token_rejected(
    hass: HomeAssistant,
    request: pytest.FixtureRequest,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_authenticator: MagicMock,
    freezer: FrozenDateTimeFactory,
    mock_fixture: str,
    method: str,
    exception: Exception,
) -> None:
    """Test reauth starts once the stored session token is refused too."""
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_nintendo_authenticator.async_complete_login.reset_mock()

    getattr(request.getfixturevalue(mock_fixture), method).side_effect = exception
    mock_nintendo_authenticator.async_complete_login.side_effect = _INVALID_GRANT
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_nintendo_authenticator.async_complete_login.assert_awaited_once_with(
        use_session_token=True
    )
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


@pytest.mark.usefixtures("mock_nintendo_device")
@pytest.mark.parametrize(
    "login_side_effect",
    [
        pytest.param(None, id="login_works"),
        pytest.param(
            HttpException(status_code=503, message="Service unavailable"),
            id="login_unavailable",
        ),
    ],
)
async def test_access_token_rejected(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    mock_nintendo_authenticator: MagicMock,
    freezer: FrozenDateTimeFactory,
    login_side_effect: Exception | None,
) -> None:
    """Test no reauth starts while the session token logs in, or can't be checked."""
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_nintendo_authenticator.async_complete_login.reset_mock()

    mock_nintendo_client.discover_devices.side_effect = _UNAUTHORIZED
    mock_nintendo_authenticator.async_complete_login.side_effect = login_side_effect
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_nintendo_authenticator.async_complete_login.assert_awaited_once_with(
        use_session_token=True
    )
    assert not hass.config_entries.flow.async_progress()
    assert not mock_config_entry.runtime_data.last_update_success
