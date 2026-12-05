"""Support for alexa Smart Home Skill API."""

import asyncio
import logging
from typing import Any, override

from aiohttp import web
import probatio
from yarl import URL

from homeassistant import core
from homeassistant.auth.models import User
from homeassistant.components.http import (
    KEY_HASS,
    HomeAssistantRequest,
    HomeAssistantView,
)
from homeassistant.const import (
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_DESCRIPTION,
    CONF_NAME,
)
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import (
    config_validation as cv,
    entity_registry as er,
    entityfilter,
    start,
)
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.hass_dict import HassKey

from .auth import Auth
from .config import ENTITY_SETTINGS_VERSION, AbstractConfig
from .const import (
    API_DIRECTIVE,
    API_ENDPOINT,
    API_HEADER,
    CONF_DISPLAY_CATEGORIES,
    CONF_ENDPOINT,
    CONF_ENTITY_CONFIG,
    CONF_FILTER,
    CONF_LOCALE,
    CONF_SUPPORTED_LOCALES,
    DOMAIN,
    EVENT_ALEXA_SMART_HOME,
)
from .diagnostics import async_redact_auth_data
from .entities import async_get_entities
from .errors import AlexaBridgeUnreachableError, AlexaError
from .handlers import HANDLERS
from .state_report import AlexaDirective

_LOGGER = logging.getLogger(__name__)
SMART_HOME_HTTP_ENDPOINT = "/api/alexa/smart_home"
DATA_SMART_HOME_VIEW: HassKey[SmartHomeView] = HassKey("alexa_smart_home_view")
DEFAULT_LOCALE = "en-US"
_AUTH_CONFIG_KEYS = (CONF_CLIENT_ID, CONF_CLIENT_SECRET)

# https://developer.amazon.com/en-US/docs/alexa/smarthome/send-events.html#endpoints
VALID_ENDPOINTS = [
    "https://api.amazonalexa.com/v3/events",
    "https://api.eu.amazonalexa.com/v3/events",
    "https://api.fe.amazonalexa.com/v3/events",
]

ALEXA_ENTITY_SCHEMA = probatio.Schema(
    {
        probatio.Optional(CONF_DESCRIPTION): cv.string,
        probatio.Optional(CONF_DISPLAY_CATEGORIES): cv.string,
        probatio.Optional(CONF_NAME): cv.string,
    }
)

SMART_HOME_SCHEMA = probatio.Schema(
    {
        probatio.Optional(CONF_ENDPOINT): probatio.All(
            probatio.Lower, probatio.In(VALID_ENDPOINTS)
        ),
        probatio.Optional(CONF_CLIENT_ID): cv.string,
        probatio.Optional(probatio.Secret(CONF_CLIENT_SECRET)): cv.string,
        probatio.Optional(CONF_LOCALE, default=DEFAULT_LOCALE): probatio.In(
            CONF_SUPPORTED_LOCALES
        ),
        probatio.Optional(CONF_FILTER, default={}): entityfilter.FILTER_SCHEMA,
        probatio.Optional(CONF_ENTITY_CONFIG): {cv.entity_id: ALEXA_ENTITY_SCHEMA},
    }
)


