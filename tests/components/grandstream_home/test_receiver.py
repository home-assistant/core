"""Test the Grandstream Home webhook receiver."""

from typing import Any

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.grandstream_home.const import (
    ALARM_EVENT_NAME,
    BIZ_EVENT_NAME,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

WEBHOOK_ID = "test-webhook-id"


async def async_post_webhook(client: Any, payload: Any, **kwargs: Any) -> Any:
    """Post a notification to the integration webhook."""
    return await client.post(f"/api/webhook/{WEBHOOK_ID}", json=payload, **kwargs)


@pytest.mark.usefixtures("mock_gds_api")
async def test_biz_event(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test a biz notification is dispatched as an event."""
    events = async_capture_events(hass, BIZ_EVENT_NAME)
    client = await hass_client_no_auth()

    response = await async_post_webhook(
        client,
        {
            "type": "biz",
            "bizType": "3",
            "mac": "00:0B:82:12:34:56",
            "detailMap": {"quickKeyId": "2"},
        },
    )
    await hass.async_block_till_done()

    assert response.status == 200
    assert await response.json() == {"success": True, "processed": 1}
    assert len(events) == 1
    assert events[0].data["bizType"] == "3"
    assert events[0].data["quickKeyId"] == "2"
    assert events[0].data["config_entry_id"] == init_integration.entry_id


@pytest.mark.usefixtures("mock_gds_api")
async def test_di_doorbell_adds_call_event(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test a DI wired as doorbell call also reports a plain doorbell event."""
    events = async_capture_events(hass, BIZ_EVENT_NAME)
    client = await hass_client_no_auth()

    response = await async_post_webhook(
        client,
        {
            "type": "biz",
            "bizType": "4",
            "detailMap": {"diInputId": "1", "diMode": 5, "diEventState": 1},
        },
    )
    await hass.async_block_till_done()

    assert response.status == 200
    assert await response.json() == {"success": True, "processed": 2}
    assert [event.data["bizType"] for event in events] == ["4", "1"]
    assert events[0].data["diMode"] == 5
    assert all(
        event.data["config_entry_id"] == init_integration.entry_id for event in events
    )


@pytest.mark.usefixtures("mock_gds_api")
async def test_access_event(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test an access notification is dispatched with parsed details."""
    events = async_capture_events(hass, ALARM_EVENT_NAME)
    client = await hass_client_no_auth()

    response = await async_post_webhook(
        client,
        {
            "type": "access",
            "mac": "00:0B:82:12:34:56",
            "eventDetails": [
                {
                    "eventTime": "1755129600000",
                    "eventMessage": "open",
                    "data": {"accessType": 0, "accessUserName": "John"},
                }
            ],
        },
    )
    await hass.async_block_till_done()

    assert response.status == 200
    assert await response.json() == {"success": True, "processed": 1}
    assert len(events) == 1
    data = events[0].data
    assert data["type"] == "access"
    assert data["accessType"] == "0"
    assert data["accessUserName"] == "John"
    assert data["info"] == "open"
    assert data["config_entry_id"] == init_integration.entry_id


@pytest.mark.usefixtures("mock_gds_api")
async def test_alert_event(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test an alert notification carries the mapped description."""
    events = async_capture_events(hass, ALARM_EVENT_NAME)
    client = await hass_client_no_auth()

    response = await async_post_webhook(
        client,
        {
            "type": "alert",
            "eventDetails": [{"eventCode": "2", "data": {"alertType": 2}}],
        },
    )
    await hass.async_block_till_done()

    assert response.status == 200
    assert len(events) == 1
    assert events[0].data["alertType"] == "2"
    assert events[0].data["event_description"] == "Tamper alarm"


@pytest.mark.usefixtures("mock_gds_api")
async def test_form_encoded_event(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test a form encoded biz notification is processed."""
    events = async_capture_events(hass, BIZ_EVENT_NAME)
    client = await hass_client_no_auth()

    response = await client.post(
        f"/api/webhook/{WEBHOOK_ID}",
        data={"bizType": "1"},
    )
    await hass.async_block_till_done()

    assert response.status == 200
    assert len(events) == 1
    assert events[0].data["bizType"] == "1"


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({}, {"success": False, "error": "No data provided"}),
        ({"foo": "bar"}, {"success": False, "error": "Invalid event format"}),
        (
            {"type": "biz", "eventDetails": [{"no_biz": 1}]},
            {"success": False, "error": "Invalid event format"},
        ),
        (
            {"type": "access", "eventDetails": []},
            {"success": False, "error": "Invalid event format"},
        ),
        (
            {"type": "alert", "eventDetails": ["not-a-dict"]},
            {"success": False, "error": "Invalid event format"},
        ),
    ],
)
@pytest.mark.usefixtures("mock_gds_api")
async def test_bad_payloads(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
    payload: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    """Test malformed notifications are rejected without firing events."""
    alarm_events = async_capture_events(hass, ALARM_EVENT_NAME)
    biz_events = async_capture_events(hass, BIZ_EVENT_NAME)
    client = await hass_client_no_auth()

    response = await async_post_webhook(client, payload)
    await hass.async_block_till_done()

    assert response.status == 400
    assert await response.json() == expected
    assert not biz_events
    assert not alarm_events


@pytest.mark.usefixtures("mock_gds_api")
async def test_empty_json_body(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test an empty body with a JSON content type is rejected."""
    client = await hass_client_no_auth()

    response = await client.post(
        f"/api/webhook/{WEBHOOK_ID}",
        headers={"Content-Type": "application/json"},
        data=b"",
    )
    await hass.async_block_till_done()

    assert response.status == 400
    assert await response.json() == {"success": False, "error": "No data provided"}


@pytest.mark.usefixtures("mock_gds_api")
async def test_invalid_json_body(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test a malformed JSON body is rejected without raising."""
    events = async_capture_events(hass, BIZ_EVENT_NAME)
    client = await hass_client_no_auth()

    response = await client.post(
        f"/api/webhook/{WEBHOOK_ID}",
        headers={"Content-Type": "application/json"},
        data=b"{not json",
    )
    await hass.async_block_till_done()

    assert response.status == 400
    assert await response.json() == {"success": False, "error": "No data provided"}
    assert not events


@pytest.mark.usefixtures("mock_gds_api")
async def test_webhook_unregistered_on_unload(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test no events are fired once the entry is unloaded."""
    events = async_capture_events(hass, BIZ_EVENT_NAME)
    assert await hass.config_entries.async_unload(init_integration.entry_id)
    assert init_integration.state is ConfigEntryState.NOT_LOADED

    client = await hass_client_no_auth()
    # unregistered webhooks are answered with a bare 200 and never handled
    response = await async_post_webhook(client, {"type": "biz", "bizType": "1"})
    await hass.async_block_till_done()

    assert response.status == 200
    assert not events
