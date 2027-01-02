"""Support for De Lijn (Flemish public transport) information."""

import asyncio
from datetime import UTC, datetime
from typing import Any

import probatio
from pydelijn import DeLijnClient, DeLijnError, Passage

from homeassistant.components.sensor import (
    PLATFORM_SCHEMA as SENSOR_PLATFORM_SCHEMA,
    SensorDeviceClass,
    SensorEntity,
)
from homeassistant.config_entries import SOURCE_IMPORT, ConfigSubentry
from homeassistant.const import CONF_API_KEY
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from . import DeLijnConfigEntry
from .const import (
    CONF_NEXT_DEPARTURE,
    CONF_NUMBER_OF_DEPARTURES,
    CONF_STOP_ID,
    CONF_STOP_NUMBER,
    DEFAULT_NUMBER_OF_DEPARTURES,
    DOMAIN,
    INTEGRATION_TITLE,
    LOGGER,
    SUBENTRY_TYPE_STOP,
)

ATTRIBUTION = "Data provided by data.delijn.be"

DATA_IMPORT_LOCK: HassKey[asyncio.Lock] = HassKey(f"{DOMAIN}_import_lock")

PLATFORM_SCHEMA = SENSOR_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(probatio.Secret(CONF_API_KEY)): cv.string,
        probatio.Required(CONF_NEXT_DEPARTURE): [
            {
                probatio.Required(CONF_STOP_ID): cv.string,
                probatio.Optional(
                    CONF_NUMBER_OF_DEPARTURES, default=DEFAULT_NUMBER_OF_DEPARTURES
                ): cv.positive_int,
            }
        ],
    }
)

AUTO_ATTRIBUTES = (
    "line_number_public",
    "line_transport_type",
    "final_destination",
    "due_at_schedule",
    "due_at_realtime",
    "is_realtime",
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Import the YAML configuration into a config entry."""
    # YAML platform blocks are set up concurrently. Import them one at a time,
    # so each import sees the entry and stops created by the previous one.
    async with hass.data.setdefault(DATA_IMPORT_LOCK, asyncio.Lock()):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_IMPORT}, data=config
        )
    if (
        result["type"] is FlowResultType.ABORT
        and (reason := result["reason"]) != "already_configured"
    ):
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"deprecated_yaml_import_issue_{reason}",
            is_fixable=False,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.WARNING,
            translation_key=f"deprecated_yaml_import_issue_{reason}",
            translation_placeholders={"integration_title": INTEGRATION_TITLE},
        )
        return

    ir.async_create_issue(
        hass,
        HOMEASSISTANT_DOMAIN,
        f"deprecated_yaml_{DOMAIN}",
        breaks_in_ha_version="2027.7.0",
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={
            "domain": DOMAIN,
            "integration_title": INTEGRATION_TITLE,
        },
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DeLijnConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a sensor for each stop of the config entry."""
    for subentry in entry.get_subentries_of_type(SUBENTRY_TYPE_STOP):
        async_add_entities(
            [DeLijnPublicTransportSensor(entry.runtime_data, subentry)],
            True,
            config_subentry_id=subentry.subentry_id,
        )


def _utc_isoformat(value: datetime | None) -> str | None:
    """Format a datetime as an ISO string in UTC."""
    return value.astimezone(UTC).isoformat() if value is not None else None


def _hex_without_hash(value: str | None) -> str | None:
    """Strip the leading hash from a hex colour."""
    return value.removeprefix("#") if value is not None else None


def _passage_to_dict(index: int, passage: Passage, now: datetime) -> dict[str, Any]:
    """Convert a passage to the attribute dict exposed by the sensor."""
    line = passage.line
    due_at = passage.due_at
    return {
        "passage": index,
        "line_number": int(line.number) if line.number.isdigit() else line.number,
        "direction": passage.direction,
        "final_destination": passage.destination,
        "due_at_schedule": _utc_isoformat(passage.due_at_schedule),
        "due_at_realtime": _utc_isoformat(passage.due_at_realtime),
        "due_in_min": int((due_at - now).total_seconds() / 60) if due_at else None,
        "is_realtime": passage.is_realtime,
        "cancelled": passage.cancelled,
        "line_number_public": line.public_number,
        "line_desc": line.description,
        "line_transport_type": (
            line.transport_type.upper() if line.transport_type is not None else None
        ),
        "line_number_colourFront": line.colour_front_code,
        "line_number_colourFrontHex": _hex_without_hash(line.colour_front_hex),
        "line_number_colourBack": line.colour_back_code,
        "line_number_colourBackHex": _hex_without_hash(line.colour_back_hex),
        "line_number_colourFrontBorder": line.colour_front_border_code,
        "line_number_colourFrontBorderHex": _hex_without_hash(
            line.colour_front_border_hex
        ),
        "line_number_colourBackBorder": line.colour_back_border_code,
        "line_number_colourBackBorderHex": _hex_without_hash(
            line.colour_back_border_hex
        ),
    }


class DeLijnPublicTransportSensor(SensorEntity):
    """Representation of a De Lijn stop sensor."""

    _attr_attribution = ATTRIBUTION
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_has_entity_name = True
    _attr_icon = "mdi:bus"
    _attr_name = None

    def __init__(self, client: DeLijnClient, subentry: ConfigSubentry) -> None:
        """Initialize the sensor."""
        self._client = client
        self._stop_id: str = subentry.data[CONF_STOP_NUMBER]
        self._number_of_departures: int = subentry.data[CONF_NUMBER_OF_DEPARTURES]
        self._attr_unique_id = f"{self._stop_id}_next_departure"
        self._attr_extra_state_attributes = {"stopname": subentry.title}
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._stop_id)},
            name=subentry.title,
            manufacturer=INTEGRATION_TITLE,
            model_id=self._stop_id,
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_update(self) -> None:
        """Get the latest data from the De Lijn API."""
        try:
            passages = await self._client.get_passages(
                self._stop_id, self._number_of_departures
            )
        except DeLijnError as err:
            self._attr_available = False
            LOGGER.error("De Lijn error for stop %s: %s", self._stop_id, err)
            return

        if not passages:
            self._attr_available = False
            return

        now = dt_util.utcnow()
        next_passages = [
            _passage_to_dict(index, passage, now)
            for index, passage in enumerate(passages[: self._number_of_departures])
        ]
        first = next_passages[0]
        self._attr_native_value = passages[0].due_at

        for key in AUTO_ATTRIBUTES:
            self._attr_extra_state_attributes[key] = first[key]
        self._attr_extra_state_attributes["next_passages"] = next_passages

        self._attr_available = True
