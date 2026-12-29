"""Event platform for the Grandstream Home integration."""

from typing import Any, override

from grandstream_home_api import (
    ACCESS_TYPE_SLUGS,
    ALERT_TYPE_SLUGS,
    BIZ_TYPE_ADMIN_KEY,
    BIZ_TYPE_DI_STATE,
    BIZ_TYPE_DOORBELL,
    BIZ_TYPE_QUICK_KEY,
    DEVICE_CAPABILITIES,
    DEVICE_TYPE_FLAG_OVERRIDES,
    DEVICE_TYPE_GSC,
    DEVICE_UI_FEATURES,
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
    NOTIFICATION_ALARM,
    NOTIFICATION_BIZ,
    QUICK_KEY_IDS,
    as_int,
    parse_di_level,
)

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import SIGNAL_NOTIFICATION
from .coordinator import GrandstreamConfigEntry

EVENT_DOOR_ACCESS = "door_access"
EVENT_ALARM = "alarm"
EVENT_KEY_PRESS = "key_press"
EVENT_DIGITAL_INPUT = "digital_input"

# The doorbell button of a GDS and the call key of a GSC share the same
# business event type, only the device type tells them apart.
EVENT_TYPE_DOORBELL = "doorbell"
EVENT_TYPE_CALL_KEY = "call_key"
EVENT_TYPE_ADMIN_KEY = "admin_key"

DI_STATE_ACTIVE = "active"
DI_STATE_INACTIVE = "inactive"

# The library maps the wiring mode to its slug, this is the other way around
_DI_MODE_SLUGS_BY_MODE: dict[int, str] = {
    mode: slug for slug, mode in DI_MODE_SLUGS.items()
}

# Capability flag -> event types the flag controls
_ACCESS_CAPABILITIES: dict[str, frozenset[str]] = {
    "has_qr_code_unlock": frozenset({"qrcode", "guest_qrcode"}),
    "has_bluetooth": frozenset({"ble"}),
    "has_nfc": frozenset({"nfc"}),
    "has_rfid": frozenset({"rfid"}),
    "has_indoor_unit": frozenset({"indoor_unit"}),
    "has_indoor_unit_remote": frozenset({"indoor_unit_remote"}),
    "has_password_unlock": frozenset(
        {"common_password", "personal_password", "temp_password", "card_password"}
    ),
    "has_face_recognition": frozenset(
        {"face", "password_face", "card_face", "face_password", "face_card"}
    ),
}

_ALARM_CAPABILITIES: dict[str, frozenset[str]] = {
    "has_duress_alarm": frozenset({"hostage"}),
    "has_anti_tamper": frozenset({"tamper"}),
    "has_person_stay_alarm": frozenset({"personnel_intrusion"}),
    "has_security_mode": frozenset({"safe_room_alarm"}),
    "has_password_unlock": frozenset({"keypad_error"}),
    "has_rfid": frozenset({"unauthorized_rfid"}),
    "has_admin_auth_failure_alarm": frozenset({"admin_auth_failure"}),
    "has_power_alarm": frozenset({"power_insufficient"}),
}

_KEY_CAPABILITIES: dict[str, frozenset[str]] = {
    "has_doorbell_key": frozenset({EVENT_TYPE_DOORBELL}),
    "has_call_key": frozenset({EVENT_TYPE_CALL_KEY}),
    "has_admin_key": frozenset({EVENT_TYPE_ADMIN_KEY}),
    "has_quick_key": frozenset({f"quick_key_{key_id}" for key_id in QUICK_KEY_IDS}),
}

_ALL_CAPABILITIES: dict[str, bool] = dict.fromkeys(
    (*_ACCESS_CAPABILITIES, *_ALARM_CAPABILITIES, *_KEY_CAPABILITIES, "has_di_3"), True
)


def _resolve_capabilities(
    device_type: str, product_model: str | None
) -> dict[str, bool]:
    """Return the capability flags of the device.

    A device with a listed product model uses its model specific flags. Every
    other device assumes all capabilities are present, because hiding an event
    type the device does report is worse than showing one it never does.
    """
    features = dict(DEVICE_CAPABILITIES.get(product_model or "", _ALL_CAPABILITIES))
    features.update(DEVICE_TYPE_FLAG_OVERRIDES.get(device_type, {}))
    # Only DEVICE_UI_FEATURES declares SIP support, which a digital input
    # doorbell call needs to place the call.
    sip = DEVICE_UI_FEATURES.get(product_model or "", {}).get("has_sip_call")
    if sip is not None:
        features["has_sip_call"] = sip
    return features


