"""Cooldown, deadline and permission behavior with synthetic requests only."""

from copy import deepcopy
import time
from unittest.mock import AsyncMock, patch

from chemelex_nuheat import NuHeatPermissionError, NuHeatRateLimitError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.nuheat.climate import NuHeatClimateEntity
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.update_coordinator import UpdateFailed

from .control_helpers import advance
from .helpers import complete_oauth_flow, create_customized_registry_records
from .test_integration import (
    ACCOUNT_SUBJECT,
    coordinator_with,
    oauth_data,
    oauth_implementation,
)
from .test_permanent_hold import permanent


async def test_initial_poll_honors_retry_after(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Wait for the vendor cooldown before setting up the account again."""
    data = oauth_data()
    data[CONF_TOKEN]["expires_at"] = time.time() + 3600
    entry = MockConfigEntry(domain="nuheat", version=2, data=data)
    entry.add_to_hass(hass)
    url = "https://api.nam.mynuheat.com/api/v2/Thermostat"
    aioclient_mock.get(url, status=429, headers={"Retry-After": "60"})
    with patch(
        "homeassistant.components.nuheat.async_get_config_entry_implementation",
        return_value=oauth_implementation(),
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        assert entry.state is ConfigEntryState.SETUP_RETRY
        assert aioclient_mock.call_count == 1
        aioclient_mock.clear_requests()
        aioclient_mock.get(url, json=[])

        await advance(hass, freezer, 59)
        assert aioclient_mock.call_count == 0
        assert entry.state is ConfigEntryState.SETUP_RETRY

        await advance(hass, freezer, 2)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert aioclient_mock.call_count == 1
        loaded_entry = hass.config_entries.async_get_entry(entry.entry_id)
        assert loaded_entry is not None
        assert loaded_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("provider", ["community", "custom"])
async def test_permission_failure_during_reauth_keeps_entry_and_registries(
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
    with patch(
        "homeassistant.components.nuheat.config_flow.NuHeatClient.get_account",
        AsyncMock(side_effect=NuHeatPermissionError("synthetic", status=403)),
    ):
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


async def test_primary_permission_is_not_account_reauth(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Primary permission is not account reauth."""
    coordinator, api, entry = await coordinator_with(hass, permanent())
    original = dict(entry.data)
    entity = NuHeatClimateEntity(coordinator, "ABC123")
    await entity.async_turn_on()
    api.set_schedule_mode.reset_mock()
    api.list_thermostats.side_effect = NuHeatPermissionError("synthetic", status=403)
    await advance(hass, freezer, 2)
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert not isinstance(coordinator.last_exception, ConfigEntryAuthFailed)
    assert dict(entry.data) == original
    api.set_schedule_mode.side_effect = NuHeatPermissionError("synthetic", status=403)
    with pytest.raises(ServiceValidationError) as error:
        await entity.async_turn_on()
    assert error.value.translation_key == "permission_denied"
    api.set_schedule_mode.assert_awaited_once()
    await coordinator.async_shutdown()


async def test_rate_limit_after_accepted_write_is_uncertain_not_rejected(
    hass: HomeAssistant,
) -> None:
    """Rate limit after accepted write is uncertain not rejected."""
    coordinator, api, _ = await coordinator_with(hass, permanent())
    entity = NuHeatClimateEntity(coordinator, "ABC123")
    error = NuHeatRateLimitError(120)
    error.write_applied = True
    api.set_schedule_mode.side_effect = error
    with pytest.raises(HomeAssistantError) as raised:
        await entity.async_set_temperature(temperature=24)
    assert raised.value.translation_key == "write_unconfirmed"
    assert not entity.assumed_state
    api.set_schedule_mode.assert_awaited_once()
    await coordinator.async_shutdown()
