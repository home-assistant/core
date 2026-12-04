"""The Panasonic Viera integration."""

from collections.abc import Callable
from functools import partial
import logging
from typing import Any
from urllib.error import HTTPError, URLError
from uuid import UUID

from panasonic_viera import EncryptionRequired, Keys, RemoteControl, SOAPError
import probatio
from probatio.humanize import humanize_error

from homeassistant.components.media_player import MediaPlayerState, MediaType
from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_NAME, CONF_PORT, Platform
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.script import Script, async_validate_actions_config
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import yaml as yaml_util
from homeassistant.util.hass_dict import HassKey

from .const import (
    ATTR_DEVICE_INFO,
    ATTR_UDN,
    CONF_APP_ID,
    CONF_ENCRYPTION_KEY,
    CONF_ON_ACTION,
    DEFAULT_NAME,
    DEFAULT_PORT,
    DOMAIN,
)

type PanasonicVieraConfigEntry = ConfigEntry[Remote]

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = probatio.Schema(
    {
        DOMAIN: probatio.All(
            probatio.EnsureList(),
            [
                probatio.Schema(
                    {
                        probatio.Required(CONF_HOST): cv.string,
                        probatio.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
                        probatio.Optional(
                            CONF_PORT, default=DEFAULT_PORT
                        ): probatio.Port(),
                        probatio.Optional(CONF_ON_ACTION): cv.SCRIPT_SCHEMA,
                    }
                )
            ],
        )
    },
    extra=probatio.ALLOW_EXTRA,
)

PLATFORMS = [Platform.MEDIA_PLAYER, Platform.REMOTE]

# The validated turn on actions from configuration.yaml, by host
DATA_TURN_ON_ACTIONS: HassKey[dict[str, list[ConfigType]]] = HassKey(DOMAIN)


def _turn_on_action_issue_id(entry_id: str) -> str:
    """Return the id of the issue raised when a stored turn on action is dropped."""
    return f"turn_on_action_removed_{entry_id}"


