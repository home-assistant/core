"""Test the Grandstream Home device triggers."""

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import attr
from grandstream_home_api import (
    ACCESS_TYPE_DESCRIPTIONS,
    ACCESS_TYPE_SLUGS,
    ALARM_DESCRIPTIONS,
    ALERT_TYPE_SLUGS,
    DI_ACTIVE_LEVEL,
    DI_MODE_ALARM,
)
from probatio import Invalid
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_get_device_automations

from homeassistant.components import automation
from homeassistant.components.device_automation import (
    DeviceAutomationType,
    InvalidDeviceAutomationConfig,
)
from homeassistant.components.grandstream_home import device_trigger
from homeassistant.components.grandstream_home.const import (
    ALARM_EVENT_NAME,
    BIZ_EVENT_NAME,
    DOMAIN,
)
from homeassistant.components.grandstream_home.device_trigger import (
    _ALARM_CODES,
    _ALL_TRIGGER_TYPES,
    _DOOR_ACCESS_CODES,
    _FEATURE_TRIGGERS,
    DI_STATE_ACTIVE,
    DI_STATE_FIELD,
    DI_STATE_INACTIVE,
    TRIGGER_SCHEMA,
)
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.trigger import TriggerInfo
from homeassistant.setup import async_setup_component
from homeassistant.util.json import load_json

from . import init_integration


@pytest.fixture
async def device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gds_api: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> dr.DeviceEntry:
    """Set up the integration and return the registry device."""
    await init_integration(hass, mock_config_entry)

    entry_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_config_entry.unique_id), mock_config_entry.entry_id
    )
    assert entry_device is not None
    return entry_device


def trigger_config(device_id: str, trigger_type: str, **extra: Any) -> dict[str, Any]:
    """Build a device trigger automation config."""
    return {
        "platform": "device",
        "domain": DOMAIN,
        "device_id": device_id,
        "type": trigger_type,
        **extra,
    }


async def async_setup_trigger(
    hass: HomeAssistant,
    device_id: str,
    trigger_type: str,
    **extra: Any,
) -> None:
    """Set up an automation that calls test.automation for a device trigger."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": trigger_config(device_id, trigger_type, **extra),
                    "action": {
                        "service": "test.automation",
                        "data": {"where": trigger_type},
                    },
                }
            ]
        },
    )
    await hass.async_block_till_done()


def mock_trigger_info(hass: HomeAssistant) -> TriggerInfo:
    """Build the minimal trigger info the attach path reads from."""
    return {
        "platform_type": "device",
        "trigger_data": {"alias": "", "description": "", "homeassistant": hass},
    }


@pytest.mark.parametrize(
    ("entry_type", "product_model", "expected_present", "expected_absent"),
    [
        (
            "GSC",
            "GSC3560",
            {"power_insufficient", "call_key_pressed", "tamper", "door_opened_sip"},
            {
                "doorbell_pressed",
                "admin_key_pressed",
                "quick_key_1_pressed",
                "di_3_alarm",
                "door_opened_rfid",
                "hostage",
            },
        ),
        # GDS3727 lacks DI 3, duress, admin key, face and password unlock
        (
            "GDS",
            "GDS3727",
            {"doorbell_pressed", "di_1_alarm", "door_opened_rfid"},
            {
                "di_3_alarm",
                "hostage",
                "admin_key_pressed",
                "door_opened_face",
                "quick_key_1_pressed",
                "door_opened_common_password",
                "admin_auth_failure",
                "power_insufficient",
            },
        ),
        # GDS3726Q has quick keys but no doorbell, admin key or password unlock
        (
            "GDS",
            "GDS3726Q",
            {"quick_key_1_pressed", "di_3_doorbell", "door_opened_ble"},
            {
                "doorbell_pressed",
                "hostage",
                "admin_key_pressed",
                "door_opened_face",
                "door_opened_common_password",
                "power_insufficient",
            },
        ),
    ],
)
async def test_get_triggers(
    hass: HomeAssistant,
    mock_gds_api: MagicMock,
    device_registry: dr.DeviceRegistry,
    entry_type: str,
    product_model: str,
    expected_present: set[str],
    expected_absent: set[str],
) -> None:
    """Test the offered trigger list is filtered by type and capabilities."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=product_model,
        unique_id="ec:74:d7:97:53:c5",
        data={
            "host": "192.168.1.100",
            "username": "gdsha",
            "password": "password",
            "type": entry_type,
            "model": product_model,
            "port": 443,
            "verify_ssl": False,
            "webhook_id": "test-webhook-id",
        },
    )
    await init_integration(hass, entry)

    entry_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, entry.unique_id), entry.entry_id
    )
    assert entry_device is not None

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, entry_device.id
    )
    trigger_types = {trigger["type"] for trigger in triggers}

    assert expected_present <= trigger_types
    assert not expected_absent & trigger_types
    for trigger in triggers:
        assert trigger["device_id"] == entry_device.id
        assert trigger["domain"] == DOMAIN


