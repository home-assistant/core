"""Test Prusalink camera."""

from unittest.mock import patch

from pyprusalink.types import NotFound
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.camera import async_get_image
from homeassistant.components.prusalink import DOMAIN
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component


@pytest.fixture(autouse=True)
def setup_camera_platform_only():
    """Only setup camera platform."""
    with patch("homeassistant.components.prusalink.PLATFORMS", [Platform.CAMERA]):
        yield


async def test_camera_no_job(
    hass: HomeAssistant,
    mock_config_entry,
    mock_api,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test camera while no job active."""
    assert await async_setup_component(hass, DOMAIN, {})
    state = hass.states.get("camera.workshop_mock_title_preview")
    assert state is not None
    assert state.state == "unavailable"

    client = await hass_client()
    resp = await client.get("/api/camera_proxy/camera.workshop_mock_title_preview")
    assert resp.status == 500


async def test_camera_idle_job_mk3(
    hass: HomeAssistant,
    mock_config_entry,
    mock_api,
    mock_job_api_idle_mk3,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test camera while job state is idle (MK3)."""
    assert await async_setup_component(hass, DOMAIN, {})
    state = hass.states.get("camera.workshop_mock_title_preview")
    assert state is not None
    assert state.state == "unavailable"

    client = await hass_client()
    resp = await client.get("/api/camera_proxy/camera.workshop_mock_title_preview")
    assert resp.status == 500


async def test_camera_active_job(
    hass: HomeAssistant,
    mock_config_entry,
    mock_api,
    mock_job_api_printing,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test camera while job active."""
    assert await async_setup_component(hass, DOMAIN, {})
    state = hass.states.get("camera.workshop_mock_title_preview")
    assert state is not None
    assert state.state == "idle"

    client = await hass_client()

    with patch("pyprusalink.PrusaLink.get_file", return_value=b"hello"):
        resp = await client.get("/api/camera_proxy/camera.workshop_mock_title_preview")
        assert resp.status == 200
        assert await resp.read() == b"hello"

    # Make sure we hit cached value.
    with patch("pyprusalink.PrusaLink.get_file", side_effect=ValueError):
        resp = await client.get("/api/camera_proxy/camera.workshop_mock_title_preview")
        assert resp.status == 200
        assert await resp.read() == b"hello"


@pytest.mark.usefixtures("mock_api", "mock_job_api_printing")
async def test_camera_preview_not_found(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the camera has no image when the printer does not find the preview."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)

    with (
        patch("pyprusalink.PrusaLink.get_file", side_effect=NotFound),
        pytest.raises(HomeAssistantError, match="Unable to get image"),
    ):
        await async_get_image(hass, "camera.workshop_mock_title_preview")

    with patch("pyprusalink.PrusaLink.get_file", return_value=b"hello"):
        image = await async_get_image(hass, "camera.workshop_mock_title_preview")
    assert image.content == b"hello"