def _filter_event_types(
    event_types: set[str],
    capabilities: dict[str, frozenset[str]],
    features: dict[str, bool],
) -> set[str]:
    """Remove the event types the device does not support."""
    for flag, gated_types in capabilities.items():
        if not features.get(flag, False):
            event_types -= gated_types
    return event_types


async def async_setup_entry(
    _: HomeAssistant,
    config_entry: GrandstreamConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Grandstream event entities."""
    runtime_data = config_entry.runtime_data
    features = _resolve_capabilities(
        runtime_data.device_model, runtime_data.product_model
    )

    async_add_entities(
        [
            GrandstreamDoorAccessEvent(
                config_entry.entry_id,
                runtime_data.device_info,
                runtime_data.unique_id,
                features,
            ),
            GrandstreamAlarmEvent(
                config_entry.entry_id,
                runtime_data.device_info,
                runtime_data.unique_id,
                features,
            ),
            GrandstreamKeyPressEvent(
                config_entry.entry_id,
                runtime_data.device_info,
                runtime_data.unique_id,
                features,
                runtime_data.device_model,
            ),
            GrandstreamDigitalInputEvent(
                config_entry.entry_id,
                runtime_data.device_info,
                runtime_data.unique_id,
                features,
            ),
        ]
    )


class GrandstreamEventEntity(EventEntity):
    """Base class for the Grandstream event entities.

    The events are pushed by the device, so the availability of an event entity
    must not depend on the status polling of the coordinator.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        entry_id: str,
        device_info: DeviceInfo,
        unique_id: str,
        translation_key: str,
        event_types: list[str],
        notification_kind: str,
    ) -> None:
        """Initialize the event entity."""
        self._attr_device_info = device_info
        self._attr_unique_id = f"{unique_id}_{translation_key}"
        self._attr_translation_key = translation_key
        self._attr_event_types = event_types
        self._notification_kind = notification_kind
        self._signal = f"{SIGNAL_NOTIFICATION}_{entry_id}"

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to the device notifications."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, self._signal, self._async_handle_notification
            )
        )

    @callback
    def _async_handle_notification(self, kind: str, data: dict[str, Any]) -> None:
        """Turn a device notification into an event entity state."""
        if kind != self._notification_kind:
            return

        notification = self._parse_notification(data)
        if notification is None:
            return

        event_type, attributes = notification
        if event_type not in self.event_types:
            return

        self._trigger_event(event_type, attributes)
        self.async_write_ha_state()

    def _parse_notification(
        self, data: dict[str, Any]
    ) -> tuple[str, dict[str, Any]] | None:
        """Return the event type and attributes of a device notification."""
        raise NotImplementedError


class GrandstreamDoorAccessEvent(GrandstreamEventEntity):
    """Event entity for the door access notifications of a device."""

    def __init__(
        self,
        entry_id: str,
        device_info: DeviceInfo,
        unique_id: str,
        features: dict[str, bool],
    ) -> None:
        """Initialize the door access event entity."""
        event_types = sorted(
            _filter_event_types(
                set(ACCESS_TYPE_SLUGS.values()), _ACCESS_CAPABILITIES, features
            )
        )
        super().__init__(
            entry_id,
            device_info,
            unique_id,
            EVENT_DOOR_ACCESS,
            event_types,
            NOTIFICATION_ALARM,
        )

    @override
    def _parse_notification(
        self, data: dict[str, Any]
    ) -> tuple[str, dict[str, Any]] | None:
        """Return the access method and the user of an access notification."""
        if data.get("type") != EVENT_TYPE_ACCESS:
            return None

        event_type = ACCESS_TYPE_SLUGS.get(str(data.get(FIELD_ACCESS_TYPE)))
        if event_type is None:
            return None

        attributes: dict[str, Any] = {}
        if (user_name := data.get("accessUserName")) is not None:
            attributes["access_user_name"] = user_name
        if (user_id := data.get("accessUserId")) is not None:
            attributes["access_user_id"] = user_id
        return event_type, attributes