async def test_get_triggers_default_features(
    hass: HomeAssistant, device: dr.DeviceEntry
) -> None:
    """Test the exact trigger set for a GDS entry with unknown model."""
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device.id
    )
    trigger_types = {trigger["type"] for trigger in triggers}

    # GDS devices have no call key or power alarm, and unknown models no quick keys
    assert trigger_types == (
        set(_ALL_TRIGGER_TYPES)
        - _FEATURE_TRIGGERS["has_call_key"]
        - _FEATURE_TRIGGERS["has_power_alarm"]
        - _FEATURE_TRIGGERS["has_quick_key"]
    )


@pytest.mark.parametrize("orphan_entry_id", [None, "nonexistent-entry"])
async def test_get_triggers_device_without_entry(
    hass: HomeAssistant,
    device: dr.DeviceEntry,
    device_registry: dr.DeviceRegistry,
    orphan_entry_id: str | None,
) -> None:
    """Test no triggers are offered when the owning config entry is gone."""
    device_registry._devices[device.id] = attr.evolve(
        device, config_entry_id=orphan_entry_id
    )

    assert await device_trigger.async_get_triggers(hass, device.id) == []


async def test_get_triggers_unknown_type(
    hass: HomeAssistant,
    mock_gds_api: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test no triggers are offered for a non GDS/GSC entry type."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Unknown",
        unique_id="aa:bb:cc:dd:ee:ff",
        data={
            "host": "192.168.1.100",
            "username": "gdsha",
            "password": "password",
            "type": "OTHER",
            "port": 443,
            "verify_ssl": False,
            "webhook_id": "test-webhook-id",
        },
    )
    await init_integration(hass, entry)

    entry_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, entry.unique_id), entry.entry_id
    )
    assert entry_device is not None

    assert await device_trigger.async_get_triggers(hass, entry_device.id) == []


async def test_get_triggers_gsc_unknown_model(
    hass: HomeAssistant,
    mock_gds_api: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a GSC camera never offers the door station features."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="GSC9999",
        unique_id="aa:bb:cc:dd:ee:ff",
        data={
            "host": "192.168.1.100",
            "username": "gdsha",
            "password": "password",
            "type": "GSC",
            "model": "GSC9999",
            "port": 443,
            "verify_ssl": False,
            "webhook_id": "test-webhook-id",
        },
    )
    await init_integration(hass, entry)

    entry_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, entry.unique_id), entry.entry_id
    )
    assert entry_device is not None

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, entry_device.id
    )
    trigger_types = {trigger["type"] for trigger in triggers}

    # A camera has no door station features, not even on an unknown model
    assert not trigger_types & {
        "doorbell_pressed",
        "admin_key_pressed",
        "quick_key_1_pressed",
        "di_3_alarm",
        "door_opened_rfid",
        "unauthorized_rfid",
        "door_opened_nfc",
        "door_opened_personal_password",
        "hostage",
    }
    assert {"call_key_pressed", "power_insufficient", "tamper"} <= trigger_types


async def test_none_existing_device(hass: HomeAssistant) -> None:
    """Test getting or attaching triggers for an unknown device raises."""
    config = trigger_config("non-existing-device-id", "tamper")

    with pytest.raises(InvalidDeviceAutomationConfig):
        await device_trigger.async_get_triggers(hass, "non-existing-device-id")

    with pytest.raises(InvalidDeviceAutomationConfig):
        await device_trigger.async_attach_trigger(
            hass, config, MagicMock(), mock_trigger_info(hass)
        )


