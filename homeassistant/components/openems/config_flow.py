"""Config flow for the OpenEMS integration."""

from collections.abc import Mapping
import logging
from typing import Any, override

from openems_client.client import EdgeInfo, OpenEMSClient
from openems_client.const import (
    CONN_TYPE_CUSTOM_URL,
    CONN_TYPE_DIRECT_EDGE,
    CONN_TYPE_LOCAL_FEMS,
    CONN_TYPE_LOCAL_OPENEMS,
    CONN_TYPE_WEB_FENECON,
)
from openems_client.exceptions import OpenEMSAuthError, OpenEMSError
from openems_client.fems import is_fems
import probatio
from yarl import URL

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_BASE,
    CONF_HOST,
    CONF_PASSWORD,
    CONF_TYPE,
    CONF_URL,
    CONF_USERNAME,
)
from homeassistant.data_entry_flow import AbortFlow, SectionConfig, section
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import const as c
from .helpers import map_user_input

_LOGGER = logging.getLogger(__name__)

CONF_EDGES: str = "edges"
CONF_MORE_OPTIONS: str = "more_options"

PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


def _address(data: Mapping[str, Any]) -> str | None:
    """Return the address the connection data points to."""
    return data.get(CONF_HOST) or data.get(CONF_URL)


class OpenEMSConfigFlow(ConfigFlow, domain=c.DOMAIN):
    """Handle a config flow for OpenEMS."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize."""
        self._config_data: dict[str, Any] = {}
        # online edges of a multi edge backend, offered in the edges step
        self._edges: list[EdgeInfo] = []

    def _step_user_data_schema(
        self, user_input: dict[str, Any] | None = None
    ) -> probatio.Schema:
        """Define the config flow input options."""
        if not user_input:
            user_input = {}
        conn_type = user_input.get(CONF_TYPE, CONN_TYPE_DIRECT_EDGE)
        schema: probatio.Schema = probatio.Schema(
            {
                probatio.Optional(
                    CONF_HOST, default=user_input.get(CONF_HOST, "")
                ): str,
                probatio.Required(
                    CONF_USERNAME, default=user_input.get(CONF_USERNAME, "")
                ): str,
                # never sent back to the frontend
                probatio.Required(CONF_PASSWORD): PASSWORD_SELECTOR,
                probatio.Required(CONF_MORE_OPTIONS): section(
                    probatio.Schema(
                        {
                            probatio.Required(
                                CONF_TYPE, default=conn_type
                            ): SelectSelector(
                                SelectSelectorConfig(
                                    options=[
                                        CONN_TYPE_DIRECT_EDGE,
                                        CONN_TYPE_LOCAL_FEMS,
                                        CONN_TYPE_LOCAL_OPENEMS,
                                        CONN_TYPE_WEB_FENECON,
                                        CONN_TYPE_CUSTOM_URL,
                                    ],
                                    translation_key="connection_type",
                                    multiple=False,
                                    mode=SelectSelectorMode.LIST,
                                )
                            ),
                            probatio.Optional(
                                CONF_URL, default=user_input.get(CONF_URL, "")
                            ): str,
                        }
                    ),
                    # only the default connection type needs no more options
                    SectionConfig(collapsed=conn_type == CONN_TYPE_DIRECT_EDGE),
                ),
            }
        )
        return schema

    def _step_edges_data_schema(self) -> probatio.Schema:
        """Define the edges step input options."""
        return probatio.Schema(
            {
                probatio.Required(CONF_EDGES): SelectSelector(
                    SelectSelectorConfig(
                        options=[edge.id for edge in self._edges],
                        multiple=False,
                        mode=SelectSelectorMode.LIST,
                    )
                ),
            }
        )

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        if user_input is None:
            return self._show_form(user_input=None, errors={})
        return await self._async_validate_connection(user_input)

    async def _async_validate_connection(
        self, user_input: dict[str, Any]
    ) -> ConfigFlowResult:
        """Validate the connection data, create or update the entry."""
        errors: dict[str, str] = {}
        more_options = user_input.pop(CONF_MORE_OPTIONS, {})
        user_input.update(more_options)
        for key in (CONF_HOST, CONF_URL):
            if key in user_input:
                user_input[key] = user_input[key].strip()

        if user_input[CONF_TYPE] in (
            CONN_TYPE_DIRECT_EDGE,
            CONN_TYPE_LOCAL_FEMS,
            CONN_TYPE_LOCAL_OPENEMS,
        ) and not user_input.get(CONF_HOST):
            errors[CONF_HOST] = "host_missing"
            return self._show_form(user_input, errors)

        if user_input[CONF_TYPE] == CONN_TYPE_CUSTOM_URL:
            if not user_input.get(CONF_URL):
                errors[CONF_URL] = "custom_url_missing"
                return self._show_form(user_input, errors)

            try:
                conn_url = URL(user_input[CONF_URL])
            except ValueError:
                errors[CONF_URL] = "invalid_url"
                return self._show_form(user_input, errors)

            if not conn_url.absolute:
                errors[CONF_URL] = "url_not_absolute"
                return self._show_form(user_input, errors)

        # avoid storing inactive config options in the config entry, also empty ones
        if user_input[CONF_TYPE] != CONN_TYPE_CUSTOM_URL:
            user_input.pop(CONF_URL, None)
        if user_input[CONF_TYPE] in (CONN_TYPE_WEB_FENECON, CONN_TYPE_CUSTOM_URL):
            user_input.pop(CONF_HOST, None)

        try:
            client = OpenEMSClient(
                map_user_input(user_input), async_get_clientsession(self.hass)
            )
        except ValueError:
            if user_input[CONF_TYPE] == CONN_TYPE_CUSTOM_URL:
                errors[CONF_URL] = "invalid_url"
            else:
                errors[CONF_HOST] = "invalid_host"
            return self._show_form(user_input, errors)

        self._config_data = user_input
        async with client:
            try:
                login = await client.connect()
            except OpenEMSAuthError:
                errors[CONF_BASE] = "invalid_auth"
                return self._show_form(user_input, errors)
            except OpenEMSError:
                errors[CONF_BASE] = "cannot_connect"
                return self._show_form(user_input, errors)
            except Exception:
                _LOGGER.exception("Unexpected error while connecting")
                errors[CONF_BASE] = "unknown"
                return self._show_form(user_input, errors)

            try:
                edges = await client.read_edges()
            except OpenEMSError:
                errors[CONF_BASE] = "cannot_read_components"
                return self._show_form(user_input, errors)
            except Exception:
                _LOGGER.exception("Unexpected error while reading the edges")
                errors[CONF_BASE] = "unknown"
                return self._show_form(user_input, errors)

            if login.multi_edge:
                self._edges = [edge for edge in edges if edge.online]
                if not self._edges:
                    errors[CONF_BASE] = "no_edges"
                    return self._show_form(user_input, errors)
                return self.async_show_form(
                    step_id="edges", data_schema=self._step_edges_data_schema()
                )

            if not edges:
                errors[CONF_BASE] = "no_edges"
                return self._show_form(user_input, errors)
            edge_id = edges[0].id
            self._config_data[c.CONF_EDGE] = edge_id
            try:
                hostname = await client.read_edge_hostname(edge_id)
            except OpenEMSError:
                errors[CONF_BASE] = "cannot_read_components"
                return self._show_form(user_input, errors)
            except Exception:
                _LOGGER.exception("Unexpected error while reading the edge")
                errors[CONF_BASE] = "unknown"
                return self._show_form(user_input, errors)
            return await self._create_entry(hostname)

    def _show_form(
        self, user_input: dict[str, Any] | None, errors: dict[str, str]
    ) -> ConfigFlowResult:
        data_schema = self._step_user_data_schema(user_input)
        return self.async_show_form(
            step_id="user", data_schema=data_schema, errors=errors
        )

    def _fems_address_updates(self, hostname: str) -> dict[str, Any] | None:
        """Return the address for an existing entry of the same FEMS.

        A FEMS keeps its unique FEMS number, so a known FEMS at another address
        takes the new address over. Only connections of the same type are updated.
        """
        entry = self.hass.config_entries.async_entry_for_domain_unique_id(
            c.DOMAIN, hostname
        )
        conn_type = self._config_data[CONF_TYPE]
        if (
            entry is None
            or entry.data[CONF_TYPE] != conn_type
            or not is_fems(conn_type, hostname, {})
        ):
            return None
        return {
            key: self._config_data[key]
            for key in (CONF_HOST, CONF_URL)
            if key in self._config_data
        }

    def _abort_if_hostname_in_use(self, hostname: str) -> None:
        """Abort with a hint if an entry with another address has the same hostname.

        Plain OpenEMS edges may keep a default hostname, so the hostname can belong to
        another system. A FEMS is named by its unique FEMS number.
        """
        entry = self.hass.config_entries.async_entry_for_domain_unique_id(
            c.DOMAIN, hostname
        )
        if entry is None or is_fems(self._config_data[CONF_TYPE], hostname, {}):
            return
        if _address(entry.data) != _address(self._config_data):
            raise AbortFlow(
                "hostname_in_use",
                description_placeholders={"hostname": hostname, "title": entry.title},
            )

    async def _create_entry(self, hostname: str) -> ConfigFlowResult:
        # system hostname of the edge (_host/Hostname), not a network address
        await self.async_set_unique_id(hostname)  # pylint: disable=home-assistant-unique-id-ip-based

        self._abort_if_hostname_in_use(hostname)
        self._abort_if_unique_id_configured(
            updates=self._fems_address_updates(hostname)
        )

        return self.async_create_entry(title=hostname, data=self._config_data)

    async def async_step_edges(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle edges selection by user."""
        errors: dict[str, str] = {}
        if user_input is not None:
            edge_id = user_input[CONF_EDGES]
            self._config_data[c.CONF_EDGE] = edge_id
            async with OpenEMSClient(
                map_user_input(self._config_data), async_get_clientsession(self.hass)
            ) as client:
                try:
                    await client.connect()
                except OpenEMSAuthError:
                    # the edges form has no credentials, they are entered in the user step
                    return self._show_form(
                        self._config_data, {CONF_BASE: "invalid_auth"}
                    )
                except OpenEMSError:
                    errors[CONF_BASE] = "cannot_connect"
                except Exception:
                    _LOGGER.exception("Unexpected error while connecting")
                    errors[CONF_BASE] = "unknown"
                else:
                    try:
                        hostname = await client.read_edge_hostname(edge_id)
                    except OpenEMSError:
                        errors[CONF_EDGES] = "error_processing_edge"
                    except Exception:
                        _LOGGER.exception("Unexpected error while reading the edge")
                        errors[CONF_BASE] = "unknown"
                    else:
                        return await self._create_entry(hostname)

        return self.async_show_form(
            step_id="edges", data_schema=self._step_edges_data_schema(), errors=errors
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle a login rejected during setup."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for new credentials and validate them with a login."""
        errors: dict[str, str] = {}
        reauth_entry = self._get_reauth_entry()
        if user_input is not None:
            async with OpenEMSClient(
                map_user_input({**reauth_entry.data, **user_input}),
                async_get_clientsession(self.hass),
            ) as client:
                try:
                    await client.connect()
                    hostname = await client.read_edge_hostname(
                        reauth_entry.data[c.CONF_EDGE]
                    )
                except OpenEMSAuthError:
                    errors[CONF_BASE] = "invalid_auth"
                except OpenEMSError:
                    errors[CONF_BASE] = "cannot_connect"
                except Exception:
                    _LOGGER.exception("Unexpected error during reauthentication")
                    errors[CONF_BASE] = "unknown"
                else:
                    await self.async_set_unique_id(hostname)  # pylint: disable=home-assistant-unique-id-ip-based
                    self._abort_if_unique_id_mismatch()
                    return self.async_update_reload_and_abort(
                        reauth_entry, data_updates=user_input
                    )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_USERNAME, default=reauth_entry.data[CONF_USERNAME]
                    ): str,
                    probatio.Required(CONF_PASSWORD): PASSWORD_SELECTOR,
                }
            ),
            description_placeholders={"name": reauth_entry.title},
            errors=errors,
        )
