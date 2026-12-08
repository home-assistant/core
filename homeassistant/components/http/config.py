"""User-managed HTTP configuration store."""

import asyncio
from datetime import datetime, timedelta
from enum import StrEnum
from ipaddress import ip_network
import logging
import os
from typing import Any, Final, TypedDict, cast, override

import probatio

from homeassistant.const import SERVER_PORT
from homeassistant.core import CALLBACK_TYPE, HassJob, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.ssl import SSLProfile

from .const import (
    CONF_BASE_URL,
    CONF_CORS_ORIGINS,
    CONF_IP_BAN_ENABLED,
    CONF_LOGIN_ATTEMPTS_THRESHOLD,
    CONF_SERVER_HOST,
    CONF_SERVER_PORT,
    CONF_SSL_CERTIFICATE,
    CONF_SSL_KEY,
    CONF_SSL_PEER_CERTIFICATE,
    CONF_SSL_PEER_CERTIFICATE_REMOTE,
    CONF_SSL_PROFILE,
    CONF_TRUSTED_PROXIES,
    CONF_USE_X_FORWARDED_FOR,
    CONF_USE_X_FRAME_OPTIONS,
    DEFAULT_CORS,
    DEFAULT_SSL_PROFILE,
    DOMAIN,
    ENV_SETUP_PORT,
    ENV_SUPERVISOR,
    NO_LOGIN_ATTEMPT_THRESHOLD,
    SUPERVISOR_DEFAULT_PORT,
    UNVERSIONED_SSL_PROFILES,
)

_LOGGER = logging.getLogger(__name__)


def default_server_port() -> int:
    """Return the default HTTP server port.

    Under Supervisor the default is port 80, since Supervisor fronts Core on
    the standard HTTP port; otherwise the default is ``SERVER_PORT``. The
    default can be overridden via the ``SETUP_PORT`` environment variable; an
    invalid value is ignored in favor of the default.
    """
    default = SUPERVISOR_DEFAULT_PORT if ENV_SUPERVISOR in os.environ else SERVER_PORT
    if (env_value := os.environ.get(ENV_SETUP_PORT)) is None:
        return default
    try:
        return probatio.Port()(env_value)
    except probatio.Invalid:
        _LOGGER.warning(
            "Invalid port %r in %s environment variable; falling back to %s",
            env_value,
            ENV_SETUP_PORT,
            default,
        )
        return default


STORAGE_KEY: Final = DOMAIN
STORAGE_VERSION: Final = 3
STORAGE_MINOR_VERSION: Final = 2

KEY_STABLE: Final = "stable"
KEY_PENDING: Final = "pending"
KEY_YAML_MIGRATION_DONE: Final = "yaml_migration_done"

AUTO_REVERT_DELAY: Final = timedelta(minutes=5)

# Created-at timestamp is a machine-readable ISO 8601 string
HTTP_CONFIG_CREATED_AT: Final = "created_at"
# Machine-readable error code; the free-text exception message (if any) is
# stored separately under HTTP_CONFIG_ERROR_MESSAGE.
HTTP_CONFIG_ERROR: Final = "error"
HTTP_CONFIG_ERROR_MESSAGE: Final = "error_message"

ERROR_APPLY_FAILED: Final = "apply_failed"
ERROR_NOT_PROMOTED: Final = "not_promoted"

DATA_STORE: HassKey[HTTPConfigStore] = HassKey(STORAGE_KEY)


class ConfData(TypedDict, total=False):
    """Typed dict for the validated HTTP config (matches ``HTTP_STORAGE_SCHEMA``)."""

    server_host: list[str]
    server_port: int
    ssl_certificate: str
    ssl_peer_certificate: str
    ssl_peer_certificate_remote: bool
    ssl_key: str
    cors_allowed_origins: list[str]
    use_x_forwarded_for: bool
    trusted_proxies: list[str]
    login_attempts_threshold: int
    ip_ban_enabled: bool
    ssl_profile: SSLProfile
    use_x_frame_options: bool
    created_at: str
    error: str | None
    error_message: str | None