class AlexaConfig(AbstractConfig):
    """Alexa config."""

    _auth: Auth | None
    _active = True

    def __init__(
        self,
        hass: HomeAssistant,
        config: ConfigType,
        *,
        auth: Auth | None = None,
    ) -> None:
        """Initialize Alexa config."""
        super().__init__(hass)
        self._authorization_lock = asyncio.Lock()
        self._config = config

        self._startup_credentials = {key: config.get(key) for key in _AUTH_CONFIG_KEYS}
        if auth is not None:
            self._auth = auth
        elif config.get(CONF_CLIENT_ID) and config.get(CONF_CLIENT_SECRET):
            self._auth = Auth(hass, config[CONF_CLIENT_ID], config[CONF_CLIENT_SECRET])
        else:
            self._auth = None

    async def async_replace(self, config: ConfigType | None) -> AlexaConfig:
        """Prepare a new configuration and retire this one."""
        async with self._authorization_lock:
            if config is not None:
                for key, value in self._startup_credentials.items():
                    if config.get(key) != value:
                        raise ServiceValidationError(
                            translation_domain=DOMAIN,
                            translation_key="restart_required",
                            translation_placeholders={"option": key},
                        )

            replacement = AlexaConfig(self.hass, config or {}, auth=self._auth)
            replacement._startup_credentials = self._startup_credentials
            replacement._active = config is not None
            replacement._store = self._store

            if replacement.should_report_state:
                await replacement.async_enable_proactive_mode()

            self._active = False
            await self.async_disable_proactive_mode()
            return replacement

    @override
    async def set_authorized(self, authorized: bool) -> None:
        """Reject directives and ignore late deauthorization after reload."""
        async with self._authorization_lock:
            if not authorized and not self._active:
                return
            self._check_active()
            await super().set_authorized(authorized)

    def _check_active(self) -> None:
        """Reject Alexa requests after this configuration has been retired."""
        if not self._active:
            raise AlexaBridgeUnreachableError("Alexa Smart Home configuration changed")

    @override
    async def async_initialize(self) -> None:
        """Initialize the config and migrate the entity settings."""
        await super().async_initialize()

        if self._store.entity_settings_version < ENTITY_SETTINGS_VERSION:
            # Discovery needs the entity states
            start.async_at_started(self.hass, self._async_migrate_entity_settings)

    async def _async_migrate_entity_settings(self, _: HomeAssistant) -> None:
        """Migrate the entity settings to the current version."""
        # v2: preserve the pre-migration name of exposed entities as an alias
        for entity in async_get_entities(self.hass, self):
            entity_id = entity.entity_id
            if CONF_NAME in self.entity_config.get(entity_id, {}):
                continue
            if self.should_expose(entity_id):
                er.async_preserve_compat_name_as_alias(self.hass, entity_id)
        await self._store.async_set_entity_settings_version(ENTITY_SETTINGS_VERSION)

    @override
    def is_active(self) -> bool:
        """Return whether the Smart Home API is enabled."""
        return self._active

    @property
    @override
    def supports_auth(self) -> bool:
        """Return if config supports auth."""
        return self._auth is not None

    @property
    @override
    def should_report_state(self) -> bool:
        """Return if we should proactively report states."""
        return (
            self._active
            and self._auth is not None
            and self.endpoint is not None
            and self.authorized
        )

    @property
    @override
    def endpoint(self) -> str | URL | None:
        """Endpoint for report state."""
        return self._config.get(CONF_ENDPOINT)

    @property
    @override
    def entity_config(self) -> dict[str, Any]:
        """Return entity config."""
        return self._config.get(CONF_ENTITY_CONFIG) or {}

    @property
    @override
    def locale(self) -> str | None:
        """Return config locale."""
        return self._config.get(CONF_LOCALE)

    @core.callback
    @override
    def user_identifier(self) -> str:
        """Return an identifier for the user that represents this config."""
        return ""

    @core.callback
    @override
    def should_expose(self, entity_id: str) -> bool:
        """If an entity should be exposed."""
        if not self._config[CONF_FILTER].empty_filter:
            return bool(self._config[CONF_FILTER](entity_id))

        entity_registry = er.async_get(self.hass)
        if registry_entry := entity_registry.async_get(entity_id):
            auxiliary_entity = (
                registry_entry.entity_category is not None
                or registry_entry.hidden_by is not None
            )
        else:
            auxiliary_entity = False
        return not auxiliary_entity

    @core.callback
    @override
    def async_invalidate_access_token(self) -> None:
        """Invalidate access token."""
        if not self._active:
            return

        assert self._auth is not None
        self._auth.async_invalidate_access_token()

    @override
    async def async_get_access_token(self) -> str | None:
        """Get an access token."""
        assert self._auth is not None
        return await self._auth.async_get_access_token()

    @override
    async def async_accept_grant(self, code: str) -> str | None:
        """Accept a grant."""
        assert self._auth is not None
        async with self._authorization_lock:
            self._check_active()
            return await self._auth.async_do_auth(code)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> None:
    """Activate Smart Home functionality of Alexa component.

    This is optional, triggered by having a `smart_home:` sub-section in the
    alexa configuration.

    Even if that's disabled, the functionality in this module may still be used
    by the cloud component which will call async_handle_message directly.
    """
    smart_home_config = AlexaConfig(hass, config)
    await smart_home_config.async_initialize()
    view = SmartHomeView(smart_home_config)
    hass.http.register_view(view)

    if smart_home_config.should_report_state:
        await smart_home_config.async_enable_proactive_mode()

    hass.data[DATA_SMART_HOME_VIEW] = view


