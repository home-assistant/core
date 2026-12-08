"""The types Apple Home shares, as people think of their devices."""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from homeassistant.components.automation import DOMAIN as AUTOMATION_DOMAIN
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.input_boolean import DOMAIN as INPUT_BOOLEAN_DOMAIN
from homeassistant.components.input_button import DOMAIN as INPUT_BUTTON_DOMAIN
from homeassistant.components.input_select import DOMAIN as INPUT_SELECT_DOMAIN
from homeassistant.components.person import DOMAIN as PERSON_DOMAIN
from homeassistant.components.script import DOMAIN as SCRIPT_DOMAIN
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import EntityStateAttribute, Platform
from homeassistant.core import State


class ShareTypeId(StrEnum):
    """The id of a type, as rules store it."""

    LIGHTS = "lights"
    SWITCHES = "switches"
    COVERS = "covers"
    CLIMATE = "climate"
    FANS = "fans"
    HUMIDIFIERS = "humidifiers"
    WATER_HEATERS = "water_heaters"
    MEDIA_PLAYERS = "media_players"
    VACUUMS = "vacuums"
    LAWN_MOWERS = "lawn_mowers"
    VALVES = "valves"
    DOOR_WINDOW_MOTION = "door_window_motion"
    TEMPERATURE_AIR_QUALITY = "temperature_air_quality"
    OTHER_SENSORS = "other_sensors"
    PEOPLE = "people"
    ALARM_PANELS = "alarm_panels"
    SCENES = "scenes"
    SCRIPTS = "scripts"
    AUTOMATIONS = "automations"
    BUTTONS = "buttons"
    SELECTS = "selects"


@dataclass(frozen=True, slots=True, kw_only=True)
class ShareType:
    """A type of entity Apple Home can share."""

    id: ShareTypeId
    domains: frozenset[str]
    default: bool
    # Limit a domain to these device classes; other ones fall to a catch-all type
    device_classes: frozenset[str] | None = None


DOOR_WINDOW_MOTION = frozenset(
    {
        BinarySensorDeviceClass.DOOR,
        BinarySensorDeviceClass.WINDOW,
        BinarySensorDeviceClass.OPENING,
        BinarySensorDeviceClass.GARAGE_DOOR,
        BinarySensorDeviceClass.MOTION,
        BinarySensorDeviceClass.OCCUPANCY,
        BinarySensorDeviceClass.PRESENCE,
    }
)
TEMPERATURE_AIR_QUALITY = frozenset(
    {
        SensorDeviceClass.TEMPERATURE,
        SensorDeviceClass.HUMIDITY,
        SensorDeviceClass.PM10,
        SensorDeviceClass.PM25,
        SensorDeviceClass.CO,
        SensorDeviceClass.CO2,
        SensorDeviceClass.NITROGEN_DIOXIDE,
        SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS,
        SensorDeviceClass.OZONE,
        SensorDeviceClass.SULPHUR_DIOXIDE,
        SensorDeviceClass.GAS,
    }
)

