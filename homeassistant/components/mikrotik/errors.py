"""Errors for the Mikrotik component."""

from homeassistant.exceptions import HomeAssistantError


class CannotConnect(HomeAssistantError):
    """Unable to connect to the hub."""


class LoginError(HomeAssistantError):
    """Component got logged out."""


class RouterOSError(CannotConnect):
    """An unclassified RouterOS API error."""


class InvalidCertificate(HomeAssistantError):
    """The router TLS certificate could not be verified."""
