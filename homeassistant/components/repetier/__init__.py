"""Support for Repetier-Server sensors."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import Any

from aiorepetier import (
    PrinterData,
    RepetierClient,
    RepetierConnectionError,
    RepetierError,
)
import probatio

from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_MONITORED_CONDITIONS,
    CONF_NAME,
    CONF_PORT,
    CONF_SENSORS,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.discovery import async_load_platform
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import slugify as util_slugify

_LOGGER = logging.getLogger(__name__)

DEFAULT_NAME = "RepetierServer"
DOMAIN = "repetier"
REPETIER_API = "repetier_api"
SCAN_INTERVAL = timedelta(seconds=10)
UPDATE_SIGNAL = "repetier_update_signal"

TEMP_DATA = {"temp_set": "temp_set", "temp_read": "state", "output": "output"}


@dataclass
class APIMethods:
    """API methods for properties."""

    offline: dict[str, Any]
    state: dict[str, str]
    temp_data: dict[str, str] | None = None
    attribute: str | None = None


API_PRINTER_METHODS: dict[str, APIMethods] = {
    "bed_temperature": APIMethods(
        offline={"heated_beds": (), "state": "off"},
        state={"heated_beds": "temp_data"},
        temp_data=TEMP_DATA,
        attribute="heated_beds",
    ),
    "extruder_temperature": APIMethods(
        offline={"extruders": (), "state": "off"},
        state={"extruders": "temp_data"},
        temp_data=TEMP_DATA,
        attribute="extruders",
    ),
    "chamber_temperature": APIMethods(
        offline={"heated_chambers": (), "state": "off"},
        state={"heated_chambers": "temp_data"},
        temp_data=TEMP_DATA,
        attribute="heated_chambers",
    ),
    "current_state": APIMethods(
        offline={"state": None},
        state={
            "state": "state",
            "active_extruder": "active_extruder",
            "has_x_home": "x_homed",
            "has_y_home": "y_homed",
            "has_z_home": "z_homed",
            "firmware": "firmware",
            "firmware_url": "firmware_url",
        },
    ),
    "current_job": APIMethods(
        offline={"job": None, "state": "off"},
        state={
            "done": "state",
            "job": "job_name",
            "job_id": "job_id",
            "total_lines": "total_lines",
            "lines_sent": "lines_sent",
            "total_layers": "total_layers",
            "layer": "current_layer",
            "speed_multiply": "feed_rate",
            "flow_multiply": "flow",
            "x": "x",
            "y": "y",
            "z": "z",
        },
    ),
    "job_end": APIMethods(
        offline={"job": None, "state": "off", "start": None, "print_time": None},
        state={
            "job": "job_name",
            "start": "start",
            "print_time": "print_time",
            "printed_time_comp": "from_start",
        },
    ),
    "job_start": APIMethods(
        offline={
            "job": None,
            "state": "off",
            "start": None,
            "printed_time_comp": None,
        },
        state={"job": "job_name", "start": "start", "printed_time_comp": "from_start"},
    ),
}


def has_all_unique_names(value: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validate that printers have an unique name."""
    names = [util_slugify(printer[CONF_NAME]) for printer in value]
    probatio.Schema(probatio.Unique())(names)
    return value


SENSOR_SCHEMA = probatio.Schema(
    {
        probatio.Optional(
            CONF_MONITORED_CONDITIONS, default=list(API_PRINTER_METHODS)
        ): probatio.All(probatio.EnsureList(), [probatio.In(API_PRINTER_METHODS)]),
        probatio.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
    }
)

