"""Test Nord Pool diagnostics."""

import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.nordpool.cheapest_window import (
    ATTR_CONFIG_ENTRY,
    ATTR_DURATION,
    ATTR_HORIZON,
    SERVICE_GET_CHEAPEST_WINDOW,
)
from homeassistant.components.nordpool.const import DOMAIN
from homeassistant.core import HomeAssistant

from tests.common import MockConfigEntry
from tests.components.diagnostics import get_diagnostics_for_config_entry
from tests.typing import ClientSessionGenerator


@pytest.mark.freeze_time("2025-10-01T10:00:00+00:00")
async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    load_int: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test generating diagnostics for a config entry."""
    assert (
        await get_diagnostics_for_config_entry(hass, hass_client, load_int) == snapshot
    )


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_diagnostics_with_cheapest_window_request(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    load_int: MockConfigEntry,
) -> None:
    """Test diagnostics include the active cheapest window request."""
    await hass.services.async_call(
        DOMAIN,
        SERVICE_GET_CHEAPEST_WINDOW,
        {
            ATTR_CONFIG_ENTRY: load_int.entry_id,
            ATTR_DURATION: 3,
            ATTR_HORIZON: 12,
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, load_int)

    assert diagnostics["cheapest_window_request"] == {
        "duration_hours": 3.0,
        "search_start": "2025-10-01T18:00:00+00:00",
        "search_end": "2025-10-02T06:00:00+00:00",
    }


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_diagnostics_with_replaced_request(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    load_int: MockConfigEntry,
) -> None:
    """Test diagnostics reflect the latest cheapest window request."""
    await hass.services.async_call(
        DOMAIN,
        SERVICE_GET_CHEAPEST_WINDOW,
        {
            ATTR_CONFIG_ENTRY: load_int.entry_id,
            ATTR_DURATION: 3,
            ATTR_HORIZON: 12,
        },
        blocking=True,
    )

    await hass.services.async_call(
        DOMAIN,
        SERVICE_GET_CHEAPEST_WINDOW,
        {
            ATTR_CONFIG_ENTRY: load_int.entry_id,
            ATTR_DURATION: 1,
            ATTR_HORIZON: 6,
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, load_int)

    assert diagnostics["cheapest_window_request"] == {
        "duration_hours": 1.0,
        "search_start": "2025-10-01T18:00:00+00:00",
        "search_end": "2025-10-02T00:00:00+00:00",
    }
