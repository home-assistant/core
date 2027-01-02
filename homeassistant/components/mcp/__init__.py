"""The Model Context Protocol integration."""

from dataclasses import dataclass
import hashlib
from typing import cast, override

from homeassistant.components.application_credentials import AuthorizationServer
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_API_TOKEN, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_entry_oauth2_flow, llm
from homeassistant.util import slugify

from .application_credentials import (
    McpClientMetadataImplementation,
    authorization_server_context,
)
from .const import (
    CIMD_AUTH_IMPLEMENTATION,
    CONF_AUTHORIZATION_URL,
    CONF_SERVER_NAME,
    CONF_SLUG,
    CONF_TOKEN_URL,
    DOMAIN,
    MAX_NAMESPACE_LENGTH,
    MAX_TOOL_NAME_LENGTH,
)
from .coordinator import (
    ModelContextProtocolConfigEntry,
    ModelContextProtocolCoordinator,
    TokenManager,
)

__all__ = [
    "DOMAIN",
]

API_PROMPT = "The following tools are available from a remote server named {name}."


async def async_get_config_entry_implementation(
    hass: HomeAssistant, entry: ModelContextProtocolConfigEntry
) -> config_entry_oauth2_flow.AbstractOAuth2BaseImplementation | None:
    """OAuth implementation for the config entry."""
    if "auth_implementation" not in entry.data:
        return None
    if entry.data["auth_implementation"] == CIMD_AUTH_IMPLEMENTATION:
        return McpClientMetadataImplementation(
            hass,
            entry.data[CONF_AUTHORIZATION_URL],
            entry.data[CONF_TOKEN_URL],
            entry.data[CONF_URL],
        )
    with authorization_server_context(
        AuthorizationServer(
            authorize_url=entry.data[CONF_AUTHORIZATION_URL],
            token_url=entry.data[CONF_TOKEN_URL],
        ),
        entry.data[CONF_URL],
    ):
        return await config_entry_oauth2_flow.async_get_config_entry_implementation(
            hass, entry
        )


def _load_jsonschema() -> None:
    """Load jsonschema and its bundled metaschemas.

    The MCP client imports them lazily to validate tool output, which would
    otherwise do blocking file I/O in the event loop on the first tool call.
    """
    from jsonschema.validators import Draft202012Validator  # noqa: PLC0415

    Draft202012Validator.check_schema({})


async def _create_token_manager(
    hass: HomeAssistant, entry: ModelContextProtocolConfigEntry
) -> TokenManager | None:
    """Create a token manager for the config entry.

    OAuth takes precedence over a token provided by the app discovery.
    Returns None if the server does not require authentication.
    """
    implementation = await async_get_config_entry_implementation(hass, entry)
    if not implementation:
        if CONF_API_TOKEN not in entry.data:
            return None

        # Read on every request, as ongoing conversations keep their tools
        # when a new token reloads the entry
        async def api_token_manager() -> str:
            return cast(str, entry.data[CONF_API_TOKEN])

        return api_token_manager

    session = config_entry_oauth2_flow.OAuth2Session(hass, entry, implementation)

    async def token_manager() -> str:
        await session.async_ensure_token_valid()
        return cast(str, session.token[CONF_ACCESS_TOKEN])

    return token_manager


async def async_setup_entry(
    hass: HomeAssistant, entry: ModelContextProtocolConfigEntry
) -> None:
    """Set up Model Context Protocol from a config entry."""
    await hass.async_add_executor_job(_load_jsonschema)
    token_manager = await _create_token_manager(hass, entry)
    coordinator = ModelContextProtocolCoordinator(hass, entry, token_manager)
    await coordinator.async_config_entry_first_refresh()

    # Stored so the tool prefix does not depend on which other servers are loaded
    assert coordinator.server_info is not None
    server_name = coordinator.server_info.server_info.name
    if entry.data.get(CONF_SERVER_NAME) != server_name:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_SERVER_NAME: server_name}
        )

    api_id = f"{DOMAIN}-{entry.data.get(CONF_SLUG, entry.entry_id)}"
    unsub = llm.async_register_api(
        hass,
        ModelContextProtocolAPI(
            hass=hass,
            id=api_id,
            name=entry.title,
            coordinator=coordinator,
        ),
    )
    entry.async_on_unload(unsub)

    entry.runtime_data = coordinator


async def async_unload_entry(
    hass: HomeAssistant, entry: ModelContextProtocolConfigEntry
) -> None:
    """Unload a config entry."""


@dataclass(kw_only=True)
class ModelContextProtocolAPI(llm.API):
    """Define an object to hold the Model Context Protocol API."""

    coordinator: ModelContextProtocolCoordinator

    @override
    async def async_get_api_instance(
        self, llm_context: llm.LLMContext
    ) -> llm.APIInstance:
        """Return the instance of the API."""
        namespace = self._namespace()
        return llm.APIInstance(
            self,
            API_PROMPT.format(name=self.name),
            llm_context,
            tools=[_namespaced_tool(namespace, tool) for tool in self.coordinator.data],
        )

    def _namespace(self) -> str:
        """Return the prefix that groups the tools of this server.

        Remote tool names are not unique across servers. Every server that
        shares its name with another entry gets the end of its entry ID added,
        whether or not the other entry is loaded.
        """
        entry = self.coordinator.config_entry
        namespace = _server_prefix(entry.data[CONF_SERVER_NAME])
        if any(
            other.entry_id != entry.entry_id
            and _server_prefix(other.data.get(CONF_SERVER_NAME)) == namespace
            for other in self.hass.config_entries.async_entries(DOMAIN)
        ):
            suffix = f"-{entry.entry_id[-4:].lower()}"
            return namespace[: MAX_NAMESPACE_LENGTH - len(suffix)] + suffix
        return namespace


def _server_prefix(server_name: str | None) -> str:
    """Return the prefix for a server name, shortened to a fixed length."""
    return slugify(server_name, separator="-")[:MAX_NAMESPACE_LENGTH]


def _namespaced_tool(namespace: str, tool: llm.Tool) -> llm.Tool:
    """Prefix a tool name and keep the result within the provider limit.

    A long name is cut and gets a hash of the original, so cut names stay
    unique. The wrapper still calls the server with the original name.
    """
    namespaced = llm.NamespacedTool(namespace, tool)
    if len(namespaced.name) > MAX_TOOL_NAME_LENGTH:
        digest = hashlib.sha256(tool.name.encode()).hexdigest()[:8]
        keep = MAX_TOOL_NAME_LENGTH - len(namespace) - len("__") - len(digest) - 1
        namespaced.name = f"{namespace}__{tool.name[:keep]}_{digest}"
    return namespaced
