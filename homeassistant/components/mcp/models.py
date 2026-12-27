"""Models for the Model Context Protocol integration."""

from typing import NotRequired, TypedDict


class MCPServerDiscoveryInfo(TypedDict):
    """MCP server that another integration hands over in an integration discovery.

    A later discovery with the same unique ID updates the URL and token.
    """

    name: str
    unique_id: str
    url: str
    token: NotRequired[str]
