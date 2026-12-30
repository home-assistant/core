"""Module which encapsulates the NVR/camera API and subscription."""

import asyncio
from collections import defaultdict
from collections.abc import Mapping
from datetime import datetime
import logging
from time import time as time_now
from typing import TYPE_CHECKING, Any, Literal

import aiohttp
from aiohttp.web import Request
from reolink_aio.api import ALLOWED_SPECIAL_CHARS, Host
from reolink_aio.baichuan import DEFAULT_BC_PORT
from reolink_aio.const import UNKNOWN
from reolink_aio.enums import ConnectionEnum, SubType
from reolink_aio.exceptions import NotSupportedError, ReolinkError, SubscriptionError

from homeassistant.components import webhook
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_PROTOCOL,
    CONF_USERNAME,
)
from homeassistant.core import CALLBACK_TYPE, HassJob, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.network import NoURLAvailableError
from homeassistant.helpers.storage import Store
from homeassistant.util.ssl import SSLCipherList

from .const import (
    BATTERY_ALL_WAKE_UPDATE_INTERVAL,
    BATTERY_PASSIVE_WAKE_UPDATE_INTERVAL,
    BATTERY_WAKE_UPDATE_INTERVAL,
    CONF_BC_CONNECT,
    CONF_BC_ONLY,
    CONF_BC_PORT,
    CONF_SUPPORTS_PRIVACY_MODE,
    CONF_UID,
    CONF_USE_HTTPS,
    DOMAIN,
)
from .exceptions import (
    PasswordIncompatible,
    ReolinkSetupException,
    ReolinkWebhookException,
    UserNotAdmin,
)
from .hls import ReolinkHlsPlayback
from .util import ReolinkConfigEntry, get_store

DEFAULT_TIMEOUT = 30
FIRST_TCP_PUSH_TIMEOUT = 10
FIRST_ONVIF_TIMEOUT = 10
FIRST_ONVIF_LONG_POLL_TIMEOUT = 90
SUBSCRIPTION_RENEW_THRESHOLD = 300
POLL_INTERVAL_NO_PUSH = 5
LONG_POLL_COOLDOWN = 0.75
LONG_POLL_ERROR_COOLDOWN = 30
ONVIF = "ONVIF"
BC = "BC"

_LOGGER = logging.getLogger(__name__)


