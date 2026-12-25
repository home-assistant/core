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


@pytest.mark.usefixtures("fast_border_agent_discovery", "otbr_config_entry_thread")
@pytest.mark.parametrize(
    "dataset_read",
    [
        pytest.param({"return_value": None}, id="no_dataset"),
        pytest.param(
            {"return_value": bytes.fromhex("030474657374")}, id="incomplete_dataset"
        ),
        pytest.param({"return_value": b"\x0e\x08"}, id="invalid_dataset"),
        pytest.param({"side_effect": OTBRError}, id="api_error"),
    ],
)
async def test_diagnostics_active_dataset(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    snapshot: SnapshotAssertion,
    dataset_read: dict[str, type[Exception] | bytes | None],
) -> None:
    """Test the active dataset in the config entry diagnostics."""
    config_entry = hass.config_entries.async_entries("otbr")[0]
    with (
        patch("python_otbr_api.OTBR.get_active_dataset_tlvs", **dataset_read),
        patch("python_otbr_api.OTBR.get_api_version", return_value="1.0.0"),
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None),
    ):
        diagnostics = await get_diagnostics_for_config_entry(
            hass, hass_client, config_entry
        )

    assert diagnostics["active_dataset"] == snapshot
