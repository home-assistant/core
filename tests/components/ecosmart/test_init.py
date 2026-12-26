"""Test the ecosmart integration setup and unload."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from aioecosmart import (
    EcosmartAuthError,
    EcosmartClient,
    EcosmartConnectionError,
    EcosmartError,
    EcosmartRateLimitError,
    IcpScope,
    Identity,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.ecosmart.const import DOMAIN, SPOT_SCAN_INTERVAL
from homeassistant.components.homeassistant import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    HomeAssistantService,
)
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.const import CONF_API_KEY, CommonServiceArgument
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.setup import async_setup_component

from . import setup_integration
from .conftest import TEST_API_KEY, TEST_ICP, TEST_POC, load_identity, load_spot

MOVING_ICP = "0000123456AB124"


def _spot_price(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, icp: str
) -> str:
    """Return what a property's spot price sensor shows."""
    entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{icp}-spot_price"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return state.state


def _account(entity_registry: er.EntityRegistry, icp: str) -> str | None:
    """Return which entry has a property's spot price sensor."""
    entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{icp}-spot_price"
    )
    assert entity_id is not None
    return entity_registry.entities[entity_id].config_entry_id


async def _poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Let every account poll once."""
    freezer.tick(SPOT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.fixture
async def other_account(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> AsyncGenerator[tuple[MockConfigEntry, AsyncMock]]:
    """Set up two accounts that both cover a property the first one has."""
    identity = load_identity()
    moving = replace(identity.allowed_icps[0], icp=MOVING_ICP)
    mock_ecosmart_client.me.return_value = replace(
        identity, allowed_icps=[*identity.allowed_icps, moving]
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="other",
        unique_id="ACC-000001",
        data={CONF_API_KEY: "ecos_live_other"},
    )
    client = AsyncMock(spec=EcosmartClient)
    client.me.return_value = replace(
        identity, account_ref="ACC-000001", allowed_icps=[moving]
    )
    client.spot.return_value = load_spot()
    clients = {TEST_API_KEY: mock_ecosmart_client, "ecos_live_other": client}
    with patch(
        "homeassistant.components.ecosmart.EcosmartClient",
        side_effect=lambda api_key, session: clients[api_key],
    ):
        await setup_integration(hass, mock_config_entry)
        await setup_integration(hass, entry)
        yield entry, client


async def test_setup_and_unload(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the entry loads, polls the spot price, and unloads cleanly."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_ecosmart_client.me.assert_awaited_once()
    mock_ecosmart_client.spot.assert_awaited_once_with(TEST_POC)

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_pocs_are_deduplicated(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test two connection points on one grid exit point cost one request."""
    identity = load_identity()
    second_icp = replace(identity.allowed_icps[0], icp="0000123456AB124")
    mock_ecosmart_client.me.return_value = replace(
        identity, allowed_icps=[identity.allowed_icps[0], second_icp]
    )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_ecosmart_client.spot.assert_awaited_once_with(TEST_POC)
    # Two ICPs, one grid exit point, two entities.
    assert len(hass.states.async_entity_ids("sensor")) == 2


