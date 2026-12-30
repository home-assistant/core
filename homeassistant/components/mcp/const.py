"""Constants for the Model Context Protocol integration."""

DOMAIN = "mcp"

# The apex host redirects to www. The metadata document must be fetched
# directly, so the client id is the www URL.
CIMD_CLIENT_ID = "https://www.home-assistant.io/mcp/oauth-client.json"
# A dot cannot appear in ApplicationCredentialsStorageCollection ids, which
# are slugified as mcp_<client_id>.
CIMD_AUTH_IMPLEMENTATION = "mcp.client_metadata"

CONF_AUTHORIZATION_URL = "authorization_url"
CONF_TOKEN_URL = "token_url"
CONF_SCOPE = "scope"
CONF_SLUG = "slug"
CONF_SERVER_NAME = "server_name"

# Providers such as OpenAI and Anthropic reject tool names longer than this
MAX_TOOL_NAME_LENGTH = 64
MAX_NAMESPACE_LENGTH = 24
