"""Resolve application credentials used by the domestic account-center client."""

from .const import DOMESTIC_APP_SECRET


def application_secret(country: str) -> str:
    """Return the mainland-China app secret, or empty for overseas accounts.

    Overseas QR login and token refresh use the built-in clientId only.
    """
    if country != "CN":
        return ""
    return DOMESTIC_APP_SECRET