class ActiveConfigType(StrEnum):
    """The config slot the running HTTP server was started with."""

    STABLE = "stable"
    PENDING = "pending"
    DEFAULT = "default"
    DEFAULT_LEGACY_PORT = "default_legacy_port"


class _HTTPStoreData(TypedDict):
    """Data structure for HTTP config storage."""

    stable: ConfData
    pending: ConfData | None
    yaml_migration_done: bool


def _ip_network_str(value: Any) -> str:
    """Validate the value is a valid IP network and return its string form."""
    return str(ip_network(value))


HTTP_STORAGE_SCHEMA: Final = probatio.Schema(
    {
        # YAML used to allow base_url (deprecated); strip it on the way in so
        # the stored config never contains it.
        probatio.Remove(CONF_BASE_URL): object,
        probatio.Optional(CONF_SERVER_HOST): probatio.All(
            probatio.EnsureList(), probatio.NonEmpty(), [cv.string]
        ),
        probatio.Optional(
            CONF_SERVER_PORT, default=default_server_port
        ): probatio.Port(),
        probatio.Optional(CONF_SSL_CERTIFICATE): cv.isfile,
        probatio.Optional(CONF_SSL_PEER_CERTIFICATE): cv.isfile,
        probatio.Optional(CONF_SSL_PEER_CERTIFICATE_REMOTE, default=False): cv.boolean,
        probatio.Optional(CONF_SSL_KEY): cv.isfile,
        probatio.Optional(CONF_CORS_ORIGINS, default=DEFAULT_CORS): probatio.All(
            probatio.EnsureList(), [cv.string]
        ),
        probatio.Optional(CONF_USE_X_FORWARDED_FOR): cv.boolean,
        probatio.Optional(CONF_TRUSTED_PROXIES): probatio.All(
            probatio.EnsureList(), [_ip_network_str]
        ),
        probatio.Optional(
            CONF_LOGIN_ATTEMPTS_THRESHOLD, default=NO_LOGIN_ATTEMPT_THRESHOLD
        ): probatio.Any(cv.positive_int, NO_LOGIN_ATTEMPT_THRESHOLD),
        probatio.Optional(CONF_IP_BAN_ENABLED, default=True): cv.boolean,
        probatio.Optional(
            CONF_SSL_PROFILE, default=DEFAULT_SSL_PROFILE
        ): probatio.Coerce(SSLProfile),
        probatio.Optional(CONF_USE_X_FRAME_OPTIONS, default=True): cv.boolean,
    }
)
_DEFAULT_CONFIG: Final[ConfData] = ConfData(
    **HTTP_STORAGE_SCHEMA({}),
    created_at=dt_util.utcnow().isoformat(),
    error=None,
    error_message=None,
)

_META_KEYS: Final = (
    HTTP_CONFIG_CREATED_AT,
    HTTP_CONFIG_ERROR,
    HTTP_CONFIG_ERROR_MESSAGE,
)


def _migrate_ssl_profile(config: dict[str, Any]) -> None:
    """Replace an unversioned SSL profile name with a versioned profile in place.

    The unversioned names (YAML and storage before version 3) stood for the v4
    profiles. A config with a certificate keeps that profile so the upgrade
    changes nothing for connecting clients; without a certificate the profile
    is not in use, so the config moves to the default profile right away.
    """
    name: str | None = config.get(CONF_SSL_PROFILE)
    if name is None or (profile := UNVERSIONED_SSL_PROFILES.get(name)) is None:
        return
    if CONF_SSL_CERTIFICATE not in config:
        profile = DEFAULT_SSL_PROFILE
    config[CONF_SSL_PROFILE] = profile


def _strip_meta(config: ConfData) -> ConfData:
    """Return the config without its created_at/error metadata."""
    return cast(
        ConfData,
        {k: v for k, v in config.items() if k not in _META_KEYS},
    )