def mac_from_udn(udn: str) -> str | None:
    """Return the MAC address a UDN is built from, if any.

    Panasonic TVs use time-based UUIDs (RFC 4122 version 1), whose node field
    is the MAC address of the device, e.g. uuid:4D454930-0100-1000-8001-D8AFF1123456
    for a TV whose Ethernet MAC address is D8:AF:F1:12:34:56.
    """
    try:
        uuid = UUID(udn.removeprefix("uuid:"))
    except ValueError:
        return None
    # A node that is not a MAC address has the multicast bit set (RFC 4122 §4.5)
    if uuid.version != 1 or not uuid.node or uuid.node & (1 << 40):
        return None
    return format_mac(f"{uuid.node:012x}")


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up Panasonic Viera from configuration.yaml."""
    turn_on_actions: dict[str, list[ConfigType]] = {}
    hass.data[DATA_TURN_ON_ACTIONS] = turn_on_actions

    if DOMAIN not in config:
        return True

    for conf in config[DOMAIN]:
        import_data = dict(conf)
        # The action holds objects that cannot be stored, it is never imported
        if (actions := import_data.pop(CONF_ON_ACTION, None)) is not None:
            try:
                validated_actions = await async_validate_actions_config(hass, actions)
            except (probatio.Invalid, HomeAssistantError) as err:
                _LOGGER.error(
                    "Invalid %s for %s: %s",
                    CONF_ON_ACTION,
                    conf[CONF_HOST],
                    humanize_error(actions, err)
                    if isinstance(err, probatio.Invalid)
                    else err,
                )
            else:
                turn_on_actions[conf[CONF_HOST]] = validated_actions
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN, context={"source": SOURCE_IMPORT}, data=import_data
            )
        )

    return True


async def async_migrate_entry(
    hass: HomeAssistant, config_entry: PanasonicVieraConfigEntry
) -> None:
    """Migrate an old config entry."""
    if config_entry.version == 1 and config_entry.minor_version < 2:
        data = dict(config_entry.data)
        stored_actions = data.get(CONF_ON_ACTION)
        # Older versions read the key, keep it so they can still set up the entry
        data[CONF_ON_ACTION] = None
        if (
            stored_actions is not None
            and data[CONF_HOST] not in hass.data[DATA_TURN_ON_ACTIONS]
        ):
            ir.async_create_issue(
                hass,
                DOMAIN,
                _turn_on_action_issue_id(config_entry.entry_id),
                config_entry_id=config_entry.entry_id,
                is_fixable=False,
                is_persistent=True,
                learn_more_url="https://www.home-assistant.io/integrations/panasonic_viera",
                severity=ir.IssueSeverity.WARNING,
                translation_key="turn_on_action_removed",
                translation_placeholders={
                    "name": config_entry.title,
                    "config": yaml_util.dump(
                        {
                            DOMAIN: [
                                {
                                    CONF_HOST: data[CONF_HOST],
                                    CONF_ON_ACTION: stored_actions,
                                }
                            ]
                        }
                    ),
                },
            )
        hass.config_entries.async_update_entry(config_entry, data=data, minor_version=2)


async def async_setup_entry(
    hass: HomeAssistant, config_entry: PanasonicVieraConfigEntry
) -> None:
    """Set up Panasonic Viera from a config entry."""
    config = config_entry.data

    host = config[CONF_HOST]
    port = config[CONF_PORT]

    on_action: Script | None = None
    if (actions := hass.data[DATA_TURN_ON_ACTIONS].get(host)) is not None:
        on_action = Script(hass, actions, config[CONF_NAME], DOMAIN)
        ir.async_delete_issue(
            hass, DOMAIN, _turn_on_action_issue_id(config_entry.entry_id)
        )

    params = {}
    if CONF_APP_ID in config and CONF_ENCRYPTION_KEY in config:
        params["app_id"] = config[CONF_APP_ID]
        params["encryption_key"] = config[CONF_ENCRYPTION_KEY]

    remote = Remote(hass, host, port, on_action, **params)
    await remote.async_create_remote_control(during_setup=True)

    config_entry.runtime_data = remote

    # Add device_info to older config entries
    if ATTR_DEVICE_INFO not in config or config[ATTR_DEVICE_INFO] is None:
        device_info = await remote.async_get_device_info()
        unique_id = config_entry.unique_id
        if device_info is None:
            _LOGGER.error(
                "Couldn't gather device info; Please restart Home Assistant with your"
                " TV turned on and connected to your network"
            )
        else:
            unique_id = device_info[ATTR_UDN]
        hass.config_entries.async_update_entry(
            config_entry,
            unique_id=unique_id,
            data={**config, ATTR_DEVICE_INFO: device_info},
        )

    if (
        CONF_MAC not in config_entry.data
        and (device_info := config_entry.data[ATTR_DEVICE_INFO]) is not None
        and (mac := mac_from_udn(device_info[ATTR_UDN])) is not None
    ):
        hass.config_entries.async_update_entry(
            config_entry, data={**config_entry.data, CONF_MAC: mac}
        )

    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)


async def async_unload_entry(
    hass: HomeAssistant, config_entry: PanasonicVieraConfigEntry
) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(config_entry, PLATFORMS)


class Remote:
    """The Remote class.

    It stores the TV properties and the remote control
    connection itself.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        host: str,
        port: int,
        on_action: Script | None = None,
        app_id: str | None = None,
        encryption_key: str | None = None,
    ) -> None:
        """Initialize the Remote class."""
        self._hass = hass

        self._host = host
        self._port = port

        self._on_action = on_action

        self._app_id = app_id
        self._encryption_key = encryption_key

        self._control: RemoteControl | None = None
        self.state: MediaPlayerState | None = None
        self.available: bool = False
        self.volume: float = 0
        self.muted: bool = False
        self.playing: bool = True
        # Input selection relies on the optional PAC service of the TV.
        # None until probed, an empty list when the TV does not support it.
        self.source_list: list[str] | None = None
        self.source: str | None = None

    async def async_create_remote_control(self, during_setup: bool = False) -> None:
        """Create remote control."""
        try:
            params = {}
            if self._app_id and self._encryption_key:
                params["app_id"] = self._app_id
                params["encryption_key"] = self._encryption_key

            self._control = await self._hass.async_add_executor_job(
                partial(RemoteControl, self._host, self._port, **params)
            )

            if during_setup:
                await self.async_update()
        except (URLError, SOAPError, OSError) as err:
            _LOGGER.debug("Could not establish remote connection: %s", err)
            self._control = None
            self.state = MediaPlayerState.OFF
            self.available = self._on_action is not None
        except Exception:
            _LOGGER.exception("An unknown error occurred")
            self._control = None
            self.state = MediaPlayerState.OFF
            self.available = self._on_action is not None

    async def async_update(self) -> None:
        """Update device data."""
        if self._control is None:
            await self.async_create_remote_control()
            return

        await self._handle_errors(self._update)

    def _update(self) -> None:
        """Retrieve the latest data."""
        assert self._control is not None
        self.muted = self._control.get_mute()
        self.volume = self._control.get_volume() / 100
        self._update_source()

    def _update_source(self) -> None:
        """Retrieve the available inputs and the current one, if supported."""
        assert self._control is not None
        if self.source_list is None:
            try:
                self.source_list = self._control.list_inputs()
            except SOAPError, HTTPError:
                # TVs without the optional PAC service answer with an HTTP error
                _LOGGER.debug("Input selection is not supported by the TV")
                self.source_list = []
        if self.source_list:
            self.source = self._control.get_input()

    async def async_select_source(self, source: str) -> None:
        """Select the input of the TV."""
        assert self._control is not None
        await self._handle_errors(self._control.set_input, source)
        self.source = source

    async def async_send_key(self, key: Keys | str) -> None:
        """Send a key to the TV and handle exceptions."""
        try:
            key = getattr(Keys, key.upper())
        except AttributeError, TypeError:
            key = getattr(key, "value", key)

        assert self._control is not None
        await self._handle_errors(self._control.send_key, key)

    async def async_turn_on(self, context: Context | None) -> None:
        """Turn on the TV."""
        if self._on_action is not None:
            await self._on_action.async_run(context=context)
            await self.async_update()
        elif self.state is not MediaPlayerState.ON:
            await self.async_send_key(Keys.POWER)
            await self.async_update()

    async def async_turn_off(self) -> None:
        """Turn off the TV."""
        if self.state is not MediaPlayerState.OFF:
            await self.async_send_key(Keys.POWER)
            self.state = MediaPlayerState.OFF
            await self.async_update()

    async def async_set_mute(self, enable: bool) -> None:
        """Set mute based on 'enable'."""
        assert self._control is not None
        await self._handle_errors(self._control.set_mute, enable)

    async def async_set_volume(self, volume: float) -> None:
        """Set volume level, range 0..1."""
        assert self._control is not None
        volume = int(volume * 100)
        await self._handle_errors(self._control.set_volume, volume)

    async def async_play_media(self, media_type: MediaType, media_id: str) -> None:
        """Play media."""
        assert self._control is not None
        _LOGGER.debug("Play media: %s (%s)", media_id, media_type)
        await self._handle_errors(self._control.open_webpage, media_id)

    async def async_get_device_info(self) -> dict[str, Any] | None:
        """Return device info."""
        if self._control is None:
            return None
        device_info = await self._handle_errors(self._control.get_device_info)
        _LOGGER.debug("Fetched device info: %s", str(device_info))
        return device_info

    async def async_fetch_device_info(self) -> dict[str, Any] | None:
        """Return the description the TV serves now, None when it is unreachable.

        Unlike async_get_device_info, this leaves the state the entities report
        alone, so a failed fetch cannot mark the TV off.
        """
        if self._control is None:
            await self.async_create_remote_control()
            if self._control is None:
                return None
        try:
            device_info = await self._hass.async_add_executor_job(
                self._control.get_device_info
            )
        except OSError as err:
            _LOGGER.error("Could not fetch the device description: %s", err)
            return None
        else:
            return device_info

    async def _handle_errors[_R, *_Ts](
        self, func: Callable[[*_Ts], _R], *args: *_Ts
    ) -> _R | None:
        """Handle errors from func, set available and reconnect if needed."""
        try:
            result = await self._hass.async_add_executor_job(func, *args)
        except EncryptionRequired:
            _LOGGER.error(
                "The connection couldn't be encrypted. Please reconfigure your TV"
            )
            self.available = False
            return None
        except (SOAPError, HTTPError) as err:
            _LOGGER.debug("An error occurred: %s", err)
            self.state = MediaPlayerState.OFF
            self.available = True
            await self.async_create_remote_control()
            return None
        except (URLError, OSError) as err:
            _LOGGER.debug("An error occurred: %s", err)
            self.state = MediaPlayerState.OFF
            self.available = self._on_action is not None
            await self.async_create_remote_control()
            return None
        except Exception:
            _LOGGER.exception("An unknown error occurred")
            self.state = MediaPlayerState.OFF
            self.available = self._on_action is not None
            return None
        self.state = MediaPlayerState.ON
        self.available = True
        return result