async def test_get_trigger_capabilities_di(
    hass: HomeAssistant, device: dr.DeviceEntry
) -> None:
    """Test DI triggers expose the state extra field."""
    capabilities = await device_trigger.async_get_trigger_capabilities(
        hass, trigger_config(device.id, "di_1_alarm")
    )

    extra_fields = capabilities["extra_fields"]
    assert extra_fields({})[DI_STATE_FIELD] == DI_STATE_ACTIVE
    assert extra_fields({DI_STATE_FIELD: DI_STATE_INACTIVE})[DI_STATE_FIELD] == (
        DI_STATE_INACTIVE
    )
    with pytest.raises(Invalid):
        extra_fields({DI_STATE_FIELD: "bogus"})


@pytest.mark.parametrize(
    "trigger_type", ["doorbell_pressed", "tamper", "door_opened_rfid"]
)
async def test_get_trigger_capabilities_plain(
    hass: HomeAssistant, device: dr.DeviceEntry, trigger_type: str
) -> None:
    """Test non-DI triggers have no extra fields."""
    capabilities = await device_trigger.async_get_trigger_capabilities(
        hass, trigger_config(device.id, trigger_type)
    )
    assert capabilities == {}


@pytest.mark.parametrize("trigger_type", sorted(_ALL_TRIGGER_TYPES))
async def test_schema_accepts_all_trigger_types(trigger_type: str) -> None:
    """Test the trigger schema accepts every offered trigger."""
    config = TRIGGER_SCHEMA(trigger_config("some-id", trigger_type))
    assert config["type"] == trigger_type
    # DI state field defaults to active for every trigger
    assert config[DI_STATE_FIELD] == DI_STATE_ACTIVE


async def test_schema_rejects_unknown_trigger() -> None:
    """Test the trigger schema rejects an unknown trigger type."""
    with pytest.raises(Invalid):
        TRIGGER_SCHEMA(trigger_config("some-id", "not_a_trigger"))


@pytest.mark.parametrize(
    ("event_data", "should_fire"),
    [
        ({"accessType": "0"}, True),
        ({"accessType": "1"}, False),
        ({"type": "alert", "accessType": "0"}, False),
    ],
)
async def test_door_access_trigger(
    hass: HomeAssistant,
    device: dr.DeviceEntry,
    mock_config_entry: MockConfigEntry,
    service_calls: list[ServiceCall],
    event_data: dict[str, Any],
    should_fire: bool,
) -> None:
    """Test door_opened_rfid fires only on a matching access event."""
    await async_setup_trigger(hass, device.id, "door_opened_rfid")

    hass.bus.async_fire(
        ALARM_EVENT_NAME,
        {"type": "access", "config_entry_id": mock_config_entry.entry_id, **event_data},
    )
    await hass.async_block_till_done()

    assert len(service_calls) == int(should_fire)


async def test_door_opened_any(
    hass: HomeAssistant,
    device: dr.DeviceEntry,
    mock_config_entry: MockConfigEntry,
    service_calls: list[ServiceCall],
) -> None:
    """Test door_opened_any fires for every access type."""
    await async_setup_trigger(hass, device.id, "door_opened_any")

    for access_type in ("0", "7", "22"):
        hass.bus.async_fire(
            ALARM_EVENT_NAME,
            {
                "type": "access",
                "accessType": access_type,
                "config_entry_id": mock_config_entry.entry_id,
            },
        )
    await hass.async_block_till_done()

    assert len(service_calls) == 3