class GrandstreamAlarmEvent(GrandstreamEventEntity):
    """Event entity for the alarm notifications of a device."""

    def __init__(
        self,
        entry_id: str,
        device_info: DeviceInfo,
        unique_id: str,
        features: dict[str, bool],
    ) -> None:
        """Initialize the alarm event entity."""
        event_types = sorted(
            _filter_event_types(
                set(ALERT_TYPE_SLUGS.values()), _ALARM_CAPABILITIES, features
            )
        )
        super().__init__(
            entry_id,
            device_info,
            unique_id,
            EVENT_ALARM,
            event_types,
            NOTIFICATION_ALARM,
        )

    @override
    def _parse_notification(
        self, data: dict[str, Any]
    ) -> tuple[str, dict[str, Any]] | None:
        """Return the alarm type and the message of an alarm notification."""
        if data.get("type") != EVENT_TYPE_ALERT:
            return None

        event_type = ALERT_TYPE_SLUGS.get(str(data.get(FIELD_ALERT_TYPE)))
        if event_type is None:
            return None

        attributes: dict[str, Any] = {}
        if (message := data.get("info")) is not None:
            attributes["message"] = message
        return event_type, attributes


class GrandstreamKeyPressEvent(GrandstreamEventEntity):
    """Event entity for the key presses of a device."""

    def __init__(
        self,
        entry_id: str,
        device_info: DeviceInfo,
        unique_id: str,
        features: dict[str, bool],
        device_type: str,
    ) -> None:
        """Initialize the key press event entity."""
        event_types = sorted(
            _filter_event_types(
                {
                    EVENT_TYPE_DOORBELL,
                    EVENT_TYPE_CALL_KEY,
                    EVENT_TYPE_ADMIN_KEY,
                    *(f"quick_key_{key_id}" for key_id in QUICK_KEY_IDS),
                },
                _KEY_CAPABILITIES,
                features,
            )
        )
        self._doorbell_event_type = (
            EVENT_TYPE_CALL_KEY
            if device_type == DEVICE_TYPE_GSC
            else EVENT_TYPE_DOORBELL
        )
        super().__init__(
            entry_id,
            device_info,
            unique_id,
            EVENT_KEY_PRESS,
            event_types,
            NOTIFICATION_BIZ,
        )

    @override
    def _parse_notification(
        self, data: dict[str, Any]
    ) -> tuple[str, dict[str, Any]] | None:
        """Return the pressed key of a key press notification."""
        biz_type = str(data.get(FIELD_BIZ_TYPE))

        if biz_type == BIZ_TYPE_DOORBELL:
            return self._doorbell_event_type, {}

        if biz_type == BIZ_TYPE_ADMIN_KEY:
            return EVENT_TYPE_ADMIN_KEY, {}

        if biz_type == BIZ_TYPE_QUICK_KEY:
            key_id = data.get(FIELD_QUICK_KEY_ID)
            if key_id is None:
                return None
            return f"quick_key_{key_id}", {"quick_key_id": str(key_id)}

        return None


class GrandstreamDigitalInputEvent(GrandstreamEventEntity):
    """Event entity for the digital inputs of a device."""

    def __init__(
        self,
        entry_id: str,
        device_info: DeviceInfo,
        unique_id: str,
        features: dict[str, bool],
    ) -> None:
        """Initialize the digital input event entity."""
        ports = [
            port
            for port in DI_INPUT_IDS
            if port != 3 or features.get("has_di_3", False)
        ]
        # A doorbell call on a digital input needs SIP to place the call
        modes = [
            mode
            for mode in DI_MODE_SLUGS
            if mode != "doorbell" or features.get("has_sip_call", True)
        ]
        event_types = [
            f"di_{port}_{mode}_{state}"
            for port in ports
            for mode in modes
            for state in (DI_STATE_ACTIVE, DI_STATE_INACTIVE)
        ]
        super().__init__(
            entry_id,
            device_info,
            unique_id,
            EVENT_DIGITAL_INPUT,
            event_types,
            NOTIFICATION_BIZ,
        )

    @override
    def _parse_notification(
        self, data: dict[str, Any]
    ) -> tuple[str, dict[str, Any]] | None:
        """Return the input and its state of a digital input notification."""
        if str(data.get(FIELD_BIZ_TYPE)) != BIZ_TYPE_DI_STATE:
            return None

        mode = as_int(data.get(FIELD_DI_MODE))
        if mode is None:
            return None

        mode_slug = _DI_MODE_SLUGS_BY_MODE.get(mode)
        if mode_slug is None:
            return None

        level = parse_di_level(data)
        if level is None:
            return None

        active_level = DI_ACTIVE_LEVEL.get(mode)
        if active_level is None:
            return None

        port = data.get(FIELD_DI_INPUT_ID)
        if port is None:
            return None

        active = level == active_level
        state = DI_STATE_ACTIVE if active else DI_STATE_INACTIVE
        return (
            f"di_{port}_{mode_slug}_{state}",
            {"port": str(port), "mode": mode_slug, "active": active},
        )
