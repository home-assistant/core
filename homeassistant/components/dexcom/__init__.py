"""The Dexcom integration."""

from pydexcom import Dexcom, Region
from pydexcom.errors import AccountError, SessionError

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from .const import CONF_ACCOUNT_ID, CONF_SERVER, DOMAIN, PLATFORMS, SERVER_OUS
from .coordinator import DexcomConfigEntry, DexcomCoordinator


async def async_setup_entry(hass: HomeAssistant, entry: DexcomConfigEntry) -> None:
    """Set up Dexcom from a config entry."""
    account_id: str | None = entry.data.get(CONF_ACCOUNT_ID)
    try:
        dexcom = await hass.async_add_executor_job(
            lambda: Dexcom(
                account_id=account_id,
                username=None if account_id else entry.data[CONF_USERNAME],
                password=entry.data[CONF_PASSWORD],
                region=Region.OUS
                if entry.data[CONF_SERVER] == SERVER_OUS
                else Region.US,
            )
        )
    except AccountError as error:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="account_error",
        ) from error
    except SessionError as error:
        raise ConfigEntryNotReady from error

    if account_id is None:
        # Logging in by account ID skips the username lookup on later setups
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_ACCOUNT_ID: dexcom.account_id}
        )

    coordinator = DexcomCoordinator(hass, entry=entry, dexcom=dexcom)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: DexcomConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