# In the order the Types page lists them, and a domain's catch-all type last
SHARE_TYPES: tuple[ShareType, ...] = (
    ShareType(id=ShareTypeId.LIGHTS, domains=frozenset({Platform.LIGHT}), default=True),
    ShareType(
        id=ShareTypeId.SWITCHES,
        domains=frozenset({Platform.SWITCH, INPUT_BOOLEAN_DOMAIN, Platform.REMOTE}),
        default=True,
    ),
    ShareType(id=ShareTypeId.COVERS, domains=frozenset({Platform.COVER}), default=True),
    ShareType(
        id=ShareTypeId.CLIMATE, domains=frozenset({Platform.CLIMATE}), default=True
    ),
    ShareType(id=ShareTypeId.FANS, domains=frozenset({Platform.FAN}), default=True),
    ShareType(
        id=ShareTypeId.HUMIDIFIERS,
        domains=frozenset({Platform.HUMIDIFIER}),
        default=True,
    ),
    ShareType(
        id=ShareTypeId.WATER_HEATERS,
        domains=frozenset({Platform.WATER_HEATER}),
        default=True,
    ),
    ShareType(
        id=ShareTypeId.MEDIA_PLAYERS,
        domains=frozenset({Platform.MEDIA_PLAYER}),
        default=True,
    ),
    ShareType(
        id=ShareTypeId.VACUUMS, domains=frozenset({Platform.VACUUM}), default=True
    ),
    ShareType(
        id=ShareTypeId.LAWN_MOWERS,
        domains=frozenset({Platform.LAWN_MOWER}),
        default=True,
    ),
    ShareType(id=ShareTypeId.VALVES, domains=frozenset({Platform.VALVE}), default=True),
    ShareType(
        id=ShareTypeId.DOOR_WINDOW_MOTION,
        domains=frozenset({Platform.BINARY_SENSOR}),
        device_classes=DOOR_WINDOW_MOTION,
        default=True,
    ),
    ShareType(
        id=ShareTypeId.TEMPERATURE_AIR_QUALITY,
        domains=frozenset({Platform.SENSOR}),
        device_classes=TEMPERATURE_AIR_QUALITY,
        default=True,
    ),
    ShareType(
        id=ShareTypeId.OTHER_SENSORS,
        domains=frozenset({Platform.SENSOR, Platform.BINARY_SENSOR}),
        default=False,
    ),
    ShareType(
        id=ShareTypeId.PEOPLE,
        domains=frozenset({PERSON_DOMAIN, Platform.DEVICE_TRACKER}),
        default=False,
    ),
    # Off by default, because it can disarm the home
    ShareType(
        id=ShareTypeId.ALARM_PANELS,
        domains=frozenset({Platform.ALARM_CONTROL_PANEL}),
        default=False,
    ),
    ShareType(
        id=ShareTypeId.SCENES, domains=frozenset({Platform.SCENE}), default=False
    ),
    ShareType(
        id=ShareTypeId.SCRIPTS, domains=frozenset({SCRIPT_DOMAIN}), default=False
    ),
    ShareType(
        id=ShareTypeId.AUTOMATIONS,
        domains=frozenset({AUTOMATION_DOMAIN}),
        default=False,
    ),
    ShareType(
        id=ShareTypeId.BUTTONS,
        domains=frozenset({Platform.BUTTON, INPUT_BUTTON_DOMAIN}),
        default=False,
    ),
    ShareType(
        id=ShareTypeId.SELECTS,
        domains=frozenset({Platform.SELECT, INPUT_SELECT_DOMAIN}),
        default=False,
    ),
)

DEFAULT_SHARE_TYPES = frozenset(
    share_type.id for share_type in SHARE_TYPES if share_type.default
)

SHARE_TYPE_DOMAINS = frozenset(
    domain for share_type in SHARE_TYPES for domain in share_type.domains
)

_SHARE_TYPES_BY_DOMAIN: dict[str, list[ShareType]] = {
    domain: [share_type for share_type in SHARE_TYPES if domain in share_type.domains]
    for domain in SHARE_TYPE_DOMAINS
}


def state_share_type(state: State) -> ShareTypeId | None:
    """Return the type of an entity, or None if it has none."""
    device_class = state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
    for share_type in _SHARE_TYPES_BY_DOMAIN.get(state.domain, ()):
        if (
            share_type.device_classes is None
            or device_class in share_type.device_classes
        ):
            return share_type.id
    return None


def share_types_for_domains(domains: Iterable[str]) -> frozenset[ShareTypeId]:
    """Return the types that cover any of the domains."""
    domains = set(domains)
    return frozenset(
        share_type.id for share_type in SHARE_TYPES if share_type.domains & domains
    )


def share_type_domains(type_ids: Iterable[str]) -> frozenset[str]:
    """Return the domains the types cover."""
    type_ids = set(type_ids)
    return frozenset(
        domain
        for share_type in SHARE_TYPES
        if share_type.id in type_ids
        for domain in share_type.domains
    )