CONFIG_SCHEMA = probatio.Schema(
    {
        DOMAIN: probatio.All(
            probatio.EnsureList(),
            [
                probatio.Schema(
                    {
                        probatio.Required(probatio.Secret(CONF_API_KEY)): cv.string,
                        probatio.Required(CONF_HOST): cv.string,
                        probatio.Optional(CONF_PORT, default=3344): probatio.Port(),
                        probatio.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
                        probatio.Optional(CONF_SENSORS, default={}): SENSOR_SCHEMA,
                    }
                )
            ],
            has_all_unique_names,
        )
    },
    extra=probatio.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Repetier Server component."""
    hass.data[REPETIER_API] = {}
    session = async_get_clientsession(hass)
    connected_clients: list[tuple[dict[str, Any], RepetierClient]] = []

    for repetier in config[DOMAIN]:
        _LOGGER.debug("Repetier server config %s", repetier[CONF_HOST])

        host = repetier[CONF_HOST]
        port = repetier[CONF_PORT]
        api_key = repetier[CONF_API_KEY]

        try:
            client = RepetierClient(
                host,
                port=port,
                api_key=api_key,
                session=session,
            )
            await client.async_connect()
        except (RepetierError, ValueError) as err:
            _LOGGER.error("Unable to connect to Repetier-Server at %s: %s", host, err)
            for _, prev_client in connected_clients:
                await prev_client.async_close()
            return False

        if not client.printers:
            await client.async_close()
            for _, prev_client in connected_clients:
                await prev_client.async_close()
            return False

        connected_clients.append((repetier, client))

    for repetier, client in connected_clients:
        printers = list(client.printers.values())
        sensors = repetier[CONF_SENSORS][CONF_MONITORED_CONDITIONS]
        api = PrinterAPI(hass, client, printers, sensors, repetier[CONF_NAME], config)
        await api.async_load_entities()
        async_dispatcher_send(hass, UPDATE_SIGNAL)
        unsub_interval = async_track_time_interval(
            hass, api.async_update, SCAN_INTERVAL
        )

        async def _async_close(_event: Event, _client=client, _unsub=unsub_interval):
            _unsub()
            await _client.async_close()

        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_close)
        hass.data[REPETIER_API][repetier[CONF_NAME]] = api

    return True


class PrinterAPI:
    """Handle the printer API."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: RepetierClient,
        printers: list[PrinterData],
        sensors: list[str],
        conf_name: str,
        config: ConfigType,
    ) -> None:
        """Set up instance."""
        self._hass = hass
        self._client = client
        self.printers = printers
        self.sensors = sensors
        self.conf_name = conf_name
        self.config = config
        self._known_entities: set[str] = set()

    def get_data(
        self, printer_id: int, sensor_type: str, temp_id: int | None
    ) -> dict[str, Any] | None:
        """Get data from the state cache."""
        printer = self.printers[printer_id]
        methods = API_PRINTER_METHODS[sensor_type]
        for prop, offline in methods.offline.items():
            if getattr(printer, prop) == offline:
                # if state matches offline, sensor is offline
                return None

        data: dict[str, Any] = {}
        for prop, attr in methods.state.items():
            prop_data = getattr(printer, prop)
            if attr == "temp_data":
                temp_methods = methods.temp_data or {}
                for temp_prop, temp_attr in temp_methods.items():
                    data[temp_attr] = getattr(prop_data[temp_id], temp_prop)
            else:
                data[attr] = prop_data
        return data

    async def async_update(self, now: datetime | None = None) -> None:
        """Update the state cache from the printer API."""
        try:
            if not self._client.connected:
                await self._client.async_connect()
            else:
                await self._client.async_refresh()
        except RepetierConnectionError as err:
            _LOGGER.warning(
                "Error updating Repetier-Server %s: %s", self.conf_name, err
            )
            await self._client.async_disconnect()
            return
        except RepetierError as err:
            _LOGGER.warning(
                "Error updating Repetier-Server %s: %s", self.conf_name, err
            )
            return

        printers = self._client.printers
        self.printers = [
            printers.get(printer.slug, printer) for printer in self.printers
        ]
        await self.async_load_entities()
        async_dispatcher_send(self._hass, UPDATE_SIGNAL)

    async def async_load_entities(self) -> None:
        """Discover and load sensor entities for known printers."""
        sensor_info = []
        for pidx, printer in enumerate(self.printers):
            for sensor_type in self.sensors:
                info: dict[str, Any] = {
                    "sensor_type": sensor_type,
                    "printer_id": pidx,
                    "name": printer.slug,
                    "printer_name": self.conf_name,
                }

                known = f"{printer.slug}-{sensor_type}"
                if known in self._known_entities:
                    continue

                methods = API_PRINTER_METHODS[sensor_type]
                if "temp_data" in methods.state.values():
                    prop_data = getattr(printer, methods.attribute or "")
                    if not prop_data:
                        continue
                    for idx, _ in enumerate(prop_data):
                        prop_info = info.copy()
                        prop_info["temp_id"] = idx
                        sensor_info.append(prop_info)
                else:
                    info["temp_id"] = None
                    sensor_info.append(info)
                self._known_entities.add(known)

        if not sensor_info:
            return
        await async_load_platform(
            self._hass, Platform.SENSOR, DOMAIN, {"sensors": sensor_info}, self.config
        )