class SmartHomeView(HomeAssistantView):
    """Expose Smart Home v3 payload interface via HTTP POST."""

    url = SMART_HOME_HTTP_ENDPOINT
    name = "api:alexa:smart_home"

    def __init__(self, smart_home_config: AlexaConfig) -> None:
        """Initialize."""
        self.smart_home_config = smart_home_config

    async def post(self, request: HomeAssistantRequest) -> web.Response | bytes:
        """Handle Alexa Smart Home requests.

        The Smart Home API requires the endpoint to be implemented in AWS
        Lambda, which will need to forward the requests to here and pass back
        the response.
        """
        hass = request.app[KEY_HASS]
        user: User = request["hass_user"]
        message: dict[str, Any] = await request.json()

        if _LOGGER.isEnabledFor(logging.DEBUG):
            endpoint_id = (
                message.get(API_DIRECTIVE, {}).get(API_ENDPOINT, {}).get("endpointId")
            )
            _LOGGER.debug(
                "Received Alexa Smart Home request for entity %s: %s",
                endpoint_id.replace("#", ".")
                if isinstance(endpoint_id, str)
                else endpoint_id,
                async_redact_auth_data(message),
            )

        response = await async_handle_message(
            hass,
            self.smart_home_config,
            message,
            context=core.Context(user_id=user.id),
            enabled=self.smart_home_config.is_active(),
        )
        if _LOGGER.isEnabledFor(logging.DEBUG):
            _LOGGER.debug(
                "Sending Alexa Smart Home response: %s",
                async_redact_auth_data(response),
            )

        return b"" if response is None else self.json(response)


async def async_handle_message(
    hass: HomeAssistant,
    config: AbstractConfig,
    request: dict[str, Any],
    context: Context | None = None,
    enabled: bool = True,
) -> dict[str, Any]:
    """Handle incoming API messages.

    If enabled is False, the response to all messages will be a
    BRIDGE_UNREACHABLE error. This can be used if the API has been disabled in
    configuration.
    """
    assert request[API_DIRECTIVE][API_HEADER]["payloadVersion"] == "3"

    if context is None:
        context = Context()

    directive = AlexaDirective(request)

    try:
        if not enabled:
            raise AlexaBridgeUnreachableError(  # noqa: TRY301
                "Alexa API not enabled in Home Assistant configuration"
            )

        await config.set_authorized(True)

        if directive.has_endpoint:
            directive.load_entity(hass, config)

        funct_ref = HANDLERS.get((directive.namespace, directive.name))
        if funct_ref:
            response = await funct_ref(hass, config, directive, context)
            if directive.has_endpoint:
                response.merge_context_properties(directive.endpoint)
        else:
            _LOGGER.warning(
                "Unsupported API request %s/%s", directive.namespace, directive.name
            )
            response = directive.error()
    except AlexaError as err:
        response = directive.error(
            error_type=str(err.error_type),
            error_message=err.error_message,
            payload=err.payload,
        )
    except Exception:
        _LOGGER.exception(
            "Uncaught exception processing Alexa %s/%s request (%s)",
            directive.namespace,
            directive.name,
            directive.entity_id or "-",
        )
        response = directive.error(error_message="Unknown error")

    request_info: dict[str, Any] = {
        "namespace": directive.namespace,
        "name": directive.name,
    }

    if directive.entity_id is not None:
        request_info["entity_id"] = directive.entity_id

    hass.bus.async_fire(
        EVENT_ALEXA_SMART_HOME,
        {
            "request": request_info,
            "response": {"namespace": response.namespace, "name": response.name},
        },
        context=context,
    )

    return response.serialize()
