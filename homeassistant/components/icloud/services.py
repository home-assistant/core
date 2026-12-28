"""The iCloud component."""

import asyncio
from enum import StrEnum

import probatio

from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers import config_validation as cv

from .account import IcloudAccount, IcloudConfigEntry
from .const import DOMAIN


class IcloudService(StrEnum):
    """Store keys for iCloud services."""

    UPDATE = "update"
    PLAY_SOUND = "play_sound"
    DISPLAY_MESSAGE = "display_message"
    LOST_DEVICE = "lost_device"


class IcloudServiceArgument(StrEnum):
    """Store keys for iCloud service arguments."""

    ACCOUNT = "account"
    DEVICE_NAME = "device_name"
    MESSAGE = "message"
    SOUND = "sound"
    NUMBER = "number"


SERVICE_SCHEMA = probatio.Schema(
    {probatio.Optional(IcloudServiceArgument.ACCOUNT): cv.string}
)

SERVICE_SCHEMA_PLAY_SOUND = probatio.Schema(
    {
        probatio.Required(IcloudServiceArgument.ACCOUNT): cv.string,
        probatio.Required(IcloudServiceArgument.DEVICE_NAME): cv.string,
    }
)

SERVICE_SCHEMA_DISPLAY_MESSAGE = probatio.Schema(
    {
        probatio.Required(IcloudServiceArgument.ACCOUNT): cv.string,
        probatio.Required(IcloudServiceArgument.DEVICE_NAME): cv.string,
        probatio.Required(IcloudServiceArgument.MESSAGE): cv.string,
        probatio.Optional(IcloudServiceArgument.SOUND): cv.boolean,
    }
)

SERVICE_SCHEMA_LOST_DEVICE = probatio.Schema(
    {
        probatio.Required(IcloudServiceArgument.ACCOUNT): cv.string,
        probatio.Required(IcloudServiceArgument.DEVICE_NAME): cv.string,
        probatio.Required(IcloudServiceArgument.NUMBER): cv.string,
        probatio.Required(IcloudServiceArgument.MESSAGE): cv.string,
    }
)


async def async_device_action(service: ServiceCall) -> None:
    """Resolve devices and perform the action while holding the account session."""
    data = service.data
    account = _get_account(service.hass, data[IcloudServiceArgument.ACCOUNT])

    def run() -> None:
        for device in account.get_devices_with_name(
            data[IcloudServiceArgument.DEVICE_NAME]
        ):
            match service.service:
                case IcloudService.PLAY_SOUND:
                    device.play_sound()
                case IcloudService.DISPLAY_MESSAGE:
                    device.display_message(
                        data[IcloudServiceArgument.MESSAGE],
                        data.get(IcloudServiceArgument.SOUND, False),
                    )
                case IcloudService.LOST_DEVICE:
                    device.lost_device(
                        data[IcloudServiceArgument.NUMBER],
                        data[IcloudServiceArgument.MESSAGE],
                    )

    await account.async_run_device_action(run)


async def async_update_account(service: ServiceCall) -> None:
    """Call the update function of an iCloud account."""
    if (account := service.data.get(IcloudServiceArgument.ACCOUNT)) is None:
        entries: list[IcloudConfigEntry] = (
            service.hass.config_entries.async_loaded_entries(DOMAIN)
        )
        await asyncio.gather(*(entry.runtime_data.async_update() for entry in entries))
    else:
        await _get_account(service.hass, account).async_update()


def _get_account(hass: HomeAssistant, account_identifier: str) -> IcloudAccount:
    if account_identifier is None:
        return None

    entry: IcloudConfigEntry
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        if entry.runtime_data.username == account_identifier:
            return entry.runtime_data

    raise ValueError(f"No iCloud account with username or name {account_identifier}")


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register iCloud services."""

    hass.services.async_register(
        DOMAIN,
        IcloudService.PLAY_SOUND,
        async_device_action,
        schema=SERVICE_SCHEMA_PLAY_SOUND,
    )

    hass.services.async_register(
        DOMAIN,
        IcloudService.DISPLAY_MESSAGE,
        async_device_action,
        schema=SERVICE_SCHEMA_DISPLAY_MESSAGE,
    )

    hass.services.async_register(
        DOMAIN,
        IcloudService.LOST_DEVICE,
        async_device_action,
        schema=SERVICE_SCHEMA_LOST_DEVICE,
    )

    hass.services.async_register(
        DOMAIN, IcloudService.UPDATE, async_update_account, schema=SERVICE_SCHEMA
    )
