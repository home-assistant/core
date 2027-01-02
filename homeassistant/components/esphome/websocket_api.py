"""ESPHome websocket API."""

import logging
from typing import TYPE_CHECKING, Any, cast

from aioesphomeapi import (
    COMPONENT_TYPE_TO_INFO,
    APIConnectionError,
    DeviceWizard,
    WizardEntityField,
    WizardEntityFilter,
    WizardPage,
    build_device_unique_id,
)
from aioesphomeapi.model import SendspinPairingTokenStatus
from awesomeversion import AwesomeVersion
import probatio

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import MAX_LENGTH_STATE_ENTITY_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.selector import ENTITY_FILTER_SELECTOR_CONFIG_SCHEMA

from .const import CONF_NOISE_PSK, DOMAIN
from .entry_data import INFO_TYPE_TO_PLATFORM, ESPHomeConfigEntry, RuntimeEntryData
from .sendspin import (
    async_sendspin_client_ids,
    async_sendspin_entry_data,
    async_subscribe_sendspin_clients,
)
from .serial_proxy import build_port_url

TYPE = "type"
ENTRY_ID = "entry_id"
DEVICE_ID = "device_id"
CLIENT_ID = "client_id"
CLIENT_IDS = "client_ids"
KEY = "key"
ENTITY_IDS = "entity_ids"

_LOGGER = logging.getLogger(__name__)

ZWAVE_JS_DOMAIN = "zwave_js"

# Backwards compatibility: firmware built with ESPHome before 2026.12.0 can
# leave out the platform and role of the first switches on pages with these
# titles, which have these roles in order.
_LEGACY_WIZARD_VERSION = AwesomeVersion("2026.12.0b1")
_LEGACY_WIZARD_PAGE_ROLES: dict[str, tuple[str, ...]] = {
    "bluetooth": ("ble.enabled",),
    "sendspin": ("sendspin.enabled", "sendspin.unpaired_access"),
}

_UNAVAILABLE_CAPABILITIES: dict[str, Any] = {
    "bluetooth_proxy": {"supported": False},
    "zwave_proxy": {"supported": False, "home_id": 0, "config_entry_id": None},
    "serial_proxies": [],
    "sendspin": {"supported": False},
}


@callback
def async_setup(hass: HomeAssistant) -> None:
    """Set up the websocket API."""
    websocket_api.async_register_command(hass, get_encryption_key)
    websocket_api.async_register_command(hass, get_device_capabilities)
    websocket_api.async_register_command(hass, get_device_wizard)
    websocket_api.async_register_command(hass, set_device_wizard_input)
    websocket_api.async_register_command(hass, subscribe_sendspin_clients)
    websocket_api.async_register_command(hass, get_sendspin_pairing_token)