async def test_two_pocs_are_both_fetched(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test connection points on different grid exit points are both polled."""
    identity = load_identity()
    other = IcpScope(
        icp="0000123456AB125",
        poc="ISL0661",
        network="OTPO",
        price_category_code="RSUC",
    )
    mock_ecosmart_client.me.return_value = replace(
        identity, allowed_icps=[identity.allowed_icps[0], other]
    )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_ecosmart_client.spot.await_count == 2


@pytest.mark.parametrize(
    ("side_effect", "expected_state", "expected_translation_key"),
    [
        (EcosmartAuthError("nope"), ConfigEntryState.SETUP_ERROR, "invalid_auth"),
        (
            EcosmartConnectionError("offline"),
            ConfigEntryState.SETUP_RETRY,
            "cannot_connect",
        ),
        (EcosmartError("weird"), ConfigEntryState.SETUP_RETRY, "cannot_connect"),
    ],
)
async def test_identity_failures(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    side_effect: Exception,
    expected_state: ConfigEntryState,
    expected_translation_key: str,
) -> None:
    """Test the test-before-setup call decides how the entry fails."""
    mock_ecosmart_client.me.side_effect = side_effect

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is expected_state
    assert mock_config_entry.error_reason_translation_key == expected_translation_key


@pytest.mark.parametrize("failing_call", ["me", "spot"])
async def test_rejected_key_asks_for_a_new_one(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    failing_call: str,
) -> None:
    """Test a rejected key starts the reauth flow for this entry."""
    getattr(mock_ecosmart_client, failing_call).side_effect = EcosmartAuthError("nope")

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id


@pytest.mark.parametrize("failing_call", ["me", "spot"])
@pytest.mark.parametrize(
    ("side_effect", "expected_delay"),
    [
        (EcosmartRateLimitError("slow down", retry_after=30), 30),
        # No Retry-After header: back off for our own poll interval instead.
        (EcosmartRateLimitError("slow down"), 300),
    ],
)
async def test_setup_rate_limit_waits_for_the_server(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    failing_call: str,
    side_effect: Exception,
    expected_delay: int,
) -> None:
    """Test a rate limit during setup retries after the server's delay.

    Both setup calls are covered: the identity lookup and the first price
    fetch. Without the delay Home Assistant would retry after about five
    seconds, into a key that is still out of budget.
    """
    failing = getattr(mock_ecosmart_client, failing_call)
    failing.side_effect = side_effect

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.error_reason_translation_key == "rate_limited"
    assert mock_config_entry.error_reason_translation_placeholders == {
        "retry_after": str(expected_delay)
    }

    failing.side_effect = None
    freezer.tick(timedelta(seconds=expected_delay - 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    ("side_effect", "expected_state"),
    [
        (EcosmartAuthError("nope"), ConfigEntryState.SETUP_ERROR),
        (EcosmartConnectionError("offline"), ConfigEntryState.SETUP_RETRY),
        (
            EcosmartRateLimitError("slow down", retry_after=30),
            ConfigEntryState.SETUP_RETRY,
        ),
        (EcosmartRateLimitError("slow down"), ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_first_refresh_failures(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    side_effect: Exception,
    expected_state: ConfigEntryState,
) -> None:
    """Test the first price fetch maps each API failure to the right state."""
    mock_ecosmart_client.spot.side_effect = side_effect

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is expected_state


async def test_later_rate_limit_without_header_uses_scan_interval(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a later 429 with no Retry-After falls back to our poll cadence."""
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    assert coordinator.data is not None

    mock_ecosmart_client.spot.side_effect = EcosmartRateLimitError("slow down")

    with pytest.raises(UpdateFailed) as err:
        await coordinator._async_update_data()

    assert err.value.translation_key == "rate_limited"
    assert err.value.retry_after == int(SPOT_SCAN_INTERVAL.total_seconds())
    assert err.value.translation_placeholders == {
        "retry_after": str(int(SPOT_SCAN_INTERVAL.total_seconds()))
    }


async def test_rate_limit_retry_after_moves_the_next_poll(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the server's Retry-After decides when we come back, not our cadence."""
    await setup_integration(hass, mock_config_entry)
    mock_ecosmart_client.spot.reset_mock()

    mock_ecosmart_client.spot.side_effect = EcosmartRateLimitError(
        "slow down", retry_after=30
    )
    freezer.tick(SPOT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_ecosmart_client.spot.await_count == 1

    # Thirty seconds is well short of the five-minute cadence, so a second
    # fetch here can only mean the header was honoured.
    mock_ecosmart_client.spot.side_effect = None
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_ecosmart_client.spot.await_count == 2


async def test_removed_icp_removes_stale_device(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a departed connection point loses its device and stops being polled."""
    identity = load_identity()
    other = IcpScope(
        icp="0000123456AB125",
        poc="ISL0661",
        network="OTPO",
        price_category_code="RSUC",
    )
    mock_ecosmart_client.me.return_value = replace(
        identity, allowed_icps=[identity.allowed_icps[0], other]
    )

    await setup_integration(hass, mock_config_entry)
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, other.icp), mock_config_entry.entry_id
        )
        is not None
    )
    assert (
        entity_registry.async_get_entity_id("sensor", DOMAIN, f"{other.icp}-spot_price")
        is not None
    )

    mock_ecosmart_client.spot.reset_mock()
    mock_ecosmart_client.me.return_value = identity
    freezer.tick(SPOT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, other.icp), mock_config_entry.entry_id
        )
        is None
    )
    assert (
        entity_registry.async_get_entity_id("sensor", DOMAIN, f"{other.icp}-spot_price")
        is None
    )
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, TEST_ICP), mock_config_entry.entry_id
        )
        is not None
    )
    assert (
        entity_registry.async_get_entity_id("sensor", DOMAIN, f"{TEST_ICP}-spot_price")
        is not None
    )
    mock_ecosmart_client.spot.assert_awaited_once_with(TEST_POC)


async def test_removed_icp_on_reload_removes_stale_device(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a property that left before a reload loses its device on startup."""
    identity = load_identity()
    other = IcpScope(
        icp="0000123456AB125",
        poc="ISL0661",
        network="OTPO",
        price_category_code="RSUC",
    )
    mock_ecosmart_client.me.return_value = replace(
        identity, allowed_icps=[identity.allowed_icps[0], other]
    )

    await setup_integration(hass, mock_config_entry)
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, other.icp), mock_config_entry.entry_id
        )
        is not None
    )

    mock_ecosmart_client.me.return_value = identity
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, other.icp), mock_config_entry.entry_id
        )
        is None
    )
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, TEST_ICP), mock_config_entry.entry_id
        )
        is not None
    )


