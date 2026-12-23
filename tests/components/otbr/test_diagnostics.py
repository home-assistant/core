"""Tests for the OpenThread Border Router diagnostics."""

from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from python_otbr_api import OTBRError
from syrupy.assertion import SnapshotAssertion

from homeassistant.core import HomeAssistant


# The timeout patch must be active before the entry fixture starts discovery
@pytest.mark.usefixtures("fast_border_agent_discovery", "otbr_config_entry_thread")
@pytest.mark.parametrize(
    "coprocessor_version_side_effect",
    [
        pytest.param(None, id="coprocessor_version"),
        pytest.param(OTBRError, id="no_coprocessor_version"),
    ],
)
async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    snapshot: SnapshotAssertion,
    get_coprocessor_version: AsyncMock,
    coprocessor_version_side_effect: type[Exception] | None,
) -> None:
    """Test config entry diagnostics."""
    get_coprocessor_version.side_effect = coprocessor_version_side_effect
    config_entry = hass.config_entries.async_entries("otbr")[0]
    with (
        patch("python_otbr_api.OTBR.get_api_version", return_value="1.0.0"),
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None),
    ):
        assert (
            await get_diagnostics_for_config_entry(hass, hass_client, config_entry)
            == snapshot
        )
