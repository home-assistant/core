"""Test the Grandstream Home webhook receiver."""

from collections.abc import Iterator
from typing import Any

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.grandstream_home.const import SIGNAL_NOTIFICATION
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

WEBHOOK_ID = "test-webhook-id"


@pytest.fixture
def notifications(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> Iterator[list[tuple[str, dict[str, Any]]]]:
    """Capture the notifications the receiver hands to the event entities."""
    received: list[tuple[str, dict[str, Any]]] = []

    # Without @callback the job runs in the executor, so appends can race out of order.
    @callback
    def record_notification(kind: str, data: dict[str, Any]) -> None:
        received.append((kind, data))

    unsubscribe = async_dispatcher_connect(
        hass,
        f"{SIGNAL_NOTIFICATION}_{init_integration.entry_id}",
        record_notification,
    )
    yield received
    unsubscribe()


async def async_post_webhook(client: Any, payload: Any, **kwargs: Any) -> Any:
    """Post a notification to the integration webhook."""
    return await client.post(f"/api/webhook/{WEBHOOK_ID}", json=payload, **kwargs)


async def test_biz_event(
    hass: HomeAssistant,
    notifications: list[tuple[str, dict[str, Any]]],
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test a biz notification is dispatched to the entities."""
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
    assert [kind for kind, _ in notifications] == ["biz"]
    assert notifications[0][1]["bizType"] == "3"
    assert notifications[0][1]["quickKeyId"] == "2"


async def test_di_doorbell_adds_call_event(
    hass: HomeAssistant,
    notifications: list[tuple[str, dict[str, Any]]],
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test a DI wired as doorbell call also reports a plain doorbell event."""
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
    assert [kind for kind, _ in notifications] == ["biz", "biz"]
    assert [data["bizType"] for _, data in notifications] == ["4", "1"]
    assert notifications[0][1]["diMode"] == 5


async def test_access_event(
    hass: HomeAssistant,
    notifications: list[tuple[str, dict[str, Any]]],
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test an access notification is dispatched with parsed details."""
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
    assert len(notifications) == 1
    kind, data = notifications[0]
    assert kind == "alarm"
    assert data["type"] == "access"
    assert data["accessType"] == "0"
    assert data["accessUserName"] == "John"
    assert data["info"] == "open"


async def test_alert_event(
    hass: HomeAssistant,
    notifications: list[tuple[str, dict[str, Any]]],
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test an alert notification carries the mapped description."""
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
    assert len(notifications) == 1
    kind, data = notifications[0]
    assert kind == "alarm"
    assert data["alertType"] == "2"
    assert data["event_description"] == "Tamper alarm"


async def test_form_encoded_event(
    hass: HomeAssistant,
    notifications: list[tuple[str, dict[str, Any]]],
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test a form encoded biz notification is processed."""
    client = await hass_client_no_auth()

    response = await client.post(
        f"/api/webhook/{WEBHOOK_ID}",
        data={"bizType": "1"},
    )
    await hass.async_block_till_done()

    assert response.status == 200
    assert len(notifications) == 1
    assert notifications[0][1]["bizType"] == "1"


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
async def test_bad_payloads(
    hass: HomeAssistant,
    notifications: list[tuple[str, dict[str, Any]]],
    hass_client_no_auth: ClientSessionGenerator,
    payload: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    """Test malformed notifications are rejected without dispatching anything."""
    client = await hass_client_no_auth()

    response = await async_post_webhook(client, payload)
    await hass.async_block_till_done()

    assert response.status == 400
    assert await response.json() == expected
    assert not notifications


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


async def test_invalid_json_body(
    hass: HomeAssistant,
    notifications: list[tuple[str, dict[str, Any]]],
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test a malformed JSON body is rejected without raising."""
    client = await hass_client_no_auth()

    response = await client.post(
        f"/api/webhook/{WEBHOOK_ID}",
        headers={"Content-Type": "application/json"},
        data=b"{not json",
    )
    await hass.async_block_till_done()

    assert response.status == 400
    assert await response.json() == {"success": False, "error": "No data provided"}
    assert not notifications


async def test_webhook_unregistered_on_unload(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    notifications: list[tuple[str, dict[str, Any]]],
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test no notification is handed to the entities once the entry is unloaded."""
    assert await hass.config_entries.async_unload(init_integration.entry_id)
    assert init_integration.state is ConfigEntryState.NOT_LOADED

    client = await hass_client_no_auth()
    # unregistered webhooks are answered with a bare 200 and never handled
    response = await async_post_webhook(client, {"type": "biz", "bizType": "1"})
    await hass.async_block_till_done()

    assert response.status == 200
    assert not notifications