@callback
@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required(TYPE): "esphome/get_encryption_key",
        probatio.Required(ENTRY_ID): str,
    }
)
def get_encryption_key(
    hass: HomeAssistant,
    connection: websocket_api.connection.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Get the encryption key for an ESPHome config entry."""
    entry = hass.config_entries.async_get_entry(msg[ENTRY_ID])
    if entry is None:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "Config entry not found"
        )
        return

    connection.send_result(
        msg["id"],
        {
            "encryption_key": entry.data.get(CONF_NOISE_PSK),
        },
    )


@callback
@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required(TYPE): "esphome/get_device_capabilities",
        probatio.Required(DEVICE_ID): str,
    }
)
def get_device_capabilities(
    hass: HomeAssistant,
    connection: websocket_api.connection.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return the cached ESPHome device capabilities for the device page."""
    if (entry := _async_get_main_device_entry(hass, connection, msg)) is None:
        return

    capabilities = None
    if entry.state is ConfigEntryState.LOADED:
        capabilities = entry.runtime_data.device_capabilities

    # Unknown until the first connect after an upgrade
    if capabilities is None:
        connection.send_result(msg["id"], _UNAVAILABLE_CAPABILITIES)
        return

    home_id = capabilities.zwave_proxy.home_id
    identities = entry.runtime_data.serial_proxy_identities
    serial_proxies: list[dict[str, Any]] = []
    for instance, proxy in enumerate(capabilities.serial_proxies):
        url = build_port_url(entry.entry_id, proxy.name, identities.get(instance))
        serial_proxies.append(
            {
                "name": proxy.name,
                "port_type": (
                    proxy.port_type.name if proxy.port_type is not None else None
                ),
                "url": str(url) if url is not None else None,
            }
        )

    connection.send_result(
        msg["id"],
        {
            "bluetooth_proxy": {
                "supported": bool(capabilities.bluetooth_proxy.feature_flags),
            },
            "zwave_proxy": {
                "supported": bool(capabilities.zwave_proxy.feature_flags),
                "home_id": home_id,
                "config_entry_id": _zwave_js_config_entry_id(hass, home_id),
            },
            "serial_proxies": serial_proxies,
            "sendspin": {"supported": bool(capabilities.sendspin.feature_flags)},
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required(TYPE): "esphome/get_device_wizard",
        probatio.Required(DEVICE_ID): str,
    }
)
@websocket_api.async_response
async def get_device_wizard(
    hass: HomeAssistant,
    connection: websocket_api.connection.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return the cached ESPHome device wizard, with the entity ids it lists.

    The inputs of a page come with the entity ids picked for them so far.
    """
    if (entry := _async_get_main_device_entry(hass, connection, msg)) is None:
        return

    wizard = None
    if entry.state is ConfigEntryState.LOADED:
        wizard = entry.runtime_data.device_wizard

    if wizard is None:
        connection.send_result(msg["id"], {"pages": []})
        return

    entry_data = entry.runtime_data
    if TYPE_CHECKING:
        assert entry_data.device_info is not None
    legacy = (
        AwesomeVersion(entry_data.device_info.esphome_version) < _LEGACY_WIZARD_VERSION
    )
    entity_filters = await hass.async_add_executor_job(_wizard_entity_filters, wizard)
    ent_reg = er.async_get(hass)
    connection.send_result(
        msg["id"],
        {
            "pages": [
                {
                    "title": page.title,
                    "description": page.description,
                    "entities": [
                        {
                            "entity_id": _wizard_entity_id(ent_reg, entry_data, entity),
                            "description": entity.description,
                            "role": entity.role,
                        }
                        for entity in (
                            _legacy_wizard_page_entities(page)
                            if legacy
                            else page.entities
                        )
                    ],
                    "inputs": [
                        {
                            "key": wizard_input.key,
                            "description": wizard_input.description,
                            "multiple": wizard_input.multiple,
                            "entity_filters": entity_filters[wizard_input.key],
                            "entity_ids": entry_data.async_get_wizard_input_pick(
                                wizard_input
                            ),
                        }
                        for wizard_input in page.inputs
                    ],
                }
                for page in wizard.pages
            ]
        },
    )


@callback
@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required(TYPE): "esphome/set_device_wizard_input",
        probatio.Required(DEVICE_ID): str,
        probatio.Required(KEY): int,
        probatio.Required(ENTITY_IDS): [
            probatio.All(cv.entity_id, probatio.Length(max=MAX_LENGTH_STATE_ENTITY_ID))
        ],
    }
)
def set_device_wizard_input(
    hass: HomeAssistant,
    connection: websocket_api.connection.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Store the entities picked for an input of the ESPHome device wizard.

    An empty list clears the pick.
    """
    if (entry := _async_get_main_device_entry(hass, connection, msg)) is None:
        return

    wizard_input = None
    if entry.state is ConfigEntryState.LOADED and (
        wizard := entry.runtime_data.device_wizard
    ):
        wizard_input = next(
            (
                candidate
                for page in wizard.pages
                for candidate in page.inputs
                if candidate.key == msg[KEY]
            ),
            None,
        )
    if wizard_input is None:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "Wizard input not found"
        )
        return

    try:
        entry.runtime_data.async_set_wizard_input(wizard_input, msg[ENTITY_IDS])
    except ValueError as err:
        connection.send_error(msg["id"], websocket_api.ERR_INVALID_FORMAT, str(err))
        return
    connection.send_result(msg["id"])


@callback
def _async_get_main_device_entry(
    hass: HomeAssistant,
    connection: websocket_api.connection.ActiveConnection,
    msg: dict[str, Any],
) -> ESPHomeConfigEntry | None:
    """Return the config entry of the requested main ESPHome device, or send an error."""
    device, candidate = dr.async_get_device_and_config_entry_for_domain(
        hass, msg[DEVICE_ID], domain=DOMAIN
    )
    if device is None:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "Device not found"
        )
        return None

    if candidate is None:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_NOT_FOUND,
            "Device is not an ESPHome device",
        )
        return None

    # Sub devices reached via the main device are full devices without connections
    if isinstance(device, dr.ChildDeviceEntry) or not device.connections:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_NOT_FOUND,
            "Device is not the main ESPHome device",
        )
        return None
    return cast(ESPHomeConfigEntry, candidate)


def _legacy_wizard_page_entities(page: WizardPage) -> list[WizardEntityField]:
    """Return the entities of a wizard page, with what legacy firmware leaves out."""
    roles = _LEGACY_WIZARD_PAGE_ROLES.get(page.title.strip().lower())
    if roles is None:
        return page.entities
    return [
        entity
        if index >= len(roles) or (entity.platform and entity.platform != "switch")
        else WizardEntityField.from_dict(
            entity.to_dict()
            | {"platform": "switch", "role": entity.role or roles[index]}
        )
        for index, entity in enumerate(page.entities)
    ]


