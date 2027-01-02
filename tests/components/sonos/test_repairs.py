"""Test repairs handling for Sonos."""

from collections.abc import Callable, Coroutine
from typing import Any
from unittest.mock import Mock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from soco import SoCo
import soco.config as soco_config

from homeassistant.components.sonos.const import (
    DOMAIN,
    SCAN_INTERVAL,
    SONOS_VANISHED,
    SUB_FAIL_ISSUE_ID,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from .conftest import MockSoCo, SonosMockEvent, SonosMockSubscribe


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

    # A failed discovery probe falls back to polling without an issue
    sub_callback = await subscription.wait_for_callback_to_be_set()
    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)
    issue_id = f"{SUB_FAIL_ISSUE_ID}_{soco.uid}"
    assert not issue_registry.async_get_issue(DOMAIN, issue_id)

    # The speaker raises the issue when its own events do not arrive
    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL * 2)
    await hass.async_block_till_done(wait_background_tasks=True)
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


async def test_stale_repair_issue_cleared_by_speaker_event(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    soco: SoCo,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a repair issue from a previous run is cleared by the speaker's events."""
    issue_id = f"{SUB_FAIL_ISSUE_ID}_{soco.uid}"
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="subscriptions_failed",
        translation_placeholders={
            "speaker_name": "Zone A",
            "device_ip": soco.ip_address,
            "listener_address": "192.168.4.2:1400",
            "sub_fail_url": "https://www.home-assistant.io/integrations/sonos/",
        },
    )
    subscription: SonosMockSubscribe = soco.zoneGroupTopology.subscribe.return_value
    subscription.event_listener = Mock(address=("192.168.4.2", 1400))

    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    # The discovery probe fails, so it does not clear the issue
    await subscription.wait_for_callback_to_be_set()
    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    soco.renderingControl.subscribe.return_value.callback(
        SonosMockEvent(soco, soco.renderingControl, {"volume": {"Master": "30"}})
    )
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


async def test_fallback_polling_repair_issue_per_speaker(
    hass: HomeAssistant,
    sonos_setup_two_speakers: list[MockSoCo],
    zgs_discovery: str,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test each speaker falling back to polling gets its own repair issue."""
    soco_1, soco_2 = sonos_setup_two_speakers
    event = SonosMockEvent(
        soco_1, soco_1.zoneGroupTopology, {"ZoneGroupState": zgs_discovery}
    )
    for soco in (soco_1, soco_2):
        subscription: SonosMockSubscribe = soco.zoneGroupTopology.subscribe.return_value
        sub_callback = await subscription.wait_for_callback_to_be_set()
        sub_callback(event)
    await hass.async_block_till_done(wait_background_tasks=True)
    issue_id_1 = f"{SUB_FAIL_ISSUE_ID}_{soco_1.uid}"
    issue_id_2 = f"{SUB_FAIL_ISSUE_ID}_{soco_2.uid}"
    assert not issue_registry.async_get_issue(DOMAIN, issue_id_1)
    assert not issue_registry.async_get_issue(DOMAIN, issue_id_2)

    # No events arrive after setup, so both speakers fall back to polling
    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)
    issue_1 = issue_registry.async_get_issue(DOMAIN, issue_id_1)
    assert issue_1
    assert issue_1.translation_placeholders["device_ip"] == soco_1.ip_address
    assert issue_1.translation_placeholders["speaker_name"] == "Living Room"
    issue_2 = issue_registry.async_get_issue(DOMAIN, issue_id_2)
    assert issue_2
    assert issue_2.translation_placeholders["device_ip"] == soco_2.ip_address
    assert issue_2.translation_placeholders["speaker_name"] == "Bedroom"

    # An event arriving for one speaker only clears its own issue
    soco_2.zoneGroupTopology.subscribe.return_value.callback(event)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert issue_registry.async_get_issue(DOMAIN, issue_id_1)
    assert not issue_registry.async_get_issue(DOMAIN, issue_id_2)


@pytest.mark.parametrize(
    ("advertise_ip", "translation_key", "placeholders"),
    [
        pytest.param(None, "subscriptions_failed", {}, id="no_advertise"),
        pytest.param(
            "10.0.0.5",
            "subscriptions_failed_advertise",
            {"advertise_ip": "10.0.0.5"},
            id="advertise",
        ),
    ],
)
async def test_fallback_polling_repair_issue_advertise_ip(
    hass: HomeAssistant,
    async_setup_sonos: Callable[[], Coroutine[Any, Any, None]],
    soco: SoCo,
    issue_registry: ir.IssueRegistry,
    advertise_ip: str | None,
    translation_key: str,
    placeholders: dict[str, str],
) -> None:
    """Test the repair issue uses the advertise translation when configured."""
    await async_setup_sonos()

    with patch.object(soco_config, "EVENT_ADVERTISE_IP", advertise_ip):
        async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
        await hass.async_block_till_done(wait_background_tasks=True)

    issue = issue_registry.async_get_issue(DOMAIN, f"{SUB_FAIL_ISSUE_ID}_{soco.uid}")
    assert issue
    assert issue.translation_key == translation_key
    assert placeholders.items() <= issue.translation_placeholders.items()
    assert "advertising" not in issue.translation_placeholders["listener_address"]


async def test_repair_issue_cleared_by_event_without_poll_timer(
    hass: HomeAssistant,
    async_setup_sonos: Callable[[], Coroutine[Any, Any, None]],
    soco: SoCo,
    zgs_discovery: str,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an event clears the issue even when no poll timer is running."""
    await async_setup_sonos()
    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)
    issue_id = f"{SUB_FAIL_ISSUE_ID}_{soco.uid}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    # Going offline cancels the poll timer but keeps the issue
    async_dispatcher_send(hass, f"{SONOS_VANISHED}-{soco.uid}", "powered off")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    event = SonosMockEvent(
        soco, soco.zoneGroupTopology, {"ZoneGroupState": zgs_discovery}
    )
    soco.zoneGroupTopology.subscribe.return_value.callback(event)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not issue_registry.async_get_issue(DOMAIN, issue_id)


async def test_repair_issue_deleted_when_device_disabled(
    hass: HomeAssistant,
    async_setup_sonos: Callable[[], Coroutine[Any, Any, None]],
    soco: SoCo,
    config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test disabling a speaker's device deletes its repair issue."""
    await async_setup_sonos()
    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)
    issue_id = f"{SUB_FAIL_ISSUE_ID}_{soco.uid}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, soco.uid), config_entry.entry_id
    )
    assert device is not None
    device_registry.async_update_device(
        device.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not issue_registry.async_get_issue(DOMAIN, issue_id)


async def test_event_during_subscribe_prevents_fallback(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    soco: SoCo,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an event arriving while subscriptions are pending stops fallback polling."""
    rendering_subscription: SonosMockSubscribe = (
        soco.renderingControl.subscribe.return_value
    )
    av_transport_subscription = soco.avTransport.subscribe.return_value

    async def subscribe_after_event(*args: Any, **kwargs: Any) -> SonosMockSubscribe:
        sub_callback = await rendering_subscription.wait_for_callback_to_be_set()
        sub_callback(
            SonosMockEvent(soco, soco.renderingControl, {"volume": {"Master": "30"}})
        )
        return av_transport_subscription

    soco.avTransport.subscribe.side_effect = subscribe_after_event

    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)

    speaker = config_entry.runtime_data.discovered[soco.uid]
    assert not speaker.subscriptions_failed
    assert not issue_registry.async_get_issue(DOMAIN, f"{SUB_FAIL_ISSUE_ID}_{soco.uid}")