# Last-resort fallback on the previous default port, tried when the default
# config cannot be bound. Identical to _DEFAULT_CONFIG apart from the port, and
# only distinct from it when the default port differs from SERVER_PORT - i.e.
# under Supervisor (default 80) or when SETUP_PORT overrides the default.
_DEFAULT_CONFIG_LEGACY_PORT: Final[ConfData] = cast(
    ConfData, {**_DEFAULT_CONFIG, CONF_SERVER_PORT: SERVER_PORT}
)


async def async_load_config(hass: HomeAssistant, config: ConfigType) -> ConfData:
    """Load the HTTP config to apply on this startup.

    YAML config is only migrated once. Subsequent boots will ignore YAML and
    use the store exclusively.

    Resolution order:
    - Recovery mode: always use ``stable`` so HA stays reachable after a bad
      config; YAML is ignored entirely (any pending YAML migration is
      deferred to the next normal boot).
    - Normal mode: prefer ``pending`` if set and it has not already failed a
      trial, otherwise ``stable``.
    """
    store = await async_get_and_load_store(hass)
    conf = await store.async_activate_config()
    if hass.config.recovery_mode:
        _LOGGER.info("Recovery mode active; using stable HTTP config")
        return conf

    yaml_conf: ConfData | None = config.get(DOMAIN)
    if store.yaml_migration_done:
        if yaml_conf is not None:
            # YAML is still present after migration completed; surface a repair
            # issue so the user knows their YAML is being ignored.
            ir.async_create_issue(
                hass,
                DOMAIN,
                "yaml_still_present_after_migration",
                breaks_in_ha_version="2027.2.0",
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="yaml_still_present_after_migration",
            )
        else:
            # Clear any leftover deprecation issues if YAML was removed after migration.
            ir.async_delete_issue(hass, DOMAIN, "deprecated_yaml_import_error")
            ir.async_delete_issue(hass, DOMAIN, "deprecated_yaml")
            ir.async_delete_issue(hass, DOMAIN, "yaml_still_present_after_migration")
    elif yaml_conf is None:
        # No YAML config to migrate: the stored config is already the source
        # of truth. Synthesizing a default config here would stage it as a
        # pending trial whenever the built-in default differs from stable
        # (e.g. after the Supervisor default port changed), restarting Home
        # Assistant to revert the never-promoted trial five minutes later.
        await store.async_mark_yaml_migration_done()
    else:
        # Migrate YAML to storage and use it directly for this start. The
        # migration function also marks the migration as done so future
        # starts will ignore any remaining YAML.
        try:
            await store.async_migrate_yaml(yaml_conf)
        except Exception:
            _LOGGER.exception("Failed to migrate HTTP YAML configuration to storage")
            ir.async_create_issue(
                hass,
                DOMAIN,
                "deprecated_yaml_import_error",
                breaks_in_ha_version="2027.2.0",
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key="deprecated_yaml_import_error",
            )
        else:
            conf = await store.async_activate_config()
            ir.async_create_issue(
                hass,
                DOMAIN,
                "deprecated_yaml",
                breaks_in_ha_version="2027.2.0",
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="deprecated_yaml",
            )

    if store.active_config_type is ActiveConfigType.PENDING:
        _LOGGER.info("Using pending HTTP config")
        store.async_schedule_revert_to_stable()
    else:
        _LOGGER.info("Using stable HTTP config")
    return conf


async def async_get_and_load_store(hass: HomeAssistant) -> HTTPConfigStore:
    """Return the singleton HTTP config store and load it."""
    if (store := hass.data.get(DATA_STORE)) is None:
        store = HTTPConfigStore(hass)
        hass.data[DATA_STORE] = store
    await store.async_load()
    return store


