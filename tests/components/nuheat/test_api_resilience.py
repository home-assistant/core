"""NuHeat setup retries and permission recovery."""

from copy import deepcopy
from unittest.mock import AsyncMock, patch

from chemelex_nuheat import NuHeatPermissionError, NuHeatRateLimitError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .control_helpers import advance
from .helpers import (
    ACCOUNT_SUBJECT,
    FakeOAuthImplementation,
    complete_oauth_flow,
    create_customized_registry_records,
    oauth_data,
    oauth_implementation,
)


async def test_initial_poll_honors_retry_after(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nuheat_client: AsyncMock,
) -> None:
    """Core retries setup after the SDK cooldown."""
    mock_config_entry.add_to_hass(hass)
    mock_nuheat_client.list_thermostats.side_effect = NuHeatRateLimitError(60)
    with patch(
        "homeassistant.components.nuheat.async_get_config_entry_implementation",
        return_value=FakeOAuthImplementation(),
    ):
        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
        assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
        mock_nuheat_client.list_thermostats.side_effect = None
        await advance(hass, freezer, 59)
        mock_nuheat_client.list_thermostats.assert_awaited_once()
        await advance(hass, freezer, 2)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("provider", ["community", "custom"])
async def test_permission_failure_during_reauth_keeps_entry_and_registries(
    mock_nuheat_client: AsyncMock,
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    provider: str,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Permission failure during reauth keeps entry and registries."""
    entry = MockConfigEntry(
        domain="nuheat",
        version=2,
        unique_id=ACCOUNT_SUBJECT,
        data={**oauth_data(), "auth_implementation": provider},
        options={"synthetic": "kept"},
    )
    entry.add_to_hass(hass)
    create_customized_registry_records(hass, entry, "ABC123")
    entities = dict(entity_registry.entities)
    devices = deepcopy(list(device_registry.devices))
    original = deepcopy(dict(entry.data))
    mock_nuheat_client.get_account.side_effect = NuHeatPermissionError(
        "synthetic", status=403
    )
    result = await complete_oauth_flow(
        hass,
        hass_client_no_auth,
        oauth_implementation(domain=provider),
        entry=entry,
        confirmation_step="reauth_confirm",
    )
    assert result["reason"] == "permission_denied"
    assert dict(entry.data) == original and entry.options == {"synthetic": "kept"}
    assert list(hass.config_entries.async_entries("nuheat")) == [entry]
    assert dict(entity_registry.entities) == entities
    assert list(device_registry.devices) == devices
