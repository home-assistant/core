"""Provides device automations for Grandstream Home."""

from typing import Any

from grandstream_home_api import (
    ACCESS_TYPE_SLUGS,
    ALERT_TYPE_SLUGS,
    BIZ_TYPE_ADMIN_KEY,
    BIZ_TYPE_DI_STATE,
    BIZ_TYPE_DOORBELL,
    BIZ_TYPE_QUICK_KEY,
    DEFAULT_DEVICE_FEATURES,
    DEVICE_CAPABILITIES,
    DEVICE_TYPE_FLAG_OVERRIDES,
    DEVICE_TYPE_GDS,
    DEVICE_TYPE_GSC,
    DI_ACTIVE_LEVEL,
    DI_INPUT_IDS,
    DI_MODE_SLUGS,
    EVENT_TYPE_ACCESS,
    EVENT_TYPE_ALERT,
    FIELD_ACCESS_TYPE,
    FIELD_ALERT_TYPE,
    FIELD_BIZ_TYPE,
    FIELD_DI_INPUT_ID,
    FIELD_DI_MODE,
    FIELD_QUICK_KEY_ID,
    QUICK_KEY_IDS,
    as_int,
    parse_di_level,
)
import probatio

from homeassistant.components.device_automation import (
    DEVICE_TRIGGER_BASE_SCHEMA,
    InvalidDeviceAutomationConfig,
)
from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_DOMAIN,
    CONF_MODEL,
    CONF_PLATFORM,
    CONF_TYPE,
)
from homeassistant.core import CALLBACK_TYPE, Event, HassJob, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, format_mac
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.helpers.trigger import TriggerActionType, TriggerInfo
from homeassistant.helpers.typing import ConfigType

from .const import ALARM_EVENT_NAME, BIZ_EVENT_NAME, DOMAIN

DI_STATE_FIELD = "di_state"

DI_STATE_ACTIVE = "active"
DI_STATE_INACTIVE = "inactive"
DI_STATE_ANY = "any"

# trigger name -> alertType in grandstream_alarm events with type="alert"
_ALARM_CODES: dict[str, str] = {slug: code for code, slug in ALERT_TYPE_SLUGS.items()}

# trigger name -> accessType in grandstream_alarm events with type="access"
# None means match any access type
_DOOR_ACCESS_CODES: dict[str, str | None] = {
    "door_opened_any": None,
    **{f"door_opened_{slug}": code for code, slug in ACCESS_TYPE_SLUGS.items()},
}

# trigger name -> (bizType, (key_field, key_value) | None, di_mode)
_BIZ_CONFIGS: dict[str, tuple[str, tuple[str, str] | None, int | None]] = {
    "doorbell_pressed": (BIZ_TYPE_DOORBELL, None, None),
    "call_key_pressed": (BIZ_TYPE_DOORBELL, None, None),
    "admin_key_pressed": (BIZ_TYPE_ADMIN_KEY, None, None),
    **{
        f"quick_key_{key_id}_pressed": (
            BIZ_TYPE_QUICK_KEY,
            (FIELD_QUICK_KEY_ID, str(key_id)),
            None,
        )
        for key_id in QUICK_KEY_IDS
    },
    **{
        f"di_{port}_{mode_name}": (
            BIZ_TYPE_DI_STATE,
            (FIELD_DI_INPUT_ID, str(port)),
            di_mode,
        )
        for port in DI_INPUT_IDS
        for mode_name, di_mode in DI_MODE_SLUGS.items()
    },
}

# feature flag -> triggers to hide when flag is False
_FEATURE_TRIGGERS: dict[str, frozenset[str]] = {
    "has_di_3": frozenset(f"di_3_{mode}" for mode in DI_MODE_SLUGS),
    "has_doorbell_key": frozenset({"doorbell_pressed"}),
    "has_admin_key": frozenset({"admin_key_pressed"}),
    "has_quick_key": frozenset(
        f"quick_key_{key_id}_pressed" for key_id in QUICK_KEY_IDS
    ),
    "has_qr_code_unlock": frozenset({"door_opened_qrcode", "door_opened_guest_qrcode"}),
    "has_bluetooth": frozenset({"door_opened_ble"}),
    "has_nfc": frozenset({"door_opened_nfc"}),
    "has_rfid": frozenset({"door_opened_rfid", "unauthorized_rfid"}),
    "has_duress_alarm": frozenset({"hostage"}),
    "has_anti_tamper": frozenset({"tamper"}),
    "has_person_stay_alarm": frozenset({"personnel_intrusion"}),
    "has_security_mode": frozenset({"safe_room_alarm"}),
    "has_password_unlock": frozenset(
        {
            "door_opened_common_password",
            "door_opened_personal_password",
            "door_opened_temp_password",
            "door_opened_card_password",
            "keypad_error",
        }
    ),
    "has_face_recognition": frozenset(
        {
            "door_opened_face",
            "door_opened_password_face",
            "door_opened_card_face",
            "door_opened_face_password",
            "door_opened_face_card",
        }
    ),
    "has_admin_auth_failure_alarm": frozenset({"admin_auth_failure"}),
    "has_call_key": frozenset({"call_key_pressed"}),
    "has_power_alarm": frozenset({"power_insufficient"}),
}