async def test_stale_device_cleanup_leaves_other_entries_and_domains_alone(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test cleanup only removes stale ecosmart devices on this config entry."""
    identity = load_identity()
    departing = IcpScope(
        icp="0000123456AB125",
        poc="ISL0661",
        network="OTPO",
        price_category_code="RSUC",
    )
    other_account_icp = IcpScope(
        icp="0000999999ZZ999",
        poc="ISL0661",
        network="OTPO",
        price_category_code="RSUC",
    )
    other_account_identity = replace(
        identity, account_ref="ACC-000001", allowed_icps=[other_account_icp]
    )
    other_entry = MockConfigEntry(
        domain=DOMAIN,
        title="other",
        unique_id="ACC-000001",
        data={CONF_API_KEY: "ecos_live_other"},
    )

    mock_ecosmart_client.me.return_value = replace(
        identity, allowed_icps=[identity.allowed_icps[0], departing]
    )
    await setup_integration(hass, mock_config_entry)

    # The other account keeps its own client, so both accounts refresh below.
    other_client = AsyncMock(spec=EcosmartClient)
    other_client.me.return_value = other_account_identity
    other_client.spot.return_value = load_spot()
    with patch(
        "homeassistant.components.ecosmart.EcosmartClient", return_value=other_client
    ):
        await setup_integration(hass, other_entry)

    foreign_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={("other_domain", "unrelated")},
    )

    mock_ecosmart_client.me.return_value = identity
    freezer.tick(SPOT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, departing.icp), mock_config_entry.entry_id
        )
        is None
    )
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, other_account_icp.icp), other_entry.entry_id
        )
        is not None
    )
    assert device_registry.async_get(foreign_device.id) is not None


async def test_later_me_auth_failure_keeps_devices_and_starts_reauth(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a rejected key on a later refresh starts reauth without removing devices."""
    await setup_integration(hass, mock_config_entry)
    mock_ecosmart_client.spot.reset_mock()

    mock_ecosmart_client.me.side_effect = EcosmartAuthError("revoked")
    freezer.tick(SPOT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, TEST_ICP), mock_config_entry.entry_id
        )
        is not None
    )
    mock_ecosmart_client.spot.assert_not_awaited()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


@pytest.mark.parametrize("failing_call", ["me", "spot"])
async def test_refusal_that_clears_needs_no_new_key(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    failing_call: str,
) -> None:
    """Test a key that is refused only once goes on without a reauth flow."""
    await setup_integration(hass, mock_config_entry)
    call = getattr(mock_ecosmart_client, failing_call)
    call.side_effect = [EcosmartAuthError("nope"), call.return_value]

    await _poll(hass, freezer)

    assert call.await_count == 3
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert not hass.config_entries.flow.async_progress()
    assert _spot_price(hass, entity_registry, TEST_ICP) == "0.23"