@pytest.mark.parametrize(
    ("event_data", "should_fire"),
    [
        ({"type": "alert", "alertType": "2"}, True),
        ({"type": "alert", "alertType": "3"}, False),
        ({"type": "access", "accessType": "2"}, False),
    ],
)
async def test_alarm_trigger(
    hass: HomeAssistant,
    device: dr.DeviceEntry,
    mock_config_entry: MockConfigEntry,
    service_calls: list[ServiceCall],
    event_data: dict[str, Any],
    should_fire: bool,
) -> None:
    """Test tamper fires only on the matching alert event."""
    await async_setup_trigger(hass, device.id, "tamper")

    hass.bus.async_fire(
        ALARM_EVENT_NAME,
        {"config_entry_id": mock_config_entry.entry_id, **event_data},
    )
    await hass.async_block_till_done()

    assert len(service_calls) == int(should_fire)


@pytest.mark.parametrize(
    ("trigger_type", "event_data", "should_fire"),
    [
        ("doorbell_pressed", {"bizType": "1"}, True),
        ("call_key_pressed", {"bizType": "1"}, True),
        ("admin_key_pressed", {"bizType": "1"}, False),
        ("admin_key_pressed", {"bizType": "2"}, True),
        ("quick_key_1_pressed", {"bizType": "3", "quickKeyId": "1"}, True),
        ("quick_key_1_pressed", {"bizType": "3", "quickKeyId": "2"}, False),
    ],
)
async def test_biz_button_triggers(
    hass: HomeAssistant,
    device: dr.DeviceEntry,
    mock_config_entry: MockConfigEntry,
    service_calls: list[ServiceCall],
    trigger_type: str,
    event_data: dict[str, Any],
    should_fire: bool,
) -> None:
    """Test key press triggers filter on bizType and key id."""
    await async_setup_trigger(hass, device.id, trigger_type)

    hass.bus.async_fire(
        BIZ_EVENT_NAME,
        {"type": "biz", "config_entry_id": mock_config_entry.entry_id, **event_data},
    )
    await hass.async_block_till_done()

    assert len(service_calls) == int(should_fire)


@pytest.mark.parametrize(
    ("trigger_type", "di_mode", "state", "wanted", "should_fire"),
    [
        ("di_1_alarm", 1, 1, "active", True),
        ("di_1_alarm", 1, 0, "active", False),
        ("di_1_alarm", 1, 0, "inactive", True),
        ("di_1_alarm", 1, 1, "inactive", False),
        ("di_1_alarm", 1, 1, "any", True),
        ("di_1_alarm", 1, 0, "any", True),
        # door state mode is active low
        ("di_1_door_sensor", 4, 0, "active", True),
        ("di_1_door_sensor", 4, 1, "active", False),
        ("di_2_open_signal", 2, 1, "active", True),
        # wrong wiring mode for the trigger
        ("di_2_open_signal", 1, 1, "active", False),
        ("di_3_doorbell", 5, 1, "active", True),
        # unusable level reports never fire
        ("di_1_alarm", 1, None, "active", False),
        ("di_1_alarm", 1, None, "any", False),
        # unparsable wiring mode reports never fire
        ("di_1_alarm", "bogus", 1, "active", False),
    ],
)
async def test_di_triggers(
    hass: HomeAssistant,
    device: dr.DeviceEntry,
    mock_config_entry: MockConfigEntry,
    service_calls: list[ServiceCall],
    trigger_type: str,
    di_mode: Any,
    state: int | None,
    wanted: str,
    should_fire: bool,
) -> None:
    """Test digital input triggers honour the wiring mode and state filter."""
    await async_setup_trigger(hass, device.id, trigger_type, **{DI_STATE_FIELD: wanted})

    data: dict[str, Any] = {
        "type": "biz",
        "bizType": "4",
        "diInputId": trigger_type.split("_")[1],
        "diMode": di_mode,
        "config_entry_id": mock_config_entry.entry_id,
    }
    if state is not None:
        data["diEventState"] = state

    hass.bus.async_fire(BIZ_EVENT_NAME, data)
    await hass.async_block_till_done()

    assert len(service_calls) == int(should_fire)


