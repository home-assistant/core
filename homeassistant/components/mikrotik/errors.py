"""Errors for the Mikrotik component."""

from homeassistant.exceptions import HomeAssistantError


class CannotConnect(HomeAssistantError):
    """Unable to connect to the hub."""


class LoginError(HomeAssistantError):
    """Component got logged out."""


class InvalidCertificate(HomeAssistantError):
    """The router TLS certificate could not be verified."""


class InvalidCA(HomeAssistantError):
    """The configured CA bundle could not be loaded."""


class SSLCARequiresSSL(HomeAssistantError):
    """A CA bundle was configured without enabling SSL."""


class DefaultTrustStoreError(HomeAssistantError):
    """Home Assistant's default CA bundle could not be loaded."""
