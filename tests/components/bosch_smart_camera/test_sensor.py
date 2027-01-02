"""Test the Bosch Smart Camera sensor platform."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from bosch_shc_camera_client.cameras import (
    BoschCameraAuthError,
    BoschCameraConnectionError,
    BoschCameraInvalidResponseError,
)
from bosch_shc_camera_client.states import WifiInfo
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.bosch_smart_camera.coordinator import (
    SCAN_INTERVAL,
    WIFI_SCAN_INTERVAL,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .conftest import CAMERA_ID, CAMERAS

pytestmark = pytest.mark.usefixtures("setup_credentials")

ENTITY_ID = "sensor.garden_wi_fi_signal_strength"
OTHER_ID = "22222222-2222-2222-2222-222222222222"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test all sensor entities."""
    with patch(
        "homeassistant.components.bosch_smart_camera.PLATFORMS", [Platform.SENSOR]
    ):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_disabled_by_default(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the signal strength sensor is disabled by default."""
    await setup_integration(hass, mock_config_entry)

    entry = entity_registry.async_get(ENTITY_ID)
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(ENTITY_ID) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_value_updates(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_wifi_info: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the sensor follows the reported signal strength."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID).state == "72"
    assert mock_get_wifi_info.await_args.args[1:] == ("fake-access-token", CAMERA_ID)

    mock_get_wifi_info.return_value = WifiInfo(signal_strength=None)
    freezer.tick(WIFI_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_UNKNOWN


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    "error", [BoschCameraConnectionError, BoschCameraInvalidResponseError]
)
async def test_update_failure_makes_sensor_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_wifi_info: AsyncMock,
    freezer: FrozenDateTimeFactory,
    error: type[Exception],
) -> None:
    """Test a failing update makes the sensor unavailable until it recovers."""
    await setup_integration(hass, mock_config_entry)

    mock_get_wifi_info.side_effect = error
    freezer.tick(WIFI_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    mock_get_wifi_info.side_effect = None
    freezer.tick(WIFI_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == "72"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_unreachable_and_recovery_logged_once(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_wifi_info: AsyncMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an unreachable Wi-Fi signal is logged once, and again on recovery."""
    await setup_integration(hass, mock_config_entry)

    mock_get_wifi_info.side_effect = BoschCameraConnectionError
    for _ in range(3):
        freezer.tick(WIFI_SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert caplog.text.count("Wi-Fi signal of") == 1
    assert "is unreachable" in caplog.text

    mock_get_wifi_info.side_effect = None
    for _ in range(2):
        freezer.tick(WIFI_SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert caplog.text.count("is reachable again") == 1


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_camera_removed_while_fetching(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_list_cameras: AsyncMock,
    mock_get_wifi_info: AsyncMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a camera leaving the list during a request is not logged."""
    await setup_integration(hass, mock_config_entry)

    pending = asyncio.Event()

    async def _fail_later(*args: object) -> None:
        await pending.wait()
        raise BoschCameraConnectionError

    mock_get_wifi_info.side_effect = _fail_later
    freezer.tick(WIFI_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_list_cameras.return_value = []
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID) is None

    pending.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert "Wi-Fi signal of" not in caplog.text
    assert "Unexpected error" not in caplog.text


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_readded_camera_logs_unreachable_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_list_cameras: AsyncMock,
    mock_get_wifi_info: AsyncMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a camera that left the list and returned is logged again."""
    await setup_integration(hass, mock_config_entry)
    cameras = mock_list_cameras.return_value

    mock_get_wifi_info.side_effect = BoschCameraConnectionError
    freezer.tick(WIFI_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert caplog.text.count("is unreachable") == 1

    # Both list changes happen between two Wi-Fi polls.
    for listed in ([], cameras):
        mock_list_cameras.return_value = listed
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    freezer.tick(WIFI_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert caplog.text.count("is unreachable") == 2


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_first_refresh_failure_keeps_setup_alive(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_wifi_info: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failing first refresh only makes the sensor unavailable."""
    mock_get_wifi_info.side_effect = BoschCameraConnectionError

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    mock_get_wifi_info.side_effect = None
    freezer.tick(WIFI_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == "72"


async def test_auth_error_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_wifi_info: AsyncMock,
) -> None:
    """Test a rejected token asks the user to sign in again."""
    mock_get_wifi_info.side_effect = BoschCameraAuthError

    with patch.object(
        mock_config_entry, "async_start_reauth_if_available"
    ) as mock_start_reauth:
        await setup_integration(hass, mock_config_entry)

    assert mock_start_reauth.called


async def test_only_cameras_with_enabled_sensor_are_polled(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_list_cameras: AsyncMock,
    mock_get_wifi_info: AsyncMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test recurring polls skip cameras whose sensor stays disabled."""
    mock_list_cameras.return_value = [
        *CAMERAS,
        replace(CAMERAS[0], id=OTHER_ID, title="Hall"),
    ]
    mock_config_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "sensor",
        "bosch_smart_camera",
        f"{CAMERA_ID}_wifi_signal_strength",
        config_entry=mock_config_entry,
        suggested_object_id="garden_wi_fi_signal_strength",
    )
    await setup_integration(hass, mock_config_entry)
    mock_get_wifi_info.reset_mock()

    freezer.tick(WIFI_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert [call.args[2] for call in mock_get_wifi_info.await_args_list] == [CAMERA_ID]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_camera_added_and_removed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_list_cameras: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sensors follow the camera list of the account."""
    await setup_integration(hass, mock_config_entry)
    other = replace(CAMERAS[0], id=OTHER_ID, title="Hall")

    mock_list_cameras.return_value = [*CAMERAS, other]
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    freezer.tick(WIFI_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.hall_wi_fi_signal_strength").state == "72"

    mock_list_cameras.return_value = [other]
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_failing_camera_does_not_affect_others(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_list_cameras: AsyncMock,
    mock_get_wifi_info: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an error for one camera leaves the sensors of the others available."""
    mock_list_cameras.return_value = [
        *CAMERAS,
        replace(CAMERAS[0], id=OTHER_ID, title="Hall"),
    ]

    async def wifi(session, token, camera_id):
        if camera_id == CAMERA_ID:
            raise BoschCameraConnectionError
        return WifiInfo(signal_strength=55)

    mock_get_wifi_info.side_effect = wifi
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    assert hass.states.get("sensor.hall_wi_fi_signal_strength").state == "55"
