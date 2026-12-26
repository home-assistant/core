"""Tests for Fritz!Tools diagnostics platform."""

from copy import deepcopy
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props

from homeassistant.components.fritz.const import DOMAIN
from homeassistant.core import HomeAssistant

from .const import MOCK_FB_SERVICES, MOCK_PROFILE_DATA, MOCK_USER_DATA


@pytest.mark.parametrize(
    "removed_services",
    [
        pytest.param([], id="default"),
        pytest.param(["LANConfigSecurity1"], id="no_lan_config_security"),
    ],
)
@pytest.mark.usefixtures("fh_class_mock", "fs_class_mock")
async def test_entry_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fc_class_mock: MagicMock,
    snapshot: SnapshotAssertion,
    removed_services: list[str],
) -> None:
    """Test config entry diagnostics."""
    fc_data = deepcopy(MOCK_FB_SERVICES)
    for service in removed_services:
        fc_data.pop(service)
    fc_class_mock.return_value.override_services(fc_data)

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert result == snapshot(
        exclude=props("created_at", "modified_at", "entry_id", "last_activity")
    )


@pytest.mark.parametrize(
    ("mac_to_profile", "guest_macs", "expected_profile"),
    [
        pytest.param({}, {"aa:bb:cc:00:11:22"}, "guest", id="guest_fallback"),
        pytest.param(
            {"aa:bb:cc:00:11:22": "filtprof4996"},
            {"aa:bb:cc:00:11:22"},
            None,
            id="guest_excluded_profile",
        ),
        pytest.param({}, set(), None, id="unmapped_regular_device"),
    ],
)
@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_entry_diagnostics_profile_fallbacks(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    profile_client_mock: MagicMock,
    mac_to_profile: dict[str, str],
    guest_macs: set[str],
    expected_profile: str | None,
) -> None:
    """Test diagnostics profile resolution for guest fallback and unmapped devices."""
    profile_data = deepcopy(MOCK_PROFILE_DATA)
    profile_data["mac_to_profile"] = mac_to_profile
    profile_data["guest_macs"] = guest_macs
    profile_client_mock.return_value.async_load_device_profiles.side_effect = None
    profile_client_mock.return_value.async_load_device_profiles.return_value = (
        profile_data
    )

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert result["device_info"]["client_devices"][0]["profile"] == expected_profile