class HTTPConfigStore:
    """Persist HTTP config as a stable/pending pair.

    ``stable`` holds the last config the user confirmed as working;
    ``pending`` holds an unconfirmed config the user wants to try on
    the next start. Normal startup prefers ``pending`` so the new
    config gets exercised; recovery mode falls back to ``stable`` so
    Home Assistant can still come up after a bad config. A pending
    config that failed its trial is kept with an error recorded so the
    user can inspect it, but it is never applied again.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the store."""
        self._hass = hass
        self._store = _HTTPStore(
            hass,
            STORAGE_VERSION,
            STORAGE_KEY,
            minor_version=STORAGE_MINOR_VERSION,
            private=True,
            atomic_writes=True,
        )
        # Copied so recording an error on stable never mutates the shared default.
        self._stable: ConfData = _DEFAULT_CONFIG.copy()
        self._pending: ConfData | None = None
        self._active_config_type: ActiveConfigType = ActiveConfigType.DEFAULT
        self._yaml_migration_done = False
        self._loaded = False
        self._load_lock = asyncio.Lock()
        self._revert_unsub: CALLBACK_TYPE | None = None
        self._revert_deadline: datetime | None = None

    @property
    def stable(self) -> ConfData:
        """Return the last confirmed-working config."""
        return self._stable

    @property
    def pending(self) -> ConfData | None:
        """Return the unconfirmed config awaiting promotion, if any."""
        return self._pending

    @property
    def default(self) -> ConfData:
        """Return the built-in default config."""
        # Copied so the caller cannot mutate the shared default config.
        return _DEFAULT_CONFIG.copy()

    @property
    def active_config_type(self) -> ActiveConfigType:
        """Return the slot the running server was started with, if setup ran."""
        return self._active_config_type

    @property
    def revert_deadline(self) -> datetime | None:
        """Return when the pending config auto-reverts to stable, if scheduled."""
        return self._revert_deadline

    @property
    def yaml_migration_done(self) -> bool:
        """Return whether the YAML migration has been completed."""
        return self._yaml_migration_done

    async def async_load(self) -> None:
        """Load the stable and pending configs from disk."""
        if self._loaded:
            return
        async with self._load_lock:
            if self._loaded:
                # Another coroutine may have loaded the config while we were waiting
                # for the lock; check again to avoid unnecessary disk I/O.
                return  # type: ignore[unreachable]
            raw = await self._store.async_load()
            if raw is not None:
                # Stored configs do not pass the schema; restore the enum member.
                for config in (raw[KEY_STABLE], raw[KEY_PENDING]):
                    if config is not None:
                        config[CONF_SSL_PROFILE] = SSLProfile(config[CONF_SSL_PROFILE])
                self._stable = raw[KEY_STABLE]
                self._pending = raw[KEY_PENDING]
                self._yaml_migration_done = raw[KEY_YAML_MIGRATION_DONE]
            self._loaded = True

    async def async_set_pending(self, config: ConfData | None) -> None:
        """Set (or clear) the pending config."""
        await self.async_load()
        if config is not None and _strip_meta(config) == _strip_meta(self._stable):
            # No need to save a pending config that is the same as stable.
            config = None
        if (
            config is not None
            and self._pending is not None
            and self._pending[HTTP_CONFIG_ERROR] is None
            and _strip_meta(config) == _strip_meta(self._pending)
        ):
            # The same config is already pending and has not failed a trial;
            # keep it (and its created_at) as is. A failed pending config
            # falls through so its error is cleared and it is tried again.
            return
        self._pending = config
        if self._pending is not None:
            self._pending[HTTP_CONFIG_CREATED_AT] = dt_util.utcnow().isoformat()
            self._pending[HTTP_CONFIG_ERROR] = None
            self._pending[HTTP_CONFIG_ERROR_MESSAGE] = None
        await self._async_persist()

    async def async_promote_pending(self) -> None:
        """Promote the pending config to stable.

        Raises ``HomeAssistantError`` if there is nothing to promote.
        """
        await self.async_load()
        if self._pending is None:
            raise HomeAssistantError("No pending HTTP config to promote")
        if (error := self._pending[HTTP_CONFIG_ERROR]) is not None:
            raise HomeAssistantError(
                f"Cannot promote pending HTTP config with error: {error}"
            )
        self._stable = self._pending
        self._pending = None
        if self._active_config_type is ActiveConfigType.PENDING:
            # The running config now lives in the stable slot.
            self._active_config_type = ActiveConfigType.STABLE
        # The config is now confirmed; no need to revert it anymore.
        self.async_cancel_revert()
        await self._async_persist()

    @callback
    def async_schedule_revert_to_stable(self) -> None:
        """Schedule reverting the pending config back to stable.

        Loading a pending config is a trial. If the user does not promote it
        within ``AUTO_REVERT_DELAY`` (e.g. because the new config made Home
        Assistant unreachable), automatically mark it as not promoted and
        restart so the last known-good stable config is restored. The failed
        pending config is kept for inspection but never applied again.
        """
        self.async_cancel_revert()
        self._revert_deadline = dt_util.utcnow() + AUTO_REVERT_DELAY
        self._revert_unsub = async_call_later(
            self._hass,
            AUTO_REVERT_DELAY,
            HassJob(
                self._async_revert_to_stable,
                "http config auto-revert",
                cancel_on_shutdown=True,
            ),
        )

    @callback
    def async_cancel_revert(self) -> None:
        """Cancel a scheduled revert, if any.

        Also clears the deadline so ``revert_deadline`` no longer reports a
        revert that will not happen (e.g. after the config is promoted).
        """
        if self._revert_unsub is not None:
            self._revert_unsub()
            self._revert_unsub = None
        self._revert_deadline = None

    async def _async_revert_to_stable(self, _now: datetime) -> None:
        """Mark the unconfirmed pending config reverted and restart to apply stable."""
        self.async_cancel_revert()
        if self._pending is None:
            return
        _LOGGER.warning(
            "Pending HTTP config was not confirmed within %s; reverting to the "
            "stable config and restarting",
            AUTO_REVERT_DELAY,
        )
        self._pending[HTTP_CONFIG_ERROR] = ERROR_NOT_PROMOTED
        await self._async_persist()
        # Imported here to avoid a circular import at module load time.
        from homeassistant.components.homeassistant import (  # noqa: PLC0415
            DOMAIN as HASS_DOMAIN,
            HomeAssistantService,
        )

        await self._hass.services.async_call(HASS_DOMAIN, HomeAssistantService.RESTART)

    async def async_mark_yaml_migration_done(self) -> None:
        """Mark the YAML migration as done without migrating anything.

        Used when there is no YAML config to migrate; the stored config
        stays the source of truth.
        """
        await self.async_load()
        self._yaml_migration_done = True
        await self._async_persist()

    async def async_migrate_yaml(self, config: ConfData) -> None:
        """Migrate YAML config to storage as pending if not the same as the config used for recovery."""
        await self.async_load()
        yaml_config: dict[str, Any] = {CONF_SERVER_PORT: SERVER_PORT, **config}
        _migrate_ssl_profile(yaml_config)
        validated_config = cast(ConfData, HTTP_STORAGE_SCHEMA(yaml_config))
        if self._stable_differs_only_by_lost_proxy_masks(validated_config):
            # Releases up to 2026.7.1 dropped the network mask when storing
            # trusted proxies, and the v1->v2 store migration turned those
            # into host networks (e.g. 10.0.0.0/24 -> 10.0.0.0 -> 10.0.0.0/32).
            # If the YAML config matches stable apart from those lost masks,
            # the user changed nothing: restore the masks in stable instead of
            # staging the YAML as pending.
            self._stable = ConfData(
                **validated_config,
                created_at=self._stable[HTTP_CONFIG_CREATED_AT],
                error=None,
                error_message=None,
            )
        self._pending = None
        if validated_config != _strip_meta(self._stable):
            self._pending = ConfData(
                **validated_config,
                created_at=dt_util.utcnow().isoformat(),
                error=None,
                error_message=None,
            )
        self._yaml_migration_done = True
        await self._async_persist()

    def _stable_differs_only_by_lost_proxy_masks(self, config: ConfData) -> bool:
        """Return True if stable equals ``config`` with the trusted proxy masks lost.

        "Lost" means each proxy was reduced to the host network of its network
        address, the shape the old storage bug produced.
        """
        if (proxies := config.get(CONF_TRUSTED_PROXIES)) is None:
            return False
        return _strip_meta(self._stable) == {
            **config,
            CONF_TRUSTED_PROXIES: [
                _ip_network_str(ip_network(proxy).network_address) for proxy in proxies
            ],
        }

    async def _async_persist(self) -> None:
        """Write the current state to disk (or remove the file if empty)."""
        # An error on the confirmed-working stable config is transient;
        # never persist it.
        await self._store.async_save(
            {
                KEY_STABLE: {
                    **self._stable,
                    HTTP_CONFIG_ERROR: None,
                    HTTP_CONFIG_ERROR_MESSAGE: None,
                },
                KEY_PENDING: self._pending,
                KEY_YAML_MIGRATION_DONE: self._yaml_migration_done,
            }
        )

    async def async_activate_config(self) -> ConfData:
        """Resolve the config to apply on startup and record it as the active slot.

        Normal mode prefers ``pending`` over ``stable``, unless an error is
        recorded on the pending config (it already failed a trial); recovery
        mode always uses ``stable``. If applying the config fails,
        ``async_get_fallback_config`` moves the active slot along the
        fallback chain.
        """
        await self.async_load()
        pending = self._pending
        if (
            not self._hass.config.recovery_mode
            and pending is not None
            and pending[HTTP_CONFIG_ERROR] is None
        ):
            self._active_config_type = ActiveConfigType.PENDING
            return pending
        self._active_config_type = ActiveConfigType.STABLE
        return self._stable

    async def async_get_fallback_config(
        self,
        err: HomeAssistantError | OSError,
    ) -> ConfData:
        """Return the next config to try after the active one could not be applied.

        Implements the fallback chain pending -> stable -> default config, where
        the last step is only taken in recovery mode. Raises when there is no
        (acceptable) fallback left, failing setup: on a normal boot this
        activates recovery mode, in recovery mode it makes the failure visible
        to the outside (e.g. the Supervisor rolls back a Core update whose API
        does not come up).
        """
        await self.async_load()
        failed_type = self._active_config_type
        if (
            failed_type is ActiveConfigType.PENDING
            and (pending := self._pending) is not None
        ):
            # An unconfirmed pending config is under trial and cannot even be
            # applied, so it is known to be bad: record the error on it, revert
            # to the stable config right away and continue this same start with
            # it, instead of waiting out the trial window and restarting.
            _LOGGER.error(
                "The new HTTP configuration could not be applied, reverting to "
                "the previous configuration: %s",
                err,
            )
            pending[HTTP_CONFIG_ERROR] = ERROR_APPLY_FAILED
            pending[HTTP_CONFIG_ERROR_MESSAGE] = str(err)
            self.async_cancel_revert()
            # Persist the pending config with its error so it is not tried again.
            # A write failure must not abort the fallback: the stable config is
            # known to work, and the error annotation is retried on next boot.
            try:
                await self._async_persist()
            except WriteError:
                _LOGGER.warning(
                    "Could not persist the failed HTTP configuration state",
                    exc_info=True,
                )
            self._active_config_type = ActiveConfigType.STABLE
            return self._stable

        if failed_type is ActiveConfigType.DEFAULT:
            # Never record the error on the shared default config.
            failed_config = _DEFAULT_CONFIG
        elif failed_type is ActiveConfigType.DEFAULT_LEGACY_PORT:
            failed_config = _DEFAULT_CONFIG_LEGACY_PORT
        else:
            failed_config = self._stable
            # In-memory only: _async_persist never saves an error on stable.
            failed_config[HTTP_CONFIG_ERROR] = ERROR_APPLY_FAILED
            failed_config[HTTP_CONFIG_ERROR_MESSAGE] = str(err)

        # Determine the next config in the recovery fallback chain. Peer
        # certificate verification never accepts an unverified fallback.
        next_config: ConfData | None = None
        next_type: ActiveConfigType | None = None
        if (
            self._hass.config.recovery_mode
            and CONF_SSL_PEER_CERTIFICATE not in failed_config
        ):
            if failed_type not in (
                ActiveConfigType.DEFAULT,
                ActiveConfigType.DEFAULT_LEGACY_PORT,
            ):
                next_config = _DEFAULT_CONFIG.copy()
                next_type = ActiveConfigType.DEFAULT
            elif (
                failed_type is ActiveConfigType.DEFAULT
                and ENV_SUPERVISOR in os.environ
                # _DEFAULT_CONFIG depends on environment variables
                and _DEFAULT_CONFIG[CONF_SERVER_PORT] != SERVER_PORT
            ):
                # Under Supervisor the previous default port (8123) is still
                # exposed; try it before giving up so the recovery UI stays
                # reachable when the new default port cannot be bound.
                next_config = _DEFAULT_CONFIG_LEGACY_PORT.copy()
                next_type = ActiveConfigType.DEFAULT_LEGACY_PORT

        if next_config is None:
            # In normal mode, fail setup so recovery mode can take over with a
            # reachable configuration. In recovery mode, the fallback chain is
            # exhausted. An unusable SSL configuration already carries a
            # descriptive HomeAssistantError.
            if isinstance(err, HomeAssistantError):
                raise err
            raise HomeAssistantError(
                f"Failed to create HTTP server at port {failed_config[CONF_SERVER_PORT]}: {err}"
            ) from err

        _LOGGER.error(
            "The HTTP configuration could not be applied in recovery mode, "
            "falling back to %s: %s",
            "the default configuration"
            if next_type is ActiveConfigType.DEFAULT
            else f"the previous default port {SERVER_PORT}",
            err,
        )
        assert next_type is not None
        self._active_config_type = next_type
        # Copied so the caller cannot mutate the shared default config.
        return next_config