async def test_later_me_connection_error_keeps_devices(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a transient identity error does not remove existing devices."""
    await setup_integration(hass, mock_config_entry)
    mock_ecosmart_client.spot.reset_mock()

    mock_ecosmart_client.me.side_effect = EcosmartConnectionError("offline")
    freezer.tick(SPOT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, TEST_ICP), mock_config_entry.entry_id
        )
        is not None
    )
    mock_ecosmart_client.spot.assert_not_awaited()


async def test_new_icp_is_added(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a property that joins the account appears on the next poll."""
    identity = load_identity()
    # On the same grid exit point, so the fetched prices do not change at all.
    joining = replace(identity.allowed_icps[0], icp=MOVING_ICP)
    await setup_integration(hass, mock_config_entry)

    mock_ecosmart_client.me.return_value = replace(
        identity, allowed_icps=[identity.allowed_icps[0], joining]
    )
    freezer.tick(SPOT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, joining.icp), mock_config_entry.entry_id
        )
        is not None
    )
    assert _spot_price(hass, entity_registry, joining.icp) == "0.23"

    # The same answer again is one request, not another reload.
    mock_ecosmart_client.me.reset_mock()
    freezer.tick(SPOT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_ecosmart_client.me.assert_awaited_once()


async def test_last_icp_leaves_and_returns(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a key that covers nothing for a while recovers by itself."""
    identity = load_identity()
    await setup_integration(hass, mock_config_entry)

    mock_ecosmart_client.me.return_value = replace(identity, allowed_icps=[])
    freezer.tick(SPOT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert not dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert not er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )

    # Polling goes on with no sensors to listen to it.
    mock_ecosmart_client.me.reset_mock()
    freezer.tick(SPOT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_ecosmart_client.me.assert_awaited_once()

    mock_ecosmart_client.me.return_value = identity
    freezer.tick(SPOT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, TEST_ICP), mock_config_entry.entry_id
        )
        is not None
    )
    assert _spot_price(hass, entity_registry, TEST_ICP) == "0.23"


async def test_icp_moved_to_another_poc(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a property moved to another grid exit point shows that one's price."""
    identity = load_identity()
    staying = identity.allowed_icps[0]
    moving = replace(staying, icp=MOVING_ICP)
    prices = {TEST_POC: 0.23, "ISL0661": 9.87}
    mock_ecosmart_client.spot.side_effect = lambda poc: replace(
        load_spot(), poc=poc, price_cents_per_kwh_incl_gst=prices[poc]
    )
    mock_ecosmart_client.me.return_value = replace(
        identity, allowed_icps=[staying, moving]
    )
    await setup_integration(hass, mock_config_entry)

    mock_ecosmart_client.me.return_value = replace(
        identity, allowed_icps=[staying, replace(moving, poc="ISL0661")]
    )
    freezer.tick(SPOT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _spot_price(hass, entity_registry, staying.icp) == "0.23"
    assert _spot_price(hass, entity_registry, moving.icp) == "9.87"
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, moving.icp), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.model == "ISL0661"


async def _drop_icp(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    """Take the property off the key of the old account."""
    client.me.return_value = load_identity()


async def _remove_entry(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    """Remove the old account."""
    await hass.config_entries.async_remove(entry.entry_id)


async def _disable_entry(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    """Disable the old account."""
    await hass.config_entries.async_set_disabled_by(
        entry.entry_id, ConfigEntryDisabler.USER
    )


async def _refuse_key(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    """Refuse the key of the old account."""
    client.me.side_effect = EcosmartAuthError("revoked")


@pytest.mark.parametrize(
    "let_go",
    [
        pytest.param(_drop_icp, id="icp_dropped"),
        pytest.param(_remove_entry, id="entry_removed"),
        pytest.param(_disable_entry, id="entry_disabled"),
        pytest.param(_refuse_key, id="key_refused"),
    ],
)
async def test_icp_moved_to_another_account(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    other_account: tuple[MockConfigEntry, AsyncMock],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    let_go: Callable[[HomeAssistant, MockConfigEntry, AsyncMock], Awaitable[None]],
) -> None:
    """Test a property follows to another account once the old one lets go."""
    other_entry, other_client = other_account

    # Waiting for it does not reload the new account at every poll.
    other_client.me.reset_mock()
    await _poll(hass, freezer)
    other_client.me.assert_awaited_once()
    assert _account(entity_registry, MOVING_ICP) == mock_config_entry.entry_id

    await let_go(hass, mock_config_entry, mock_ecosmart_client)
    # The new account can poll before the old one, so it may take a second poll.
    await _poll(hass, freezer)
    await _poll(hass, freezer)

    assert _account(entity_registry, MOVING_ICP) == other_entry.entry_id
    assert _spot_price(hass, entity_registry, MOVING_ICP) == "0.23"


async def test_icp_returns_to_an_account_enabled_again(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    other_account: tuple[MockConfigEntry, AsyncMock],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an account gets back a property that moved while it was disabled."""
    other_entry, other_client = other_account
    await _disable_entry(hass, mock_config_entry, mock_ecosmart_client)
    await _poll(hass, freezer)
    assert _account(entity_registry, MOVING_ICP) == other_entry.entry_id

    await hass.config_entries.async_set_disabled_by(mock_config_entry.entry_id, None)
    await _poll(hass, freezer)
    assert _account(entity_registry, MOVING_ICP) == other_entry.entry_id

    other_client.me.return_value = replace(
        other_client.me.return_value, allowed_icps=[]
    )
    await _poll(hass, freezer)
    await _poll(hass, freezer)

    assert _account(entity_registry, MOVING_ICP) == mock_config_entry.entry_id
    assert _spot_price(hass, entity_registry, MOVING_ICP) == "0.23"


async def test_disabled_sensor_does_not_reload(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a sensor that the user disabled does not count as missing."""
    await setup_integration(hass, mock_config_entry)
    entity_registry.async_update_entity(
        "sensor.0000123456ab123_spot_price",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    await hass.async_block_till_done()

    mock_ecosmart_client.me.reset_mock()
    await _poll(hass, freezer)

    mock_ecosmart_client.me.assert_awaited_once()


@pytest.mark.parametrize(
    ("setup_error", "expected_state"),
    [
        (None, ConfigEntryState.LOADED),
        (
            EcosmartRateLimitError("slow down", retry_after=30),
            ConfigEntryState.SETUP_RETRY,
        ),
    ],
)
@pytest.mark.parametrize(
    ("slow_call", "late_answer"),
    [
        pytest.param("me", load_identity(), id="icps_unchanged"),
        pytest.param(
            "me", replace(load_identity(), allowed_icps=[]), id="icps_changed"
        ),
        pytest.param("me", EcosmartAuthError("revoked"), id="identity_refused"),
        pytest.param("spot", EcosmartAuthError("revoked"), id="price_refused"),
    ],
)
async def test_answer_from_before_a_reload_is_ignored(
    hass: HomeAssistant,
    mock_ecosmart_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    slow_call: str,
    late_answer: Identity | EcosmartAuthError,
    setup_error: Exception | None,
    expected_state: ConfigEntryState,
) -> None:
    """Test a slow answer to a replaced coordinator leaves the entry alone."""
    asked = asyncio.Event()
    reloaded = asyncio.Event()
    # A mock raises an answer that is an exception, and returns any other.
    answer = AsyncMock(side_effect=[late_answer])

    async def _answer_late(*args: str) -> Identity:
        asked.set()
        await reloaded.wait()
        return await answer()

    assert await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    await setup_integration(hass, mock_config_entry)
    replaced = mock_config_entry.runtime_data
    slow_request = getattr(mock_ecosmart_client, slow_call)
    slow_request.side_effect = _answer_late
    update = hass.async_create_task(
        hass.services.async_call(
            HOMEASSISTANT_DOMAIN,
            HomeAssistantService.UPDATE_ENTITY,
            {CommonServiceArgument.ENTITY_ID: hass.states.async_entity_ids("sensor")},
            blocking=True,
        )
    )
    await asked.wait()

    slow_request.side_effect = None
    mock_ecosmart_client.me.side_effect = setup_error
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    assert mock_config_entry.state is expected_state

    mock_ecosmart_client.reset_mock()
    reloaded.set()
    await update
    await hass.async_block_till_done(wait_background_tasks=True)

    answer.assert_awaited_once()
    mock_ecosmart_client.me.assert_not_awaited()
    mock_ecosmart_client.spot.assert_not_awaited()
    assert mock_config_entry.state is expected_state
    assert not hass.config_entries.flow.async_progress()
    assert replaced.last_exception is None
