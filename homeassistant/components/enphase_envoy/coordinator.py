"""The enphase_envoy component."""

from asyncio import Semaphore
import contextlib
from copy import deepcopy
import datetime as dt
from datetime import timedelta
import logging
import math
from typing import Any, override

from aiohttp import ClientSession
from pyenphase import Envoy, EnvoyClientClosedError, EnvoyError, EnvoyTokenAuth
from pyenphase.models.home import EnvoyInterfaceInformation

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_NAME, CONF_PASSWORD, CONF_TOKEN, CONF_USERNAME
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    ACB_SLEEP_SOC_BANDS,
    CONF_MANUAL_TOKEN,
    DEFAULT_ACB_SLEEP_SOC_BAND,
    DOMAIN,
    INVALID_AUTH_ERRORS,
    OPERATIONAL_RETRY_TIMEOUT,
    SETUP_RETRY_TIMEOUT,
)

SCAN_INTERVAL = timedelta(seconds=60)

TOKEN_REFRESH_CHECK_INTERVAL = timedelta(days=1)
STALE_TOKEN_THRESHOLD = 30  # days
TOKEN_REPAIR_ID = "enphase_envoy_token_expiry"
FIRMWARE_REFRESH_INTERVAL = timedelta(hours=4)
MAC_VERIFICATION_DELAY = timedelta(seconds=34)
_LOGGER = logging.getLogger(__name__)


type EnphaseConfigEntry = ConfigEntry[EnphaseUpdateCoordinator]


class EnphaseUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """DataUpdateCoordinator to gather data from any envoy."""

    envoy_serial_number: str
    envoy_firmware: str
    config_entry: EnphaseConfigEntry
    interface: EnvoyInterfaceInformation | None
    token_lifetime: int  # days of token life left

    def __init__(
        self,
        hass: HomeAssistant,
        envoy: Envoy,
        entry: EnphaseConfigEntry,
        session: ClientSession,
    ) -> None:
        """Initialize DataUpdateCoordinator for the envoy."""
        self.envoy = envoy
        entry_data = entry.data
        self.username = entry_data.get(CONF_USERNAME)
        self.password = entry_data.get(CONF_PASSWORD)
        self.manual_token = entry_data.get(CONF_MANUAL_TOKEN, False)
        self._setup_complete = False
        self._background_started = False
        self._operational_timeout = False
        self.envoy_firmware = ""
        self.interface = None
        self._cancel_token_refresh: CALLBACK_TYPE | None = None
        self._cancel_firmware_refresh: CALLBACK_TYPE | None = None
        self._cancel_mac_verification: CALLBACK_TYPE | None = None
        self.token_lifetime = 0
        self._acb_sleep_soc_band: str | None = None
        self._client_session: ClientSession = session
        # Serialize the generator schedule refresh/merge/write operation across every platform with a shared lock.
        # PARALLEL_UPDATES = 1 creates a separate semaphore per entity platform, so concurrent number, select and
        # time writes can both refresh the same document and the later full-document POST can undo the earlier change.
        self.generator_schedule_semaphore = Semaphore(1)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=entry_data[CONF_NAME],
            update_interval=SCAN_INTERVAL,
            always_update=False,
        )

    def _track_token_lifetime(self) -> bool:
        """Update tokenlifetime and return if still fresh."""
        assert isinstance(self.envoy.auth, EnvoyTokenAuth)
        self.token_lifetime = max(
            0,
            math.ceil(
                (self.envoy.auth.expire_timestamp - dt_util.utcnow().timestamp())
                / 86400
            ),
        )
        return self.token_lifetime > STALE_TOKEN_THRESHOLD

    @property
    def acb_sleep_soc_band(self) -> str:
        """Return the selected ACB sleep SOC band (e.g. ``95-100``).

        This is the SOC band that the sleep buttons apply. It is kept as
        in-memory state, since persisting it in the config entry options would
        trigger a reload on every change. When not set by the user it defaults
        to the first battery reporting a valid band (batteries are not
        guaranteed to agree), else a default.
        """
        if self._acb_sleep_soc_band is not None:
            return self._acb_sleep_soc_band
        if (data := self.envoy.data) and data.acb_inventory:
            for acb in data.acb_inventory.values():
                if acb.sleep_min_soc is not None and acb.sleep_max_soc is not None:
                    band = f"{acb.sleep_min_soc}-{acb.sleep_max_soc}"
                    if band in ACB_SLEEP_SOC_BANDS:
                        return band
        return DEFAULT_ACB_SLEEP_SOC_BAND

    @acb_sleep_soc_band.setter
    def acb_sleep_soc_band(self, value: str) -> None:
        """Store the selected ACB sleep SOC band."""
        self._acb_sleep_soc_band = value

    def acb_sleep_soc(self) -> tuple[int, int]:
        """Return the selected ACB sleep SOC band as (min, max) integers."""
        low, high = self.acb_sleep_soc_band.split("-")
        return int(low), int(high)

    @callback
    def _async_refresh_token_if_needed(self, now: dt.datetime) -> None:
        """Proactively refresh token if its stale in case cloud services goes down."""
        assert isinstance(self.envoy.auth, EnvoyTokenAuth)
        fresh = self._track_token_lifetime()
        name = self.name
        _LOGGER.debug(
            "%s: %s days remaining on token, fresh=%s, manual token mode=%s",
            name,
            self.token_lifetime,
            fresh,
            self.manual_token,
        )
        if not self.manual_token:
            # The entry may have used manual token entry before
            self._async_delete_token_repair_issue()
            if not fresh:
                self.config_entry.async_create_background_task(
                    self.hass,
                    self._async_try_refresh_token(),
                    f"{self.name} token refresh",
                )
            return
        if not fresh:
            # User configured manual token entry, warn for upcoming expiry by issuing a repair
            _LOGGER.debug(
                "Create repair issue for %s token expiry in %s days",
                self.name,
                self.token_lifetime,
            )
            # Force issue rering each day until resolved by user
            self._async_delete_token_repair_issue()
            ir.async_create_issue(
                self.hass,
                domain=DOMAIN,
                issue_id=f"{TOKEN_REPAIR_ID}_{self.config_entry.entry_id}",
                is_fixable=False,
                is_persistent=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key="token_expiry",
                translation_placeholders={
                    "token_lifetime": str(self.token_lifetime),
                    "name": self.name,
                },
                learn_more_url="https://www.home-assistant.io/integrations/enphase_envoy",
                config_entry_id=self.config_entry.entry_id,
            )
            return
        # remove any repair that warned user to refresh manual token
        self._async_delete_token_repair_issue()

    @callback
    def _async_delete_token_repair_issue(self) -> None:
        """Delete the token expiry repair issue."""
        ir.async_delete_issue(
            self.hass, DOMAIN, f"{TOKEN_REPAIR_ID}_{self.config_entry.entry_id}"
        )
        # Issues were previously keyed by the envoy serial number
        ir.async_delete_issue(
            self.hass, DOMAIN, f"{TOKEN_REPAIR_ID}_{self.envoy_serial_number}"
        )

    async def _async_try_refresh_token(self) -> None:
        """Try to refresh token."""
        assert isinstance(self.envoy.auth, EnvoyTokenAuth)
        _LOGGER.debug("%s: Trying to refresh token", self.name)
        try:
            await self.envoy.auth.refresh()
        except EnvoyError as err:
            # If we can't refresh the token, we try again later
            # If the token actually ends up expiring, we'll
            # re-authenticate with username/password and get a new token
            # or log an error if that fails
            _LOGGER.debug("%s: Error refreshing token: %s", self.name, err)
            return
        self._async_update_saved_token()

    @callback
    def _async_refresh_firmware(self, now: dt.datetime) -> None:
        """Proactively check for firmware changes in Envoy."""
        self.config_entry.async_create_background_task(
            self.hass,
            self._async_try_refresh_firmware(),
            f"{self.name} firmware refresh",
        )

    async def _async_try_refresh_firmware(self) -> None:
        """Check firmware in Envoy and reload config entry if changed."""
        # envoy.setup just reads firmware, serial and partnumber from /info
        try:
            await self.envoy.setup()
        except EnvoyError as err:
            # just try again next time
            _LOGGER.debug("%s: Error reading firmware: %s", self.name, err)
            return
        except EnvoyClientClosedError:
            _LOGGER.debug("%s: Client is closed when reading firmware", self.name)
            return
        except RuntimeError as err:
            # We may get session is closed if we still run at unload
            if (
                self._client_session.closed
                and self.config_entry.state is not ConfigEntryState.LOADED
            ):
                _LOGGER.debug(
                    "%s: Client is closed when reading firmware: %s", self.name, err
                )
                return
            raise
        if (current_firmware := self.envoy_firmware) and current_firmware != (
            new_firmware := self.envoy.firmware
        ):
            self.envoy_firmware = new_firmware
            _LOGGER.warning(
                "Envoy firmware changed from: %s to: %s, reloading config entry %s",
                current_firmware,
                new_firmware,
                self.name,
            )
            # reload the integration to get all established again
            self.hass.async_create_task(
                self.hass.config_entries.async_reload(self.config_entry.entry_id)
            )

    def _schedule_mac_verification(
        self, delay: timedelta = MAC_VERIFICATION_DELAY
    ) -> None:
        """Schedule one time job to verify envoy mac address."""
        self.async_cancel_mac_verification()
        self._cancel_mac_verification = async_call_later(
            self.hass,
            delay,
            self._async_verify_mac,
        )

    @callback
    def _async_verify_mac(self, now: dt.datetime) -> None:
        """Verify Envoy active interface mac address in background."""
        self.config_entry.async_create_background_task(
            self.hass,
            self._async_fetch_and_compare_mac(),
            f"{self.name} verify envoy mac address",
        )

    async def _async_fetch_and_compare_mac(self) -> None:
        """Get Envoy interface information and update mac in device connections."""
        try:
            interface: (
                EnvoyInterfaceInformation | None
            ) = await self.envoy.interface_settings()
        except EnvoyClientClosedError:
            _LOGGER.debug(
                "%s: Client is closed when reading interface information", self.name
            )
            return
        except RuntimeError as err:
            # We may get session is closed if we still run at unload
            if (
                self._client_session.closed
                and self.config_entry.state is not ConfigEntryState.LOADED
            ):
                _LOGGER.debug(
                    "%s: Client is closed when reading interface information: %s",
                    self.name,
                    err,
                )
                return
            raise
        if interface is None:
            _LOGGER.debug("%s: interface information returned None", self.name)
            return
        # remember interface information so diagnostics can include in report
        self.interface = interface

        # Add to or update device registry connections as needed
        device_registry = dr.async_get(self.hass)
        envoy_device = device_registry.async_get_device_by_identifier(
            (DOMAIN, self.envoy_serial_number), self.config_entry.entry_id
        )
        if envoy_device is None:
            _LOGGER.error(
                "No envoy device found in device registry: %s %s",
                DOMAIN,
                self.envoy_serial_number,
            )
            return

        connection = (dr.CONNECTION_NETWORK_MAC, interface.mac)
        if connection in envoy_device.connections:
            _LOGGER.debug(
                "connection verified as existing: %s in %s", connection, self.name
            )
            return

        device_registry.async_get_or_create(
            config_entry_id=self.config_entry.entry_id,
            identifiers={
                (
                    DOMAIN,
                    self.envoy_serial_number,
                )
            },
            connections={connection},
        )
        _LOGGER.debug("added connection: %s to %s", connection, self.name)

    @callback
    def _async_start_background_task_timers(self) -> None:
        """Setup firmware check, mac verification and token refresh background task timers."""
        self.async_cancel_firmware_refresh()
        self._cancel_firmware_refresh = async_track_time_interval(
            self.hass,
            self._async_refresh_firmware,
            FIRMWARE_REFRESH_INTERVAL,
            cancel_on_shutdown=True,
        )
        self._schedule_mac_verification()
        self.async_cancel_token_refresh()
        if not isinstance(self.envoy.auth, EnvoyTokenAuth):
            return
        self._cancel_token_refresh = async_track_time_interval(
            self.hass,
            self._async_refresh_token_if_needed,
            TOKEN_REFRESH_CHECK_INTERVAL,
            cancel_on_shutdown=True,
        )
        self._background_started = True

    async def _async_setup_and_authenticate(self) -> None:
        """Set up and authenticate with the envoy."""
        envoy = self.envoy
        await envoy.setup()
        assert envoy.serial_number is not None
        self.envoy_serial_number = envoy.serial_number
        _LOGGER.debug("Envoy setup complete for serial: %s", self.envoy_serial_number)
        if token := self.config_entry.data.get(CONF_TOKEN):
            with contextlib.suppress(*INVALID_AUTH_ERRORS):
                # Always set the username and password
                # so we can refresh the token if needed
                await envoy.authenticate(
                    username=self.username, password=self.password, token=token
                )
                _LOGGER.debug("Authorized, validating token lifetime")
                # The token is valid, but we still want
                # to refresh it if it's stale right away
                self._async_refresh_token_if_needed(dt_util.utcnow())
                return
            # token likely expired or firmware changed
            # so we fall through to authenticate with
            # username/password
            _LOGGER.debug("setup and auth got INVALID_AUTH_ERRORS")
        _LOGGER.debug("Authenticate with username/password only")
        await self.envoy.authenticate(username=self.username, password=self.password)
        # Password auth succeeded, so we can update the token
        # if we are using EnvoyTokenAuth
        self._async_update_saved_token()

    def _async_update_saved_token(self) -> None:
        """Update saved token in config entry."""
        envoy = self.envoy
        if not isinstance(envoy.auth, EnvoyTokenAuth):
            return
        # update token in config entry so we can
        # startup without hitting the Cloud API
        # as long as the token is valid
        _LOGGER.debug("%s: Updating token in config entry from auth", self.name)
        self._track_token_lifetime()
        self.hass.config_entries.async_update_entry(
            self.config_entry,
            data={
                **self.config_entry.data,
                CONF_TOKEN: envoy.auth.token,
            },
        )

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch all device and sensor data from api."""
        envoy = self.envoy
        for tries in range(2):
            try:
                if not self._setup_complete:
                    _LOGGER.debug(
                        "update on try %s, setup completed: %s, config state: %s",
                        tries,
                        self._setup_complete,
                        self.config_entry.state,
                    )
                    self.envoy.set_retry_policy(max_delay=SETUP_RETRY_TIMEOUT)
                    self._operational_timeout = False
                    await self._async_setup_and_authenticate()
                    self._setup_complete = True
                envoy_data = await envoy.update()
                if not self._operational_timeout:
                    self.envoy.set_retry_policy(max_delay=OPERATIONAL_RETRY_TIMEOUT)
                    self._operational_timeout = True
            except INVALID_AUTH_ERRORS as err:
                _LOGGER.debug(
                    "update on try %s, INVALID_AUTH_ERRORS %s, config state: %s",
                    tries,
                    err,
                    self.config_entry.state,
                )
                if self._setup_complete and tries == 0:
                    # token likely expired or firmware changed, try to re-authenticate
                    _LOGGER.debug(
                        "update on try %s, setup was complete, retry, config state: %s",
                        tries,
                        self.config_entry.state,
                    )
                    self._setup_complete = False
                    continue
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN,
                    translation_key="authentication_error",
                    translation_placeholders={
                        "host": envoy.host,
                        "args": err.args[0],
                    },
                ) from err
            except EnvoyError as err:
                _LOGGER.debug(
                    "update on try %s, EnvoyError %s, config state: %s",
                    tries,
                    err,
                    self.config_entry.state,
                )
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="envoy_error",
                    translation_placeholders={
                        "host": envoy.host,
                        "args": err.args[0],
                    },
                ) from err

            # if we have a firmware version from previous setup, compare to current one
            # when envoy gets new firmware there will be an authentication failure
            # which results in getting fw version again, if so reload the integration.
            if (current_firmware := self.envoy_firmware) and current_firmware != (
                new_firmware := envoy.firmware
            ):
                _LOGGER.warning(
                    "Envoy firmware changed from: %s to: %s,"
                    " reloading enphase envoy integration",
                    current_firmware,
                    new_firmware,
                )
                # reload the integration to get all established again
                self.hass.async_create_task(
                    self.hass.config_entries.async_reload(self.config_entry.entry_id)
                )
            # remember firmware version for next time
            self.envoy_firmware = envoy.firmware
            _LOGGER.debug("Envoy data: %s", envoy_data)
            # use changes in raw data to signal data is updated
            # break link between previous raw data and library raw data to prevent
            # library action functions modifying raw data and changes not being recognized
            return deepcopy(envoy_data.raw)

        raise RuntimeError("Unreachable code in _async_update_data")  # pragma: no cover

    @callback
    def async_cancel_token_refresh(self) -> None:
        """Cancel token refresh timer."""
        if self._cancel_token_refresh:
            self._cancel_token_refresh()
            self._cancel_token_refresh = None

    @callback
    def async_cancel_firmware_refresh(self) -> None:
        """Cancel firmware refresh timer."""
        if self._cancel_firmware_refresh:
            self._cancel_firmware_refresh()
            self._cancel_firmware_refresh = None

    @callback
    def async_cancel_mac_verification(self) -> None:
        """Cancel mac verification delayed starter."""
        if self._cancel_mac_verification:
            self._cancel_mac_verification()
            self._cancel_mac_verification = None

    @callback
    def state_changes(self) -> None:
        """Process config entry state changes."""
        _LOGGER.debug("State changed for %s: %s", self.name, self.config_entry.state)
        if self.config_entry.state is ConfigEntryState.LOADED:
            _LOGGER.debug("Config entry loaded, starting background task timers")
            self._async_start_background_task_timers()
