"""Test repairs handling for Sonos."""

from unittest.mock import Mock, patch

from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from soco import SoCo

from homeassistant.components.media_player import DOMAIN as MP_DOMAIN
from homeassistant.components.sonos.const import (
    DOMAIN,
    SCAN_INTERVAL,
    SUB_FAIL_ISSUE_ID,
)
from homeassistant.const import CONF_HOSTS
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import MockSoCo, SoCoMockFactory, SonosMockEvent, SonosMockSubscribe


async def test_subscription_repair_issues(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    soco: SoCo,
    zgs_discovery,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test repair issues handling for failed subscriptions."""
    subscription: SonosMockSubscribe = soco.zoneGroupTopology.subscribe.return_value
    subscription.event_listener = Mock(address=("192.168.4.2", 1400))

    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    # Ensure an issue is registered on subscription failure
    sub_callback = await subscription.wait_for_callback_to_be_set()
    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)
    issue_id = f"{SUB_FAIL_ISSUE_ID}_{soco.uid}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue
    assert issue.config_entry_id == config_entry.entry_id

    # Ensure the issue still exists after reload
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    # Ensure the issue has been removed after a successful subscription callback
    variables = {"ZoneGroupState": zgs_discovery}
    event = SonosMockEvent(soco, soco.zoneGroupTopology, variables)
    sub_callback(event)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not issue_registry.async_get_issue(DOMAIN, issue_id)


async def test_subscription_failure_after_unload_creates_no_issue(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    soco: SoCo,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a subscription timeout firing after unload creates no issue."""
    subscription: SonosMockSubscribe = soco.zoneGroupTopology.subscribe.return_value
    subscription.event_listener = Mock(address=("192.168.4.2", 1400))

    config_entry.add_to_hass(hass)
    with patch("homeassistant.components.sonos.async_call_later") as mock_call_later:
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await subscription.wait_for_callback_to_be_set()
    subscription_failed = mock_call_later.call_args.args[2]

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await subscription_failed(dt_util.utcnow())

    assert not issue_registry.async_get_issue(DOMAIN, f"{SUB_FAIL_ISSUE_ID}_{soco.uid}")


async def test_subscription_repair_issue_per_speaker(
    hass: HomeAssistant,
    soco_factory: SoCoMockFactory,
    zgs_discovery: str,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a successful subscription only removes the issue for that speaker."""
    soco_1 = soco_factory.cache_mock(MockSoCo(), "10.10.10.1", "Living Room")
    soco_2 = soco_factory.cache_mock(MockSoCo(), "10.10.10.2", "Bedroom")
    sub_1: SonosMockSubscribe = soco_1.zoneGroupTopology.subscribe.return_value
    sub_2: SonosMockSubscribe = soco_2.zoneGroupTopology.subscribe.return_value

    await async_setup_component(
        hass,
        DOMAIN,
        {DOMAIN: {MP_DOMAIN: {CONF_HOSTS: ["10.10.10.1", "10.10.10.2"]}}},
    )
    await sub_1.wait_for_callback_to_be_set()
    sub_2_callback = await sub_2.wait_for_callback_to_be_set()
    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)

    issue_id_1 = f"{SUB_FAIL_ISSUE_ID}_{soco_1.uid}"
    issue_id_2 = f"{SUB_FAIL_ISSUE_ID}_{soco_2.uid}"
    issue_1 = issue_registry.async_get_issue(DOMAIN, issue_id_1)
    assert issue_1
    assert issue_1.translation_placeholders["device_ip"] == soco_1.ip_address
    issue_2 = issue_registry.async_get_issue(DOMAIN, issue_id_2)
    assert issue_2
    assert issue_2.translation_placeholders["device_ip"] == soco_2.ip_address

    event = SonosMockEvent(
        soco_2, soco_2.zoneGroupTopology, {"ZoneGroupState": zgs_discovery}
    )
    sub_2_callback(event)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert issue_registry.async_get_issue(DOMAIN, issue_id_1)
    assert not issue_registry.async_get_issue(DOMAIN, issue_id_2)