async def test_di_trigger_without_known_active_level_does_not_fire(
    hass: HomeAssistant,
    device: dr.DeviceEntry,
    mock_config_entry: MockConfigEntry,
    service_calls: list[ServiceCall],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test a DI trigger stays silent when the library has no active level."""
    monkeypatch.delitem(DI_ACTIVE_LEVEL, DI_MODE_ALARM)

    await async_setup_trigger(hass, device.id, "di_1_alarm")

    hass.bus.async_fire(
        BIZ_EVENT_NAME,
        {
            "type": "biz",
            "bizType": "4",
            "diInputId": "1",
            "diMode": DI_MODE_ALARM,
            "diEventState": 1,
            "config_entry_id": mock_config_entry.entry_id,
        },
    )
    await hass.async_block_till_done()

    assert not service_calls


@pytest.mark.parametrize(
    ("event_data", "should_fire"),
    [
        ({"mac": "00:0b:82:12:34:56"}, True),
        ({"mac": "00:0B:82:12:34:56"}, True),
        ({"mac": "aa:aa:aa:aa:aa:aa"}, False),
        ({}, False),
    ],
)
async def test_trigger_matches_by_mac_without_entry(
    hass: HomeAssistant,
    device: dr.DeviceEntry,
    service_calls: list[ServiceCall],
    event_data: dict[str, Any],
    should_fire: bool,
) -> None:
    """Test events without a config entry id fall back to MAC matching."""
    await async_setup_trigger(hass, device.id, "door_opened_rfid")

    hass.bus.async_fire(
        ALARM_EVENT_NAME,
        {"type": "access", "accessType": "0", **event_data},
    )
    await hass.async_block_till_done()

    assert len(service_calls) == int(should_fire)


@pytest.mark.parametrize(
    ("trigger_type", "event_name", "event_data"),
    [
        ("door_opened_rfid", ALARM_EVENT_NAME, {"type": "access", "accessType": "0"}),
        ("doorbell_pressed", BIZ_EVENT_NAME, {"type": "biz", "bizType": "1"}),
    ],
)
async def test_trigger_ignores_other_entry(
    hass: HomeAssistant,
    device: dr.DeviceEntry,
    service_calls: list[ServiceCall],
    trigger_type: str,
    event_name: str,
    event_data: dict[str, Any],
) -> None:
    """Test events owned by another config entry do not fire the trigger."""
    await async_setup_trigger(hass, device.id, trigger_type)

    hass.bus.async_fire(
        event_name,
        {"config_entry_id": "some-other-entry", **event_data},
    )
    await hass.async_block_till_done()

    assert not service_calls


async def test_trigger_device_without_mac(
    hass: HomeAssistant,
    device: dr.DeviceEntry,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    service_calls: list[ServiceCall],
) -> None:
    """Test a device without a MAC connection matches events on any MAC."""
    no_mac_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "no-mac-device")},
    )
    await async_setup_trigger(hass, no_mac_device.id, "doorbell_pressed")

    hass.bus.async_fire(
        BIZ_EVENT_NAME,
        {"type": "biz", "bizType": "1", "mac": "aa:aa:aa:aa:aa:aa"},
    )
    await hass.async_block_till_done()

    assert len(service_calls) == 1


def test_trigger_types_match_translations() -> None:
    """Test every offered trigger has a translation and no translations are unused."""
    strings = load_json(Path("homeassistant/components/grandstream_home/strings.json"))
    assert isinstance(strings, dict)
    device_automation = strings["device_automation"]
    assert isinstance(device_automation, dict)
    trigger_types = device_automation["trigger_type"]
    assert isinstance(trigger_types, dict)

    assert set(trigger_types) == _ALL_TRIGGER_TYPES


def test_trigger_codes_are_documented_by_the_api_library() -> None:
    """Test every protocol code used by a trigger is described by the API library."""
    assert set(_ALARM_CODES.values()) <= set(ALARM_DESCRIPTIONS)

    access_codes = {code for code in _DOOR_ACCESS_CODES.values() if code is not None}
    assert access_codes <= set(ACCESS_TYPE_DESCRIPTIONS)


def test_trigger_names_follow_the_api_library() -> None:
    """Test the trigger names are derived from the API library code tables."""
    assert set(_ALARM_CODES) == set(ALERT_TYPE_SLUGS.values())
    assert set(_DOOR_ACCESS_CODES) - {"door_opened_any"} == {
        f"door_opened_{slug}" for slug in ACCESS_TYPE_SLUGS.values()
    }
