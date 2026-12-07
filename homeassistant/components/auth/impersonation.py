"""Helpers for impersonation sessions."""

from homeassistant.auth.models import RefreshToken
from homeassistant.core import HomeAssistant, callback


@callback
def async_get_impersonation_token(
    hass: HomeAssistant, refresh_token_id: str | None
) -> RefreshToken | None:
    """Return the refresh token if it belongs to an impersonation session."""
    if (
        refresh_token_id
        and (token := hass.auth.async_get_refresh_token(refresh_token_id))
        and token.impersonator_user_id
    ):
        return token
    return None
