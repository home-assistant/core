"""Test OTBR Silicon Labs Multiprotocol support."""

from unittest.mock import AsyncMock, patch

import pytest

from homeassistant.components.otbr import (
    silabs_multiprotocol as otbr_silabs_multiprotocol,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from . import DATASET_CH16

OTBR_MULTIPAN_URL = "http://core-silabs-multiprotocol:8081"
OTBR_NON_MULTIPAN_URL = "/dev/ttyAMA1"


@pytest.fixture(autouse=True)
def mock_supervisor_client(supervisor_client: AsyncMock) -> None:
    """Mock supervisor client."""


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_async_get_channel(hass: HomeAssistant) -> None:
    """Test test_async_get_channel."""

    with patch(
        "python_otbr_api.OTBR.get_active_dataset_tlvs",
        return_value=DATASET_CH16,
    ) as mock_get_active_dataset_tlvs:
        assert await otbr_silabs_multiprotocol.async_get_channel(hass) == 16
    mock_get_active_dataset_tlvs.assert_awaited_once_with()


@pytest.mark.parametrize(
    "dataset_tlvs",
    [
        pytest.param(None, id="no_dataset"),
        pytest.param(b"\x0e\x08", id="invalid_dataset"),
        pytest.param(bytes.fromhex("030474657374"), id="no_channel"),
    ],
)
@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_async_get_channel_no_channel(
    hass: HomeAssistant, dataset_tlvs: bytes | None
) -> None:
    """Test async_get_channel when the dataset gives no channel."""

    with patch(
        "python_otbr_api.OTBR.get_active_dataset_tlvs",
        return_value=dataset_tlvs,
    ) as mock_get_active_dataset_tlvs:
        assert await otbr_silabs_multiprotocol.async_get_channel(hass) is None
    mock_get_active_dataset_tlvs.assert_awaited_once_with()


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_async_get_channel_error(hass: HomeAssistant) -> None:
    """Test test_async_get_channel."""

    with patch(
        "python_otbr_api.OTBR.get_active_dataset_tlvs",
        side_effect=HomeAssistantError,
    ) as mock_get_active_dataset_tlvs:
        assert await otbr_silabs_multiprotocol.async_get_channel(hass) is None
    mock_get_active_dataset_tlvs.assert_awaited_once_with()


async def test_async_get_channel_no_otbr(hass: HomeAssistant) -> None:
    """Test test_async_get_channel when otbr is not configured."""

    with patch(
        "python_otbr_api.OTBR.get_active_dataset_tlvs"
    ) as mock_get_active_dataset_tlvs:
        assert await otbr_silabs_multiprotocol.async_get_channel(hass) is None
    mock_get_active_dataset_tlvs.assert_not_awaited()


async def test_async_get_channel_non_matching_url(
    hass: HomeAssistant, otbr_config_entry_multipan: str
) -> None:
    """Test async_change_channel when otbr is not configured."""
    config_entry = hass.config_entries.async_get_entry(otbr_config_entry_multipan)
    config_entry.runtime_data.url = OTBR_NON_MULTIPAN_URL
    with patch(
        "python_otbr_api.OTBR.get_active_dataset_tlvs"
    ) as mock_get_active_dataset_tlvs:
        assert await otbr_silabs_multiprotocol.async_get_channel(hass) is None
    mock_get_active_dataset_tlvs.assert_not_awaited()


@pytest.mark.parametrize(
    ("url", "expected"),
    [(OTBR_MULTIPAN_URL, True), (OTBR_NON_MULTIPAN_URL, False)],
)
async def test_async_using_multipan(
    hass: HomeAssistant, otbr_config_entry_multipan: str, url: str, expected: bool
) -> None:
    """Test async_change_channel when otbr is not configured."""
    config_entry = hass.config_entries.async_get_entry(otbr_config_entry_multipan)
    config_entry.runtime_data.url = url

    assert await otbr_silabs_multiprotocol.async_using_multipan(hass) is expected


async def test_async_using_multipan_no_otbr(hass: HomeAssistant) -> None:
    """Test async_change_channel when otbr is not configured."""

    assert await otbr_silabs_multiprotocol.async_using_multipan(hass) is False


async def test_async_using_multipan_non_matching_url(
    hass: HomeAssistant, otbr_config_entry_multipan: str
) -> None:
    """Test async_change_channel when otbr is not configured."""
    config_entry = hass.config_entries.async_get_entry(otbr_config_entry_multipan)
    config_entry.runtime_data.url = OTBR_NON_MULTIPAN_URL
    assert await otbr_silabs_multiprotocol.async_using_multipan(hass) is False
