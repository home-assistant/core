"""Fixtures for the Bosch Smart Camera tests."""

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

from bosch_shc_camera_client.actions import ActionResult
from bosch_shc_camera_client.cameras import Camera, CameraModel
from bosch_shc_camera_client.cloud import CloudPutResult
from bosch_shc_camera_client.settings import (
    AudioSettings,
    LightGroup,
    LightingSwitch,
    SettingWriteResult,
)
from bosch_shc_camera_client.states import (
    CameraAccountStates,
    FirmwareStatus,
    MotionSettings,
    WifiInfo,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.application_credentials import (
    DOMAIN as APPLICATION_CREDENTIALS_DOMAIN,
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.components.bosch_smart_camera.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

CAMERA_ID = "11111111-1111-1111-1111-111111111111"
CAMERAS = [
    Camera(
        CAMERA_ID, "Garden", "HOME_Eyes_Outdoor", CameraModel.EYES_OUTDOOR_II, "9.40.25"
    )
]


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a config entry with a valid token."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id="fake-account-sub",
        data={
            "auth_implementation": DOMAIN,
            "token": {
                "access_token": "fake-access-token",
                "refresh_token": "fake-refresh-token",
                "expires_at": dt_util.utcnow().timestamp() + 3600,
            },
        },
    )


@pytest.fixture(autouse=True)
def mock_list_cameras() -> Generator[AsyncMock]:
    """Mock the camera list of the library."""
    with patch(
        "bosch_shc_camera_client.client.list_cameras",
        autospec=True,
        return_value=list(CAMERAS),
    ) as mock:
        yield mock


@pytest.fixture(autouse=True)
def mock_account_states() -> Generator[AsyncMock]:
    """Mock the account states of the library."""
    with patch(
        "bosch_shc_camera_client.client.get_camera_account_states",
        autospec=True,
        return_value={CAMERA_ID: CameraAccountStates(False, "FOLLOW_CAMERA_SCHEDULE")},
    ) as mock:
        yield mock


@pytest.fixture(autouse=True)
def mock_get_audio_settings() -> Generator[AsyncMock]:
    """Mock the audio settings read of the library."""
    with patch(
        "bosch_shc_camera_client.client.get_audio_settings",
        autospec=True,
        return_value=AudioSettings(True, 40, 60, {}),
    ) as mock:
        yield mock


@pytest.fixture
def mock_set_audio_settings() -> Generator[AsyncMock]:
    """Mock the audio settings write of the library."""
    with patch(
        "bosch_shc_camera_client.client.set_audio_settings",
        autospec=True,
        return_value=SettingWriteResult(204, None, None),
    ) as mock:
        yield mock


@pytest.fixture(autouse=True)
def mock_get_firmware_status() -> Generator[AsyncMock]:
    """Mock the firmware status of the library."""
    with patch(
        "homeassistant.components.bosch_smart_camera.coordinator.get_firmware_status",
        autospec=True,
        return_value=FirmwareStatus("9.40.25", None, True, False),
    ) as mock:
        yield mock


@pytest.fixture(autouse=True)
def mock_lighting_switch() -> Generator[AsyncMock]:
    """Mock the Gen2 light groups of the library, all off."""
    with patch(
        "bosch_shc_camera_client.client.get_lighting_switch",
        autospec=True,
        return_value=LightingSwitch(
            LightGroup(0, white_balance=-1.0),
            LightGroup(0, "#FF0000"),
            LightGroup(60, white_balance=0.5),
            {},
        ),
    ) as mock:
        yield mock


@pytest.fixture
def mock_set_privacy_mode() -> Generator[AsyncMock]:
    """Mock the privacy mode write of the library."""
    with patch(
        "bosch_shc_camera_client.client.cloud_set_privacy_mode",
        autospec=True,
        return_value=CloudPutResult(ok=True, status=204),
    ) as mock:
        yield mock


@pytest.fixture(autouse=True)
def mock_get_motion_settings() -> Generator[AsyncMock]:
    """Mock the motion settings read of the library."""
    with patch(
        "bosch_shc_camera_client.client.get_motion_settings",
        autospec=True,
        return_value=MotionSettings(enabled=False, sensitivity="MEDIUM"),
    ) as mock:
        yield mock


@pytest.fixture
def mock_set_motion_enabled() -> Generator[AsyncMock]:
    """Mock the motion detection write of the library."""
    with patch(
        "bosch_shc_camera_client.client.set_motion_enabled",
        autospec=True,
        return_value=SettingWriteResult(status=204, response=None, sent=None),
    ) as mock:
        yield mock


@pytest.fixture(autouse=True)
def mock_get_wifi_info() -> Generator[AsyncMock]:
    """Mock the Wi-Fi signal strength of the library."""
    with patch(
        "homeassistant.components.bosch_smart_camera.coordinator.get_wifi_info",
        autospec=True,
        return_value=WifiInfo(signal_strength=72),
    ) as mock:
        yield mock


@pytest.fixture
def mock_set_notifications() -> Generator[AsyncMock]:
    """Mock the notifications write of the library."""
    with patch(
        "bosch_shc_camera_client.client.cloud_set_notifications",
        autospec=True,
        return_value=CloudPutResult(ok=True, status=204),
    ) as mock:
        yield mock


@pytest.fixture
def mock_soft_reset() -> Generator[AsyncMock]:
    """Mock the restart of the library."""
    with patch(
        "homeassistant.components.bosch_smart_camera.coordinator.soft_reset",
        autospec=True,
        return_value=ActionResult(ok=True, status=204),
    ) as mock:
        yield mock


@pytest.fixture
async def setup_credentials(hass: HomeAssistant) -> None:
    """Register the OAuth2 application credentials."""
    assert await async_setup_component(hass, APPLICATION_CREDENTIALS_DOMAIN, {})
    await async_import_client_credential(
        hass, DOMAIN, ClientCredential("fake-client-id", "fake-client-secret")
    )