# All trigger names offered before per-device filtering
_ALL_TRIGGER_TYPES: frozenset[str] = frozenset(
    {*_ALARM_CODES, *_DOOR_ACCESS_CODES, *_BIZ_CONFIGS}
)

TRIGGER_SCHEMA = DEVICE_TRIGGER_BASE_SCHEMA.extend(
    {
        probatio.Required(CONF_TYPE): probatio.In(_ALL_TRIGGER_TYPES),
        probatio.Optional(DI_STATE_FIELD, default=DI_STATE_ACTIVE): probatio.In(
            (DI_STATE_ACTIVE, DI_STATE_INACTIVE, DI_STATE_ANY)
        ),
    }
)


def _get_device_mac(device: dr.DeviceEntry) -> str | None:
    """Return the normalised MAC address from device registry connections."""
    for conn_type, conn_value in device.connections:
        if conn_type == CONNECTION_NETWORK_MAC:
            return format_mac(conn_value)
    return None


def _get_entry_data(
    hass: HomeAssistant, device: dr.DeviceEntry
) -> tuple[str | None, str | None]:
    """Return (device_type, product_model) from the owning config entry."""
    entry_id = device.config_entry_id
    if entry_id is None:
        return None, None
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None:
        return None, None
    return entry.data.get(CONF_TYPE), entry.data.get(CONF_MODEL)


def _get_available_triggers(device_type: str, product_model: str | None) -> set[str]:
    """Return the set of trigger names valid for this device."""
    triggers = set(_ALL_TRIGGER_TYPES)

    if device_type not in (DEVICE_TYPE_GDS, DEVICE_TYPE_GSC):
        return set()

    # Copy the library tables; the type overrides below must not mutate them
    features = dict(
        DEVICE_CAPABILITIES.get(product_model or "", DEFAULT_DEVICE_FEATURES)
    )
    features.update(DEVICE_TYPE_FLAG_OVERRIDES.get(device_type, {}))

    for flag, flag_triggers in _FEATURE_TRIGGERS.items():
        if not features.get(flag, False):
            triggers -= flag_triggers

    return triggers


@callback
def _matches_source(
    data: dict[str, Any], expected_mac: str | None, expected_entry_id: str | None
) -> bool:
    """Route an event to the device owning it, preferring the config entry id."""
    entry_id = data.get("config_entry_id")
    if entry_id is not None:
        return entry_id == expected_entry_id
    if not expected_mac:
        return True
    event_mac = data.get("mac")
    if not event_mac:
        return False
    return format_mac(event_mac) == expected_mac


@callback
def _async_fire_trigger(
    hass: HomeAssistant,
    job: HassJob,
    base: dict[str, Any],
    event: Event,
    trigger_type: str,
    extra: dict[str, Any] | None = None,
) -> None:
    """Run the automation action with correct trigger data."""
    desc: dict[str, Any] = {
        **base,
        "platform": "device",
        "type": trigger_type,
        "event": event,
        "description": f"Grandstream {trigger_type}",
    }
    if extra:
        desc.update(extra)
    hass.async_run_hass_job(job, {"trigger": desc}, event.context)


@callback
def _async_attach_alarm_trigger(
    hass: HomeAssistant,
    job: HassJob,
    base: dict[str, Any],
    trigger_type: str,
    expected_mac: str | None,
    expected_entry_id: str | None,
) -> CALLBACK_TYPE:
    """Attach a trigger listening on grandstream_alarm."""
    is_access = trigger_type in _DOOR_ACCESS_CODES

    @callback
    def listener(event: Event) -> None:
        data: dict[str, Any] = event.data  # type: ignore[assignment]
        if not _matches_source(data, expected_mac, expected_entry_id):
            return
        if is_access:
            if data.get("type") != EVENT_TYPE_ACCESS:
                return
            wanted = _DOOR_ACCESS_CODES[trigger_type]
            if wanted is not None and str(data.get(FIELD_ACCESS_TYPE)) != wanted:
                return
        else:
            if data.get("type") != EVENT_TYPE_ALERT:
                return
            if str(data.get(FIELD_ALERT_TYPE)) != _ALARM_CODES[trigger_type]:
                return
        _async_fire_trigger(hass, job, base, event, trigger_type)

    return hass.bus.async_listen(ALARM_EVENT_NAME, listener)