def _wizard_entity_filters(wizard: DeviceWizard) -> dict[int, list[dict[str, Any]]]:
    """Return the entity filters of the wizard inputs by key.

    Runs in the executor, as resolving a supported feature imports its integration.
    """
    return {
        wizard_input.key: [
            _wizard_entity_filter(entity_filter)
            for entity_filter in wizard_input.entity_filters
        ]
        for page in wizard.pages
        for wizard_input in page.inputs
    }


def _wizard_entity_filter(entity_filter: WizardEntityFilter) -> dict[str, Any]:
    """Return an entity filter the way the entity filter selector resolves it.

    A field the selector rejects, such as a feature this Home Assistant does not
    know or whose integration fails to import, is left out: offer more entities,
    not none.
    """
    resolved: dict[str, Any] = {}
    for key, value in entity_filter.to_dict().items():
        if not value:
            continue
        try:
            resolved.update(ENTITY_FILTER_SELECTOR_CONFIG_SCHEMA({key: value}))
        except (probatio.Invalid, ImportError, TypeError) as err:
            _LOGGER.debug("Ignoring the %s of a wizard filter: %s", key, err)
    return resolved


def _wizard_entity_id(
    ent_reg: er.EntityRegistry,
    entry_data: RuntimeEntryData,
    entity: WizardEntityField,
) -> str | None:
    """Return the entity id of an entity the wizard lists, if it has one."""
    assert entry_data.device_info is not None
    if (info_type := COMPONENT_TYPE_TO_INFO.get(entity.platform)) is None:
        return None
    key = (entity.device_id, entity.key)
    if (info := entry_data.info.get(info_type, {}).get(key)) is None:
        return None
    return ent_reg.async_get_entity_id(
        INFO_TYPE_TO_PLATFORM[info_type],
        DOMAIN,
        build_device_unique_id(entry_data.device_info.mac_address, info),
    )


def _zwave_js_config_entry_id(hass: HomeAssistant, home_id: int) -> str | None:
    """Return the entry ID of the zwave_js entry whose unique ID is this home ID."""
    if not home_id:
        return None
    home_id_str = str(home_id)
    # Ignored and disabled entries are not the configured network. Scan all
    # matches because the unique ID index returns only the first one, and
    # compare with str() so legacy integer unique IDs still match.
    for entry in hass.config_entries.async_entries(
        ZWAVE_JS_DOMAIN,
        include_ignore=False,
        include_disabled=False,
    ):
        if str(entry.unique_id) == home_id_str:
            return entry.entry_id
    return None


@websocket_api.require_admin
@websocket_api.websocket_command(
    {probatio.Required(TYPE): "sendspin/subscribe_clients"}
)
@callback
def subscribe_sendspin_clients(
    hass: HomeAssistant,
    connection: websocket_api.connection.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Stream the Sendspin client ids a pairing token can be fetched for.

    A Sendspin server (Music Assistant) gets the ids of the connected devices
    right away and again whenever they change, and asks for a token with
    sendspin/get_pairing_token when one of them is a client it has not paired.
    """

    @callback
    def _send(client_ids: list[str]) -> None:
        connection.send_event(msg["id"], {CLIENT_IDS: client_ids})

    connection.subscriptions[msg["id"]] = async_subscribe_sendspin_clients(hass, _send)
    connection.send_result(msg["id"])
    _send(async_sendspin_client_ids(hass))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required(TYPE): "sendspin/get_pairing_token",
        probatio.Required(CLIENT_ID): str,
    }
)
@websocket_api.async_response
async def get_sendspin_pairing_token(
    hass: HomeAssistant,
    connection: websocket_api.connection.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return the Sendspin pairing token of the device with this Sendspin client id.

    The token is fetched fresh from the device every time.
    """
    if (entry_data := async_sendspin_entry_data(hass, msg[CLIENT_ID])) is None:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_NOT_FOUND,
            "No connected ESPHome device has this Sendspin client id",
        )
        return
    try:
        response = await entry_data.client.sendspin_pairing_token()
    except APIConnectionError as err:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_UNKNOWN_ERROR,
            f"{entry_data.name} did not answer: {err}",
        )
        return
    if (status := response.status) is not SendspinPairingTokenStatus.OK:
        # None is a status newer firmware added that this library does not know
        reason = (
            "unknown status"
            if status is None
            else status.name.lower().replace("_", " ")
        )
        connection.send_error(
            msg["id"],
            websocket_api.ERR_UNKNOWN_ERROR,
            f"{entry_data.name} hands out no pairing token: {reason}",
        )
        return
    # The token is a long-lived secret: handed over, never stored
    connection.send_result(msg["id"], {"token": response.token})