class ReolinkHost:
    """The implementation of the Reolink Host class."""

    def __init__(
        self,
        hass: HomeAssistant,
        config: Mapping[str, Any],
        options: Mapping[str, Any],
        config_entry: ReolinkConfigEntry | None = None,
    ) -> None:
        """Initialize Reolink Host. Could be either NVR, or Camera."""
        self._hass: HomeAssistant = hass
        self._config_entry = config_entry
        self._config = config
        self._unique_id: str = ""
        try:
            bc_connection = ConnectionEnum(
                config.get(CONF_BC_CONNECT, ConnectionEnum.unknown.value)
            )
        except ValueError:
            bc_connection = ConnectionEnum.unknown

        def get_aiohttp_session() -> aiohttp.ClientSession:
            """Return the HA aiohttp session."""
            return async_get_clientsession(
                hass,
                verify_ssl=False,
                ssl_cipher=SSLCipherList.INSECURE,
            )

        self._api = Host(
            config[CONF_HOST],
            config[CONF_USERNAME],
            config[CONF_PASSWORD],
            port=config.get(CONF_PORT),
            use_https=config.get(CONF_USE_HTTPS),
            protocol=options[CONF_PROTOCOL],
            timeout=DEFAULT_TIMEOUT,
            aiohttp_get_session_callback=get_aiohttp_session,
            bc_port=config.get(CONF_BC_PORT, DEFAULT_BC_PORT),
            bc_connection=bc_connection,
            bc_only=config.get(CONF_BC_ONLY, False),
            uid=config.get(CONF_UID, UNKNOWN),
        )

        self.last_wake: defaultdict[int, float] = defaultdict(float)
        self.last_all_wake: float = 0
        self.update_cmd: defaultdict[str, defaultdict[int | None, int]] = defaultdict(
            lambda: defaultdict(int)
        )
        self.firmware_ch_list: list[int | None] = []

        self.hls_playback: ReolinkHlsPlayback | None = None
        self._hls_playback_lock = asyncio.Lock()
        self.starting: bool = True
        self.privacy_mode: bool | None = None
        self.credential_errors: int = 0

        self._base_url: str = ""
        self._webhook_ids: dict[str, str] = {}
        self._webhook_url: dict[str, str] = {}
        self._onvif_push_supported: bool = True
        self._onvif_long_poll_supported: bool = True
        self._webhook_reachable: bool = False
        self._long_poll_received: bool = False
        self._long_poll_error: bool = False
        self._cancel_poll: CALLBACK_TYPE | None = None
        self._cancel_tcp_push_check: CALLBACK_TYPE | None = None
        self._cancel_onvif_check: CALLBACK_TYPE | None = None
        self._cancel_long_poll_check: CALLBACK_TYPE | None = None
        self._poll_job = HassJob(self._async_poll_all_motion, cancel_on_shutdown=True)
        self._fast_poll_error: bool = False
        self._long_poll_task: asyncio.Task | None = None
        self._lost_subscription_start: bool = False
        self._lost_subscription: bool = False
        self.cancel_refresh_privacy_mode: CALLBACK_TYPE | None = None
        self.cancel_first_firmware_check: CALLBACK_TYPE | None = None

    @callback
    def async_register_update_cmd(self, cmd: str, channel: int | None = None) -> None:
        """Register the command to update the state."""
        self.update_cmd[cmd][channel] += 1

    @callback
    def async_unregister_update_cmd(self, cmd: str, channel: int | None = None) -> None:
        """Unregister the command to update the state."""
        self.update_cmd[cmd][channel] -= 1
        if not self.update_cmd[cmd][channel]:
            del self.update_cmd[cmd][channel]
        if not self.update_cmd[cmd]:
            del self.update_cmd[cmd]

    @property
    def unique_id(self) -> str:
        """Create the unique ID, base for all entities."""
        return self._unique_id

    @property
    def api(self) -> Host:
        """Return the API object."""
        return self._api

    @callback
    def _async_create_issue(
        self,
        issue_id: str,
        translation_key: str,
        translation_placeholders: dict[str, str],
    ) -> None:
        """Create a repair issue linked to the config entry of this host."""
        if self._config_entry is None:
            # Config flow probe; the issue is raised when the entry is set up
            return
        ir.async_create_issue(
            self._hass,
            DOMAIN,
            f"{issue_id}_{self._config_entry.entry_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=translation_key,
            translation_placeholders=translation_placeholders,
            config_entry_id=self._config_entry.entry_id,
        )

    @callback
    def _async_delete_issue(self, issue_id: str) -> None:
        """Delete a repair issue of this host."""
        if self._config_entry is None:
            return
        ir.async_delete_issue(
            self._hass, DOMAIN, f"{issue_id}_{self._config_entry.entry_id}"
        )

    @callback
    def _async_delete_webhook_issues(self) -> None:
        """Delete the push issues once push events are received."""
        self._async_delete_issue("webhook_url")
        self._async_delete_issue("https_webhook")
        self._async_delete_issue("ssl")

    async def async_init(self) -> None:
        """Connect to Reolink host."""
        if not self._api.valid_password():
            if (
                len(self._config[CONF_PASSWORD]) >= 32
                and self._config_entry is not None
            ):
                ir.async_create_issue(
                    self._hass,
                    DOMAIN,
                    f"password_too_long_{self._config_entry.entry_id}",
                    is_fixable=True,
                    severity=ir.IssueSeverity.ERROR,
                    translation_key="password_too_long",
                    translation_placeholders={"name": self._config_entry.title},
                    config_entry_id=self._config_entry.entry_id,
                )

            raise PasswordIncompatible(
                translation_domain=DOMAIN,
                translation_key="password_incompatible",
                translation_placeholders={"special_chars": ALLOWED_SPECIAL_CHARS},
            )

        store: Store[str] | None = None
        if self._config_entry is not None:
            ir.async_delete_issue(
                self._hass, DOMAIN, f"password_too_long_{self._config_entry.entry_id}"
            )
            store = get_store(self._hass, self._config_entry)
            if self._config.get(CONF_SUPPORTS_PRIVACY_MODE) and (
                data := await store.async_load()
            ):
                self._api.set_raw_host_data(data)

        await self._api.get_host_data()

        if self._api.mac_address is None:
            raise ReolinkSetupException(
                translation_domain=DOMAIN,
                translation_key="no_mac_address",
            )

        if not self._api.is_admin:
            raise UserNotAdmin(
                translation_domain=DOMAIN,
                translation_key="user_not_admin",
                translation_placeholders={
                    "username": self._api.username,
                    "userlevel": self._api.user_level,
                },
            )

        self.privacy_mode = self._api.baichuan.privacy_mode()

        if (
            store
            and self._api.supported(None, "privacy_mode")
            and not self.privacy_mode
        ):
            _LOGGER.debug(
                "Saving raw host data for next reload in case privacy mode is enabled"
            )
            data = self._api.get_raw_host_data()
            await store.async_save(data)

        onvif_supported = self._api.supported(None, "ONVIF")
        self._onvif_push_supported = onvif_supported
        self._onvif_long_poll_supported = onvif_supported

        enable_rtsp = None
        enable_onvif = None
        enable_rtmp = None

        if not self._api.rtsp_enabled and self._api.supported(None, "RTSP"):
            _LOGGER.debug(
                "RTSP is disabled on %s, trying to enable it", self._api.nvr_name
            )
            enable_rtsp = True

        if not self._api.onvif_enabled and onvif_supported:
            _LOGGER.debug(
                "ONVIF is disabled on %s, trying to enable it", self._api.nvr_name
            )
            enable_onvif = True

        if (
            not self._api.rtmp_enabled
            and self._api.protocol == "rtmp"
            and not self._api.baichuan_only
        ):
            _LOGGER.debug(
                "RTMP is disabled on %s, trying to enable it", self._api.nvr_name
            )
            enable_rtmp = True

        if enable_onvif or enable_rtmp or enable_rtsp:
            try:
                await self._api.set_net_port(
                    enable_onvif=enable_onvif,
                    enable_rtmp=enable_rtmp,
                    enable_rtsp=enable_rtsp,
                )
            except ReolinkError:
                ports = ""
                if enable_rtsp:
                    ports += "RTSP "

                if enable_onvif:
                    ports += "ONVIF "

                if enable_rtmp:
                    ports += "RTMP "

                self._async_create_issue(
                    "enable_port",
                    "enable_port",
                    {
                        "name": self._api.nvr_name,
                        "ports": ports,
                        "info_link": "https://support.reolink.com/hc/en-us/articles/900004435763-How-to-Set-up-Reolink-Ports-Settings-via-Reolink-Client-New-Client-",
                    },
                )
        else:
            self._async_delete_issue("enable_port")

        if self._api.supported(None, "UID"):
            self._unique_id = self._api.uid
        else:
            self._unique_id = format_mac(self._api.mac_address)

        try:
            if self._api.supported(None, "bc_webhook"):
                self.register_webhook(BC)
        except ReolinkWebhookException as err:
            _LOGGER.info(
                "Failed to register Baichuan webhook, using internal reolink_aio webhook server: %s",
                err,
            )

        try:
            await self._api.baichuan.subscribe_events(self._webhook_url.get(BC, ""))
        except ReolinkError:
            await self._async_check_tcp_push()
        else:
            self._cancel_tcp_push_check = async_call_later(
                self._hass, FIRST_TCP_PUSH_TIMEOUT, self._async_check_tcp_push
            )

        ch_list: list[int | None] = [None]
        if self._api.is_nvr:
            ch_list.extend(self._api.channels)
        for ch in ch_list:
            if not self._api.supported(ch, "firmware"):
                continue

            key = ch if ch is not None else "host"
            if self._api.camera_sw_version_update_required(ch):
                self._async_create_issue(
                    f"firmware_update_{key}",
                    "firmware_update",
                    {
                        "required_firmware": self._api.camera_sw_version_required(
                            ch
                        ).version_string,
                        "current_firmware": self._api.camera_sw_version(ch),
                        "model": self._api.camera_model(ch),
                        "hw_version": self._api.camera_hardware_version(ch),
                        "name": self._api.camera_name(ch),
                        "download_link": "https://reolink.com/download-center/",
                    },
                )
            else:
                self._async_delete_issue(f"firmware_update_{key}")

    async def _async_check_tcp_push(self, *_: Any) -> None:
        """Check the TCP push subscription."""
        if self._api.baichuan.events_active:
            self._async_delete_webhook_issues()
            self._cancel_tcp_push_check = None
            return

        _LOGGER.debug(
            "Reolink %s, did not receive initial TCP push event after %i seconds",
            self._api.nvr_name,
            FIRST_TCP_PUSH_TIMEOUT,
        )

        if self._onvif_push_supported:
            try:
                await self.subscribe()
            except ReolinkError:
                self._onvif_push_supported = False
                self.unregister_webhook(ONVIF)
                await self._api.unsubscribe()
            else:
                if self._api.supported(None, "initial_ONVIF_state"):
                    _LOGGER.debug(
                        "Waiting for initial ONVIF state on webhook '%s'",
                        self._webhook_url.get(ONVIF, ""),
                    )
                else:
                    _LOGGER.debug(
                        "Camera model %s most likely does not push its initial state"
                        " upon ONVIF subscription, do not check",
                        self._api.model,
                    )
                self._cancel_onvif_check = async_call_later(
                    self._hass, FIRST_ONVIF_TIMEOUT, self._async_check_onvif
                )

        # start long polling if ONVIF push failed immediately
        if (
            self._onvif_long_poll_supported
            and not self._onvif_push_supported
            and not self._api.baichuan.privacy_mode()
        ):
            _LOGGER.debug(
                "Camera model %s does not support ONVIF push,"
                " using ONVIF long polling instead",
                self._api.model,
            )
            try:
                await self._async_start_long_polling(initial=True)
            except NotSupportedError:
                self._onvif_long_poll_supported = False
                await self._api.unsubscribe()
            else:
                self._cancel_long_poll_check = async_call_later(
                    self._hass,
                    FIRST_ONVIF_LONG_POLL_TIMEOUT,
                    self._async_check_onvif_long_poll,
                )

        if not self._onvif_long_poll_supported:
            _LOGGER.debug(
                "Camera model %s does not support ONVIF push and long polling, using fast polling instead",
                self._api.model,
            )
            await self._async_poll_all_motion()

        self._cancel_tcp_push_check = None

    async def _async_check_onvif(self, *_: Any) -> None:
        """Check the ONVIF subscription."""
        if self._webhook_reachable:
            self._async_delete_webhook_issues()
            self._cancel_onvif_check = None
            return
        if self._api.supported(None, "initial_ONVIF_state"):
            _LOGGER.debug(
                "Did not receive initial ONVIF state on webhook '%s' after %i seconds",
                self._webhook_url.get(ONVIF, ""),
                FIRST_ONVIF_TIMEOUT,
            )

        # ONVIF push is not received, start long polling and schedule check
        await self._async_start_long_polling()
        self._cancel_long_poll_check = async_call_later(
            self._hass, FIRST_ONVIF_LONG_POLL_TIMEOUT, self._async_check_onvif_long_poll
        )

        self._cancel_onvif_check = None

    async def _async_check_onvif_long_poll(self, *_: Any) -> None:
        """Check if ONVIF long polling is working."""
        if not self._long_poll_received:
            _LOGGER.debug(
                "Did not receive state through ONVIF long polling after %i seconds",
                FIRST_ONVIF_LONG_POLL_TIMEOUT,
            )
            self._async_create_issue(
                "webhook_url",
                "webhook_url",
                {
                    "name": self._api.nvr_name,
                    "base_url": self._base_url,
                    "network_link": "https://my.home-assistant.io/redirect/network/",
                    "example_ip": "192.168.1.10",
                    "example_url": "http://192.168.1.10:8123",
                },
            )

            if self._base_url.startswith("https"):
                self._async_create_issue(
                    "https_webhook",
                    "https_webhook",
                    {
                        "name": self._api.nvr_name,
                        "base_url": self._base_url,
                        "network_link": "https://my.home-assistant.io/redirect/network/",
                        "example_ip": "192.168.1.10",
                        "example_url": "http://192.168.1.10:8123",
                    },
                )
            else:
                self._async_delete_issue("https_webhook")

            if self._hass.config.api is not None and self._hass.config.api.use_ssl:
                self._async_create_issue(
                    "ssl",
                    "ssl",
                    {
                        "name": self._api.nvr_name,
                        "ssl_link": "https://www.home-assistant.io/integrations/http/#ssl_certificate",
                        "base_url": self._base_url,
                        "network_link": "https://my.home-assistant.io/redirect/network/",
                        "nginx_link": "https://github.com/home-assistant/addons/tree/master/nginx_proxy",
                    },
                )
            else:
                self._async_delete_issue("ssl")
        else:
            self._async_delete_webhook_issues()

        # If no ONVIF push or long polling state is received, start fast polling
        await self._async_poll_all_motion()

        self._cancel_long_poll_check = None

    async def update_states(self) -> None:
        """Call the API of the camera device to update the internal states."""
        wake: dict[int, bool] = {}
        now = time_now()
        for channel in self._api.stream_channels:
            # wake the battery cameras for a complete update
            if not self._api.supported(channel, "battery"):
                wake[channel] = True
            elif (
                (
                    not self._api.sleeping(channel)
                    and now - self.last_wake[channel]
                    > BATTERY_PASSIVE_WAKE_UPDATE_INTERVAL
                )
                or (now - self.last_wake[channel] > BATTERY_WAKE_UPDATE_INTERVAL)
                or (now - self.last_all_wake > BATTERY_ALL_WAKE_UPDATE_INTERVAL)
            ):
                # let a waking update coincide with the camera
                # waking up by itself unless it did not wake
                # for BATTERY_WAKE_UPDATE_INTERVAL
                wake[channel] = True
                self.last_wake[channel] = now
            else:
                wake[channel] = False

            # check privacy mode if enabled
            if self._api.baichuan.privacy_mode(channel) and (
                not self._api.is_battery or wake[channel]
            ):
                await self._api.baichuan.get_privacy_mode(channel)

        if all(wake.values()):
            self.last_all_wake = now

        if self._api.baichuan.privacy_mode():
            return  # API is shutdown, no need to check states

        await self._api.get_states(cmd_list=self.update_cmd, wake=wake)

    async def disconnect(self) -> None:
        """Disconnect from the API, so the connection will be released."""
        try:
            await self._api.baichuan.unsubscribe_events()
        except ReolinkError as err:
            _LOGGER.error(
                "Reolink error while unsubscribing Baichuan from host %s:%s: %s",
                self._api.host,
                self._api.port,
                err,
            )

        try:
            await self._api.unsubscribe()
        except ReolinkError as err:
            _LOGGER.error(
                "Reolink error while unsubscribing from host %s:%s: %s",
                self._api.host,
                self._api.port,
                err,
            )

        try:
            await self._api.logout()
        except ReolinkError as err:
            _LOGGER.error(
                "Reolink error while logging out for host %s:%s: %s",
                self._api.host,
                self._api.port,
                err,
            )

    async def _async_start_long_polling(self, initial: bool = False) -> None:
        """Start ONVIF long polling task."""
        if self._long_poll_task is None:
            try:
                await self._api.subscribe(sub_type=SubType.long_poll)
            except NotSupportedError as err:
                if initial:
                    raise
                # make sure the long_poll_task is always created to try again later
                if not self._lost_subscription_start:
                    self._lost_subscription_start = True
                    _LOGGER.error(
                        "Reolink %s event long polling subscription lost: %s",
                        self._api.nvr_name,
                        err,
                    )
            except ReolinkError as err:
                # make sure the long_poll_task is always created to try again later
                if not self._lost_subscription_start:
                    self._lost_subscription_start = True
                    _LOGGER.error(
                        "Reolink %s event long polling subscription lost: %s",
                        self._api.nvr_name,
                        err,
                    )
            else:
                self._lost_subscription_start = False
            self._long_poll_task = asyncio.create_task(self._async_long_polling())

    async def _async_stop_long_polling(self) -> None:
        """Stop ONVIF long polling task."""
        if self._long_poll_task is not None:
            self._long_poll_task.cancel()
            self._long_poll_task = None

        try:
            await self._api.unsubscribe(sub_type=SubType.long_poll)
        except ReolinkError as err:
            _LOGGER.error(
                "Reolink error while unsubscribing from host %s:%s: %s",
                self._api.host,
                self._api.port,
                err,
            )

    async def stop(self, *_: Any) -> None:
        """Disconnect the API."""
        if self._cancel_poll is not None:
            self._cancel_poll()
            self._cancel_poll = None
        if self._cancel_tcp_push_check is not None:
            self._cancel_tcp_push_check()
            self._cancel_tcp_push_check = None
        if self._cancel_onvif_check is not None:
            self._cancel_onvif_check()
            self._cancel_onvif_check = None
        if self._cancel_long_poll_check is not None:
            self._cancel_long_poll_check()
            self._cancel_long_poll_check = None
        await self._async_stop_long_polling()
        self.unregister_webhook(ONVIF)
        self.unregister_webhook(BC)
        async with self._hls_playback_lock:
            if self.hls_playback is not None:
                await self.hls_playback.async_close()
                self.hls_playback = None
        await self.disconnect()

    async def async_start_hls_playback(
        self, channel: int, stream: str, start: datetime, end: datetime
    ) -> ReolinkHlsPlayback:
        """Start downloading a recording for HLS playback."""
        if TYPE_CHECKING:
            # playback is only started for hosts of a set up config entry
            assert self._config_entry is not None
        # the host allows only one download at a time, stop the previous playback
        # lock: the previous download is stopped before the next one is started
        async with self._hls_playback_lock:
            if self.hls_playback is not None:
                await self.hls_playback.async_close()
                self.hls_playback = None
            playback = ReolinkHlsPlayback(
                self._hass, self._config_entry, self.api, channel, stream, start, end
            )
            self.hls_playback = playback
            await playback.async_start()
            return playback

    async def subscribe(self) -> None:
        """Subscribe to motion events and register the webhook as a callback."""
        if self._webhook_ids.get(ONVIF) is None:
            self.register_webhook(ONVIF)

        if self._api.subscribed(SubType.push):
            _LOGGER.debug(
                "Host %s: is already subscribed to webhook %s",
                self._api.host,
                self._webhook_url[ONVIF],
            )
            return

        try:
            await self._api.subscribe(self._webhook_url[ONVIF])
        except NotSupportedError as err:
            self._onvif_push_supported = False
            _LOGGER.debug(err)
            return

        _LOGGER.debug(
            "Host %s: subscribed successfully to webhook %s",
            self._api.host,
            self._webhook_url[ONVIF],
        )

    async def renew(self) -> None:
        """Renew the subscription of motion events (lease time is 15 minutes)."""
        await self._api.baichuan.check_subscribe_events()

        if self._api.baichuan.events_active and self._api.subscribed(SubType.push):
            # TCP push active, unsubscribe from ONVIF push because not needed
            self.unregister_webhook(ONVIF)
            await self._api.unsubscribe()

        if self._api.baichuan.privacy_mode():
            return  # API is shutdown, no need to subscribe

        try:
            if (
                self._onvif_push_supported
                and not self._api.baichuan.events_active
                and self._cancel_tcp_push_check is None
            ):
                await self._renew(SubType.push)

            if self._onvif_long_poll_supported and self._long_poll_task is not None:
                if not self._api.subscribed(SubType.long_poll):
                    _LOGGER.debug("restarting long polling task")
                    # To prevent 5 minute request timeout
                    await self._async_stop_long_polling()
                    await self._async_start_long_polling()
                else:
                    await self._renew(SubType.long_poll)
        except SubscriptionError as err:
            if not self._lost_subscription:
                self._lost_subscription = True
                _LOGGER.error(
                    "Reolink %s event subscription lost: %s",
                    self._api.nvr_name,
                    err,
                )
        else:
            self._lost_subscription = False

    async def _renew(self, sub_type: Literal[SubType.push, SubType.long_poll]) -> None:
        """Execute the renew of the subscription."""
        if not self._api.subscribed(sub_type):
            _LOGGER.debug(
                "Host %s: requested to renew a non-existing Reolink %s subscription, "
                "trying to subscribe from scratch",
                self._api.host,
                sub_type,
            )
            if sub_type == SubType.push:
                await self.subscribe()
                return

        timer = self._api.renewtimer(sub_type)
        _LOGGER.debug(
            "Host %s:%s should renew %s subscription in: %i seconds",
            self._api.host,
            self._api.port,
            sub_type,
            timer,
        )
        if timer > SUBSCRIPTION_RENEW_THRESHOLD:
            return

        if timer > 0:
            try:
                await self._api.renew(sub_type)
            except SubscriptionError as err:
                _LOGGER.debug(
                    "Host %s: error renewing Reolink %s subscription, "
                    "trying to subscribe again: %s",
                    self._api.host,
                    sub_type,
                    err,
                )
            else:
                _LOGGER.debug(
                    "Host %s successfully renewed Reolink %s subscription",
                    self._api.host,
                    sub_type,
                )
                return

        await self._api.subscribe(self._webhook_url[ONVIF], sub_type)

        _LOGGER.debug(
            "Host %s: Reolink %s re-subscription successful after it was expired",
            self._api.host,
            sub_type,
        )

    def register_webhook(self, id: str) -> None:
        """Register the webhook for motion events."""
        event_id = f"{id}_{webhook.async_generate_id()}"
        self._webhook_ids[id] = event_id

        webhook.async_register(
            self._hass, DOMAIN, event_id, event_id, self.handle_webhook
        )

        try:
            self._webhook_url[id] = webhook.async_generate_url(
                self._hass, event_id, prefer_external=False, allow_ip=True
            )
        except NoURLAvailableError as err:
            self.unregister_webhook(id)
            raise ReolinkWebhookException(
                translation_domain=DOMAIN,
                translation_key="webhook_no_url",
                translation_placeholders={"event_id": event_id},
            ) from err

        self._base_url = self._webhook_url[id].split("/api/", 1)[0]
        _LOGGER.debug("Registered webhook: %s", event_id)

    def unregister_webhook(self, id: str) -> None:
        """Unregister the webhook for motion events."""
        webhook_id = self._webhook_ids.pop(id, None)
        self._webhook_url.pop(id, None)
        if webhook_id is None:
            return
        _LOGGER.debug("Unregistering webhook %s", webhook_id)
        webhook.async_unregister(self._hass, webhook_id)

    async def _async_long_polling(self, *_: Any) -> None:
        """Use ONVIF long polling to immediately receive events."""
        # This task will be cancelled once _async_stop_long_polling is called
        while True:
            if self._api.baichuan.events_active or self._webhook_reachable:
                # TCP push or ONVIF push working, stop long polling
                self._long_poll_task = None
                await self._async_stop_long_polling()
                return

            try:
                channels = await self._api.pull_point_request()
            except ReolinkError as ex:
                if not self._long_poll_error and self._api.subscribed(
                    SubType.long_poll
                ):
                    _LOGGER.error("Error while requesting ONVIF pull point: %s", ex)
                    await self._api.unsubscribe(sub_type=SubType.long_poll)
                self._long_poll_error = True
                await asyncio.sleep(LONG_POLL_ERROR_COOLDOWN)
                continue
            except Exception:
                _LOGGER.exception(
                    "Unexpected exception while requesting ONVIF pull point"
                )
                await self._api.unsubscribe(sub_type=SubType.long_poll)
                raise

            self._long_poll_error = False

            if not self._long_poll_received:
                self._long_poll_received = True
                self._async_delete_webhook_issues()

            self._signal_write_ha_state(channels)

            # Cooldown to prevent CPU over usage on camera freezes
            await asyncio.sleep(LONG_POLL_COOLDOWN)

    async def _async_poll_all_motion(self, *_: Any) -> None:
        """Poll motion and AI states until the first ONVIF push is received."""
        if (
            self._api.baichuan.events_active
            or self._webhook_reachable
            or self._long_poll_received
        ):
            # TCP push, ONVIF push or long polling is working, stop fast polling
            self._cancel_poll = None
            return

        try:
            if self._api.session_active and not self._api.baichuan.privacy_mode():
                await self._api.get_motion_state_all_ch()
        except ReolinkError as err:
            if not self._fast_poll_error:
                _LOGGER.error(
                    "Reolink error while polling motion state for host %s:%s: %s",
                    self._api.host,
                    self._api.port,
                    err,
                )
            self._fast_poll_error = True
        else:
            if self._api.session_active and not self._api.baichuan.privacy_mode():
                self._fast_poll_error = False
        finally:
            # schedule next poll
            if not self._hass.is_stopping:
                self._cancel_poll = async_call_later(
                    self._hass, POLL_INTERVAL_NO_PUSH, self._poll_job
                )

        self._signal_write_ha_state()

    async def handle_webhook(
        self, hass: HomeAssistant, webhook_id: str, request: Request
    ) -> None:
        """Read the incoming webhook from Reolink and schedule processing."""
        _LOGGER.debug("Webhook '%s' called", webhook_id)
        data: bytes | None = None
        try:
            data = await request.read()
            if not data:
                _LOGGER.debug(
                    "Webhook '%s' triggered with unknown payload: %s", webhook_id, data
                )
        except ConnectionResetError:
            _LOGGER.debug(
                "Webhook '%s' called, but lost connection before reading message "
                "(ConnectionResetError), issuing poll",
                webhook_id,
            )
            return
        except aiohttp.ClientResponseError:
            _LOGGER.debug(
                "Webhook '%s' called, but could not read the message, issuing poll",
                webhook_id,
            )
            return
        except asyncio.CancelledError:
            _LOGGER.debug(
                "Webhook '%s' called, but lost connection before reading message "
                "(CancelledError), issuing poll",
                webhook_id,
            )
            raise
        finally:
            # We want handle_webhook to return as soon as possible
            # so we process the data in the background,
            # this also shields from cancellation
            hass.async_create_background_task(
                self._process_webhook_data(webhook_id, data),
                "Process Reolink webhook",
            )

    async def _process_webhook_data(self, webhook_id: str, data: bytes | None) -> None:
        """Process the data from the Reolink webhooks."""
        # This task is executed in the background so we need to catch exceptions
        # and log them
        try:
            if not data:
                if not await self._api.get_motion_state_all_ch():
                    _LOGGER.error(
                        "Could not poll motion state after losing"
                        " connection during receiving webhook event"
                    )
                    return
                self._signal_write_ha_state()
                return

            if webhook_id.startswith(ONVIF):
                await self._process_ONVIF_webhook_data(data)
                return

            self._api.baichuan.webhook_push_callback(data)
        except Exception:
            _LOGGER.exception(
                "Error processing webhook event for Reolink %s", self._api.nvr_name
            )

    async def _process_ONVIF_webhook_data(self, data: bytes) -> None:
        """Process the data from the Reolink ONVIF webhook."""
        if not self._webhook_reachable:
            self._webhook_reachable = True
            self._async_delete_webhook_issues()

        message = data.decode("utf-8")
        channels = await self._api.ONVIF_event_callback(message)

        self._signal_write_ha_state(channels)

    def _signal_write_ha_state(self, channels: list[int] | None = None) -> None:
        """Update the binary sensors with async_write_ha_state."""
        if channels is None:
            async_dispatcher_send(self._hass, f"{self.unique_id}_all", {})
            return

        for channel in channels:
            async_dispatcher_send(self._hass, f"{self.unique_id}_{channel}", {})

    @property
    def event_connection(self) -> str:
        """Type of connection to receive events."""
        if self._api.baichuan.events_active:
            if self._api.baichuan.webhook_subscribed:
                return "Webhook push"
            return "TCP push"
        if self._webhook_reachable:
            return "ONVIF push"
        if self._long_poll_received:
            return "ONVIF long polling"
        return "Fast polling"