class _HTTPStore(Store[_HTTPStoreData]):
    """Http store."""

    @override
    async def _async_migrate_func(
        self,
        old_major_version: int,
        old_minor_version: int,
        old_data: dict[str, Any],
    ) -> dict[str, Any]:
        if old_major_version == 1:
            # Run the v1 payload through the storage schema so the v2 ``stable``
            # slot is well-formed (all keys present, values normalised) and the
            # load step can rely on direct key access.
            _migrate_ssl_profile(old_data)
            try:
                stable = HTTP_STORAGE_SCHEMA(old_data)
            except probatio.Invalid:
                _LOGGER.warning(
                    "Discarding invalid v1 HTTP config during migration; "
                    "falling back to defaults"
                )
                stable = _DEFAULT_CONFIG
            old_data = {
                KEY_STABLE: stable,
                KEY_PENDING: None,
                KEY_YAML_MIGRATION_DONE: False,
            }
        if (old_major_version, old_minor_version) < (2, 2):
            # 2.2 added the created_at/error metadata to the config slots
            old_data[KEY_STABLE] = {
                **old_data[KEY_STABLE],
                HTTP_CONFIG_CREATED_AT: dt_util.utcnow().isoformat(),
                HTTP_CONFIG_ERROR: None,
                HTTP_CONFIG_ERROR_MESSAGE: None,
            }
            if old_data[KEY_PENDING] is not None:
                old_data[KEY_PENDING] = {
                    **old_data[KEY_PENDING],
                    HTTP_CONFIG_CREATED_AT: dt_util.utcnow().isoformat(),
                    HTTP_CONFIG_ERROR: None,
                    HTTP_CONFIG_ERROR_MESSAGE: None,
                }
        if old_major_version < 3:
            # Version 3 versioned the SSL profiles; older versions do not know
            # the versioned names, hence the major bump.
            _migrate_ssl_profile(old_data[KEY_STABLE])
            if old_data[KEY_PENDING] is not None:
                _migrate_ssl_profile(old_data[KEY_PENDING])
        if (old_major_version, old_minor_version) < (3, 2):
            # 3.2 added requiring the peer certificate on remote access.
            old_data[KEY_STABLE].setdefault(CONF_SSL_PEER_CERTIFICATE_REMOTE, False)
            if old_data[KEY_PENDING] is not None:
                old_data[KEY_PENDING].setdefault(
                    CONF_SSL_PEER_CERTIFICATE_REMOTE, False
                )
        return old_data
