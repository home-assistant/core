"""Tests for Duco system health."""

from unittest.mock import AsyncMock

from duco_connectivity.exceptions import DucoConnectionError
import pytest
from pytest_homeassistant.common import MockConfigEntry, get_system_health_info

from homeassistant.components.duco.const import DOMAIN
from homeassistant.const import CONF_HOST, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from . import setup_integration


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("remaining", "expected"),
    [
        pytest.param(100, 100, id="available"),
        pytest.param(0, 0, id="exhausted"),
        pytest.param(None, STATE_UNAVAILABLE, id="unsupported"),
    ],
)
async def test_system_health_single_entry(
    hass: HomeAssistant,
    mock_duco_client: AsyncMock,
    remaining: int | None,
    expected: int | str,
) -> None:
    """Test system health for a single loaded entry."""
    mock_duco_client.async_get_write_requests_remaining.return_value = remaining
    assert await async_setup_component(hass, "system_health", {})
    await hass.async_block_till_done()

    info = await get_system_health_info(hass, DOMAIN)

    assert await info["write_requests_remaining"] == expected


async def test_system_health_single_entry_quota_error(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_duco_client: AsyncMock,
) -> None:
    """Test system health reports unreachable when quota retrieval fails."""
    mock_duco_client.async_get_write_requests_remaining.side_effect = (
        DucoConnectionError
    )

    assert await async_setup_component(hass, "system_health", {})
    await hass.async_block_till_done()

    info = await get_system_health_info(hass, DOMAIN)

    assert await info["write_requests_remaining"] == {
        "type": "failed",
        "error": "unreachable",
    }


async def test_system_health_no_loaded_entries(hass: HomeAssistant) -> None:
    """Test system health without loaded entries."""
    hass.config.components.add(DOMAIN)
    assert await async_setup_component(hass, "system_health", {})
    await hass.async_block_till_done()

    assert await get_system_health_info(hass, DOMAIN) == {}


async def test_system_health_multiple_loaded_entries(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_duco_client: AsyncMock,
) -> None:
    """Test system health aggregates quotas for multiple loaded Duco boxes."""
    second_entry = MockConfigEntry(
        title="SECOND_BOX",
        domain=DOMAIN,
        data={CONF_HOST: "192.168.1.101"},
        unique_id="aa:bb:cc:dd:ee:00",
    )
    await setup_integration(hass, second_entry)
    mock_duco_client.async_get_write_requests_remaining.side_effect = [100, None]

    assert await async_setup_component(hass, "system_health", {})
    await hass.async_block_till_done()

    info = await get_system_health_info(hass, DOMAIN)

    assert await info["write_requests_remaining"] == (
        "SILENT_CONNECT (aa:bb:cc:dd:ee:ff): 100; "
        f"SECOND_BOX (aa:bb:cc:dd:ee:00): {STATE_UNAVAILABLE}"
    )
