"""Resolve application credentials used by the domestic account-center client."""

from .const import DOMESTIC_APP_SECRET, DOMAIN


def application_secret(hass, country: str) -> str:
    """Return the mainland-China app secret, or empty for overseas accounts.

    Overseas QR login and token refresh use the built-in clientId only. A
    leftover ``overseas_client_secret`` in configuration.yaml is ignored.
    """
    if country != "CN":
        return ""
    config = hass.data.get(DOMAIN, {})
    return str(config.get("domestic_app_secret") or DOMESTIC_APP_SECRET)