@callback
def _async_attach_biz_trigger(
    hass: HomeAssistant,
    job: HassJob,
    base: dict[str, Any],
    trigger_type: str,
    expected_mac: str | None,
    expected_entry_id: str | None,
    wanted_state: str,
) -> CALLBACK_TYPE:
    """Attach a trigger listening on grandstream_biz."""
    biz_type, key_filter, di_mode = _BIZ_CONFIGS[trigger_type]

    @callback
    def listener(event: Event) -> None:
        data: dict[str, Any] = event.data  # type: ignore[assignment]
        if not _matches_source(data, expected_mac, expected_entry_id):
            return

        if str(data.get(FIELD_BIZ_TYPE)) != biz_type:
            return

        if key_filter is not None and str(data.get(key_filter[0])) != key_filter[1]:
            return

        extra: dict[str, Any] | None = None
        if di_mode is not None:
            if as_int(data.get(FIELD_DI_MODE)) != di_mode:
                return
            level = parse_di_level(data)
            if level is None:
                return
            active_level = DI_ACTIVE_LEVEL.get(di_mode)
            if active_level is None:
                return
            is_active = level == active_level
            if wanted_state == DI_STATE_ACTIVE and not is_active:
                return
            if wanted_state == DI_STATE_INACTIVE and is_active:
                return
            extra = {"active": is_active}

        _async_fire_trigger(hass, job, base, event, trigger_type, extra)

    return hass.bus.async_listen(BIZ_EVENT_NAME, listener)


async def async_get_triggers(
    hass: HomeAssistant, device_id: str
) -> list[dict[str, str]]:
    """List device triggers for GDS/GSC devices."""
    device = dr.async_get(hass).async_get(device_id, include_child_devices=False)
    if device is None:
        raise InvalidDeviceAutomationConfig(
            translation_domain=DOMAIN, translation_key="device_not_found"
        )

    device_type, product_model = _get_entry_data(hass, device)
    available = _get_available_triggers(device_type or "", product_model)

    return [
        {
            CONF_PLATFORM: "device",
            CONF_DOMAIN: DOMAIN,
            CONF_DEVICE_ID: device_id,
            CONF_TYPE: trigger,
        }
        for trigger in sorted(available)
    ]


async def async_attach_trigger(
    hass: HomeAssistant,
    config: ConfigType,
    action: TriggerActionType,
    trigger_info: TriggerInfo,
) -> CALLBACK_TYPE:
    """Attach a device trigger."""
    trigger_type: str = config[CONF_TYPE]
    device_id: str = config[CONF_DEVICE_ID]

    device = dr.async_get(hass).async_get(device_id, include_child_devices=False)
    if device is None:
        raise InvalidDeviceAutomationConfig(
            translation_domain=DOMAIN, translation_key="device_not_found"
        )

    expected_mac = _get_device_mac(device)
    expected_entry_id = device.config_entry_id
    base: dict[str, Any] = {
        **trigger_info["trigger_data"],
        "domain": DOMAIN,
        "device_id": device_id,
    }
    job = HassJob(action)

    if trigger_type in _BIZ_CONFIGS:
        wanted_state: str = config.get(DI_STATE_FIELD, DI_STATE_ACTIVE)
        return _async_attach_biz_trigger(
            hass, job, base, trigger_type, expected_mac, expected_entry_id, wanted_state
        )

    return _async_attach_alarm_trigger(
        hass, job, base, trigger_type, expected_mac, expected_entry_id
    )


async def async_get_trigger_capabilities(
    hass: HomeAssistant, config: ConfigType
) -> dict[str, probatio.Schema]:
    """Return extra fields required for the trigger UI."""
    trigger_type: str = config[CONF_TYPE]

    biz_config = _BIZ_CONFIGS.get(trigger_type)
    if biz_config is not None and biz_config[2] is not None:
        return {
            "extra_fields": probatio.Schema(
                {
                    probatio.Optional(DI_STATE_FIELD, default=DI_STATE_ACTIVE): (
                        SelectSelector(
                            SelectSelectorConfig(
                                options=[
                                    DI_STATE_ACTIVE,
                                    DI_STATE_INACTIVE,
                                    DI_STATE_ANY,
                                ],
                                mode=SelectSelectorMode.DROPDOWN,
                                translation_key="di_state",
                            )
                        )
                    )
                }
            )
        }

    return {}
