"""MCP server discovery data."""

from dataclasses import dataclass

from homeassistant.data_entry_flow import BaseServiceInfo


@dataclass(slots=True, kw_only=True)
class MCPServerDiscoveryInfo(BaseServiceInfo):
    """MCP server that an integration hands over to the MCP integration.

    Passed as the data of an integration discovery flow of the MCP
    integration. A later discovery by the same integration with the same
    unique ID replaces the values stored for the server.
    """

    domain: str
    """Domain of the integration that provides the server."""

    name: str
    """Name of the server to show to the user."""

    unique_id: str
    """ID of the server, unique within the providing integration."""

    url: str
    """URL of the server."""

    token: str | None = None
    """Bearer token for the server, None if it needs none."""

    requires_admin: bool = True
    """If the tools of the server are limited to admin users."""

    forward_user_id: bool = False
    """If a tool call carries the ID of the Home Assistant user who made it."""
