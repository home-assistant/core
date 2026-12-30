"""Test the Grandstream Home event platform."""

from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from grandstream_home_api import NOTIFICATION_ALARM, NOTIFICATION_BIZ
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.grandstream_home.const import (
    COORDINATOR_UPDATE_INTERVAL,
    SIGNAL_NOTIFICATION,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send

from . import setup_with_selected_platforms

DOOR_ACCESS_ENTITY = "event.gds3710_ec74d79753c5_door_access"
ALARM_ENTITY = "event.gds3710_ec74d79753c5_alarm"
KEY_PRESS_ENTITY = "event.gds3710_ec74d79753c5_key_press"
DIGITAL_INPUT_ENTITY = "event.gds3710_ec74d79753c5_digital_input"


def _fire_access(
    hass: HomeAssistant,
    entry_id: str,
    access_type: str = "0",
    **extra: Any,
) -> None:
    """Send an access notification for a config entry."""
    async_dispatcher_send(
        hass,
        f"{SIGNAL_NOTIFICATION}_{entry_id}",
        NOTIFICATION_ALARM,
        {
            "type": "access",
            "mac": "00:0B:82:12:34:56",
            "accessType": access_type,
            **extra,
        },
    )


def _fire_alert(
    hass: HomeAssistant, entry_id: str, alert_type: str = "2", **extra: Any
) -> None:
    """Send an alarm notification for a config entry."""
    async_dispatcher_send(
        hass,
        f"{SIGNAL_NOTIFICATION}_{entry_id}",
        NOTIFICATION_ALARM,
        {
            "type": "alert",
            "alertType": alert_type,
            "mac": "00:0B:82:12:34:56",
            **extra,
        },
    )


def _fire_biz(hass: HomeAssistant, entry_id: str, biz_type: str, **extra: Any) -> None:
    """Send a business notification for a config entry."""
    async_dispatcher_send(
        hass,
        f"{SIGNAL_NOTIFICATION}_{entry_id}",
        NOTIFICATION_BIZ,
        {
            "type": "biz",
            "bizType": biz_type,
            "mac": "00:0B:82:12:34:56",
            **extra,
        },
    )


def _event_types(hass: HomeAssistant, entity_id: str) -> list[str]:
    """Return the event types of an event entity."""
    state = hass.states.get(entity_id)
    assert state is not None
    return state.attributes["event_types"]


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_gds_api")
async def test_events(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the event entities."""
    await setup_with_selected_platforms(hass, mock_config_entry, [Platform.EVENT])

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_gds_api")
async def test_event_entities_created(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test the event entities are created with their event types."""
    assert "rfid" in _event_types(hass, DOOR_ACCESS_ENTITY)
    assert "tamper" in _event_types(hass, ALARM_ENTITY)
    assert "doorbell" in _event_types(hass, KEY_PRESS_ENTITY)
    assert "di_1_open_signal_active" in _event_types(hass, DIGITAL_INPUT_ENTITY)


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_gds_api")
async def test_door_access_event(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test an access notification updates the door access event entity."""
    _fire_access(
        hass,
        init_integration.entry_id,
        access_type="0",
        accessUserName="John",
        accessUserId="12",
    )
    await hass.async_block_till_done()

    state = hass.states.get(DOOR_ACCESS_ENTITY)
    assert state is not None
    assert state.attributes["event_type"] == "rfid"
    assert state.attributes["access_user_name"] == "John"
    assert state.attributes["access_user_id"] == "12"


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_gds_api")
async def test_alarm_event(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test an alarm notification updates the alarm event entity."""
    _fire_alert(hass, init_integration.entry_id, alert_type="2", info="Tamper")
    await hass.async_block_till_done()

    state = hass.states.get(ALARM_ENTITY)
    assert state is not None
    assert state.attributes["event_type"] == "tamper"
    assert state.attributes["message"] == "Tamper"


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_gds_api")
@pytest.mark.parametrize(
    ("biz_type", "extra", "event_type"),
    [
        ("1", {}, "doorbell"),
        ("2", {}, "admin_key"),
        ("3", {"quickKeyId": "2"}, "quick_key_2"),
    ],
)
async def test_key_press_event(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    biz_type: str,
    extra: dict[str, Any],
    event_type: str,
) -> None:
    """Test a key press notification updates the key press event entity."""
    _fire_biz(hass, init_integration.entry_id, biz_type, **extra)
    await hass.async_block_till_done()

    state = hass.states.get(KEY_PRESS_ENTITY)
    assert state is not None
    assert state.attributes["event_type"] == event_type


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_gds_api")
async def test_quick_key_event_attribute(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test the pressed quick key is reported as an attribute."""
    _fire_biz(hass, init_integration.entry_id, "3", quickKeyId="2")
    await hass.async_block_till_done()

    state = hass.states.get(KEY_PRESS_ENTITY)
    assert state is not None
    assert state.attributes["quick_key_id"] == "2"


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_gds_api")
@pytest.mark.parametrize(
    ("di_mode", "di_state", "event_type"),
    [
        (2, 1, "di_1_open_signal_active"),
        (2, 0, "di_1_open_signal_inactive"),
        (5, 1, "di_1_doorbell_active"),
    ],
)
async def test_digital_input_event(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    di_mode: int,
    di_state: int,
    event_type: str,
) -> None:
    """Test a digital input notification updates the digital input event entity."""
    _fire_biz(
        hass,
        init_integration.entry_id,
        "4",
        diInputId="1",
        diMode=di_mode,
        diEventState=di_state,
    )
    await hass.async_block_till_done()

    state = hass.states.get(DIGITAL_INPUT_ENTITY)
    assert state is not None
    assert state.attributes["event_type"] == event_type
    assert state.attributes["port"] == "1"
    assert state.attributes["active"] is (di_state == 1)


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_gds_api")
async def test_notification_of_other_entry_is_ignored(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test a notification of another device does not update the entity."""
    _fire_access(hass, "other-entry-id")
    await hass.async_block_till_done()

    state = hass.states.get(DOOR_ACCESS_ENTITY)
    assert state is not None
    assert state.attributes.get("event_type") is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_gds_api")
async def test_unknown_event_type_is_ignored(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test a notification with an unknown event type does not update the entity."""
    _fire_access(hass, init_integration.entry_id, access_type="99")
    await hass.async_block_till_done()

    state = hass.states.get(DOOR_ACCESS_ENTITY)
    assert state is not None
    assert state.attributes.get("event_type") is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_gds_api")
async def test_digital_input_without_mode_is_ignored(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test a digital input notification without a known mode is ignored."""
    _fire_biz(hass, init_integration.entry_id, "4", diInputId="1", diEventState=1)
    await hass.async_block_till_done()

    state = hass.states.get(DIGITAL_INPUT_ENTITY)
    assert state is not None
    assert state.attributes.get("event_type") is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_gds_api")
async def test_event_entities_removed_on_unload(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test the event entities are unavailable once the entry is unloaded."""
    assert await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(DOOR_ACCESS_ENTITY)
    assert state is not None
    assert state.state == "unavailable"


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_gds_api")
@pytest.mark.parametrize(
    ("device_type", "product_model", "expected", "unexpected"),
    [
        (
            "GDS",
            "GDS3726Q",
            "quick_key_1",
            "doorbell",
        ),
        (
            "GDS",
            "GDS3727",
            "doorbell",
            "di_3_open_signal_active",
        ),
        (
            "GSC",
            "GSC3560",
            "call_key",
            "admin_key",
        ),
        (
            "GDS",
            "GDS3722",
            "indoor_unit_remote",
            "indoor_unit",
        ),
        (
            "GDS",
            "GDS3722",
            "di_1_alarm_active",
            "di_1_doorbell_active",
        ),
        (
            "GDS",
            "GDS3726Q",
            "di_1_quick_key_1_active",
            "di_1_doorbell_active",
        ),
        (
            "GDS",
            "GDS3725",
            "di_1_doorbell_active",
            "di_1_quick_key_1_active",
        ),
        (
            "GSC",
            "GSC3560",
            "di_1_alarm_active",
            "di_1_doorbell_active",
        ),
        (
            "GDS",
            "GDS3722",
            "di_2_alarm_active",
            "sip",
        ),
        (
            "GDS",
            "GDS3725",
            "sip",
            "di_1_quick_key_1_active",
        ),
    ],
)
async def test_event_types_follow_the_device_capabilities(
    hass: HomeAssistant,
    device_type: str,
    product_model: str,
    expected: str,
    unexpected: str,
) -> None:
    """Test the event types match the capabilities of the device model."""
    entry = MockConfigEntry(
        domain="grandstream_home",
        title=product_model,
        unique_id="aa:bb:cc:dd:ee:ff",
        minor_version=2,
        data={
            "host": "192.168.1.100",
            "username": "gdsha",
            "password": "password",
            "type": device_type,
            "model": product_model,
            "port": 443,
            "verify_ssl": False,
            "webhook_id": "test-webhook-id",
        },
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    slug = product_model.lower()
    all_event_types = {
        *_event_types(hass, f"event.{slug}_door_access"),
        *_event_types(hass, f"event.{slug}_alarm"),
        *_event_types(hass, f"event.{slug}_key_press"),
        *_event_types(hass, f"event.{slug}_digital_input"),
    }

    assert expected in all_event_types
    assert unexpected not in all_event_types


async def _async_setup_model_entry(
    hass: HomeAssistant, device_type: str, product_model: str
) -> MockConfigEntry:
    """Set up a config entry for a specific product model."""
    entry = MockConfigEntry(
        domain="grandstream_home",
        title=product_model,
        unique_id="aa:bb:cc:dd:ee:ff",
        minor_version=2,
        data={
            "host": "192.168.1.100",
            "username": "gdsha",
            "password": "password",
            "type": device_type,
            "model": product_model,
            "port": 443,
            "verify_ssl": False,
            "webhook_id": "test-webhook-id",
        },
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_gds_api")
@pytest.mark.parametrize("di_mode", [6, 7, 8, 9])
@pytest.mark.parametrize(
    ("di_state", "state_name", "active"),
    [(1, "active", True), (0, "inactive", False)],
)
async def test_digital_input_quick_key_call_event(
    hass: HomeAssistant,
    di_mode: int,
    di_state: int,
    state_name: str,
    active: bool,
) -> None:
    """Test digital input quick key call modes update the event entity."""
    entry = await _async_setup_model_entry(hass, "GDS", "GDS3726Q")
    entity_id = "event.gds3726q_digital_input"

    _fire_biz(
        hass,
        entry.entry_id,
        "4",
        diInputId="2",
        diMode=di_mode,
        diEventState=di_state,
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    key_id = di_mode - 5
    assert state.attributes["event_type"] == f"di_2_quick_key_{key_id}_{state_name}"
    assert state.attributes["mode"] == f"quick_key_{key_id}"
    assert state.attributes["port"] == "2"
    assert state.attributes["active"] is active


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_gds_api")
@pytest.mark.parametrize(
    ("payload", "entity_id", "expected_event_type"),
    [
        pytest.param(
            {
                "type": "access",
                "mac": "00:0B:82:12:34:56",
                "eventDetails": [{"data": {"accessType": 0}, "eventMessage": "RFID"}],
            },
            DOOR_ACCESS_ENTITY,
            "rfid",
            id="access",
        ),
        pytest.param(
            {
                "type": "alert",
                "mac": "00:0B:82:12:34:56",
                "eventDetails": [{"data": {"alertType": 2}, "eventMessage": "Tamper"}],
            },
            ALARM_ENTITY,
            "tamper",
            id="alarm",
        ),
        pytest.param(
            {
                "type": "biz",
                "bizType": "3",
                "mac": "00:0B:82:12:34:56",
                "detailMap": {"quickKeyId": "2"},
            },
            KEY_PRESS_ENTITY,
            "quick_key_2",
            id="key-press",
        ),
        pytest.param(
            {
                "type": "biz",
                "bizType": "4",
                "mac": "00:0B:82:12:34:56",
                "detailMap": {"diInputId": "1", "diMode": 2, "diEventState": 1},
            },
            DIGITAL_INPUT_ENTITY,
            "di_1_open_signal_active",
            id="digital-input",
        ),
        pytest.param(
            {
                "type": "biz",
                "bizType": "4",
                "mac": "00:0B:82:12:34:56",
                "detailMap": {"diInputId": "1", "diMode": 6, "diEventState": 1},
            },
            DIGITAL_INPUT_ENTITY,
            "di_1_quick_key_1_active",
            id="digital-input-quick-key",
        ),
    ],
)
async def test_notification_through_registered_webhook(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
    payload: dict[str, Any],
    entity_id: str,
    expected_event_type: str,
) -> None:
    """Test a raw webhook payload updates the entity via the registered webhook."""
    client = await hass_client_no_auth()

    response = await client.post(
        f"/api/webhook/{init_integration.data['webhook_id']}", json=payload
    )
    await hass.async_block_till_done()

    assert response.status == 200
    assert (await response.json())["success"] is True
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["event_type"] == expected_event_type


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_gds_api")
async def test_doorbell_digital_input_ignored_without_doorbell_key(
    hass: HomeAssistant,
) -> None:
    """Test doorbell DI notifications are ignored on a model without doorbell."""
    entry = await _async_setup_model_entry(hass, "GDS", "GDS3726Q")
    entity_id = "event.gds3726q_digital_input"

    _fire_biz(hass, entry.entry_id, "4", diInputId="1", diMode=5, diEventState=1)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes.get("event_type") is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_gds_api")
async def test_event_types_without_a_known_model(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test a device without a model keeps every event type of its device type."""
    event_types = _event_types(hass, KEY_PRESS_ENTITY)

    assert "doorbell" in event_types
    assert "admin_key" in event_types
    assert "quick_key_1" in event_types
    assert "call_key" not in event_types


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_gds_api")
async def test_notification_after_a_failed_status_update(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a notification is reported even when the status polling failed."""
    with patch(
        "homeassistant.components.grandstream_home.coordinator.fetch_gds_status",
        side_effect=OSError("Connection refused"),
    ):
        freezer.tick(COORDINATOR_UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert init_integration.runtime_data.coordinator.last_update_success is False

    _fire_access(hass, init_integration.entry_id, access_type="0")
    await hass.async_block_till_done()

    state = hass.states.get(DOOR_ACCESS_ENTITY)
    assert state is not None
    assert state.state != "unavailable"
    assert state.attributes["event_type"] == "rfid"
