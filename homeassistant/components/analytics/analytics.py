"""Analytics helper class for the analytics integration."""

import asyncio
from asyncio import timeout
from collections.abc import Awaitable, Callable, Iterable, Mapping
import contextlib
from dataclasses import asdict as dataclass_asdict, dataclass, field
from datetime import datetime
import random
import time
from typing import Any, Protocol
import uuid

import aiohttp

from homeassistant import config as conf_util
from homeassistant.components import hassio
from homeassistant.components.api import ATTR_INSTALLATION_TYPE
from homeassistant.components.automation import DOMAIN as AUTOMATION_DOMAIN
from homeassistant.components.energy import (
    DOMAIN as ENERGY_DOMAIN,
    is_configured as energy_is_configured,
)
from homeassistant.components.labs import async_is_preview_feature_enabled
from homeassistant.components.recorder import (
    DOMAIN as RECORDER_DOMAIN,
    get_instance as get_recorder_instance,
)
from homeassistant.config_entries import SOURCE_IGNORE
from homeassistant.const import (
    ATTR_DOMAIN,
    BASE_PLATFORMS,
    EntityStateAttribute,
    __version__ as HA_VERSION,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    HassJob,
    HomeAssistant,
    ReleaseChannel,
    callback,
    get_release_channel,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.hassio import is_hassio
from homeassistant.helpers.singleton import singleton
from homeassistant.helpers.storage import Store
from homeassistant.helpers.system_info import async_get_system_info
from homeassistant.helpers.typing import Undefined
from homeassistant.loader import (
    Integration,
    IntegrationNotFound,
    async_get_integration,
    async_get_integrations,
)
from homeassistant.setup import async_get_loaded_integrations

from .const import (
    ATTR_ADDON_COUNT,
    ATTR_ADDONS,
    ATTR_ARCH,
    ATTR_AUTO_UPDATE,
    ATTR_AUTOMATION_COUNT,
    ATTR_BASE,
    ATTR_BOARD,
    ATTR_CERTIFICATE,
    ATTR_CONFIGURED,
    ATTR_CUSTOM_INTEGRATIONS,
    ATTR_DIAGNOSTICS,
    ATTR_ENERGY,
    ATTR_ENGINE,
    ATTR_HEALTHY,
    ATTR_INTEGRATION_COUNT,
    ATTR_INTEGRATIONS,
    ATTR_OPERATING_SYSTEM,
    ATTR_PROTECTED,
    ATTR_RECORDER,
    ATTR_SLUG,
    ATTR_SNAPSHOTS,
    ATTR_STATE_COUNT,
    ATTR_STATISTICS,
    ATTR_SUPERVISOR,
    ATTR_SUPPORTED,
    ATTR_USAGE,
    ATTR_USER_COUNT,
    ATTR_UUID,
    ATTR_VERSION,
    BASIC_ENDPOINT_URL,
    BASIC_ENDPOINT_URL_DEV,
    DOMAIN,
    INTERVAL,
    LOGGER,
    PREFERENCE_SCHEMA,
    SNAPSHOT_DEFAULT_URL,
    SNAPSHOT_URL_PATH,
    SNAPSHOT_VERSION,
    STORAGE_KEY,
    STORAGE_VERSION,
)

DATA_ANALYTICS_MODIFIERS = "analytics_modifiers"

type AnalyticsModifier = Callable[
    [HomeAssistant, AnalyticsInput], Awaitable[AnalyticsModifications]
]


@singleton(DATA_ANALYTICS_MODIFIERS)
def _async_get_modifiers(
    hass: HomeAssistant,
) -> dict[str, AnalyticsModifier | None]:
    """Return the analytics modifiers."""
    return {}


@dataclass
class AnalyticsInput:
    """Analytics input for a single integration.

    This is sent to integrations that implement the platform.
    """

    device_ids: Iterable[str] = field(default_factory=list)
    entity_ids: Iterable[str] = field(default_factory=list)


@dataclass
class AnalyticsModifications:
    """Analytics config for a single integration.

    This is used by integrations that implement the platform.
    """

    remove: bool = False
    devices: Mapping[str, DeviceAnalyticsModifications] | None = None
    entities: Mapping[str, EntityAnalyticsModifications] | None = None


@dataclass
class DeviceAnalyticsModifications:
    """Analytics config for a single device.

    This is used by integrations that implement the platform.
    """

    remove: bool = False


@dataclass
class EntityAnalyticsModifications:
    """Analytics config for a single entity.

    This is used by integrations that implement the platform.
    """

    remove: bool = False


class AnalyticsPlatformProtocol(Protocol):
    """Define the format of analytics platforms."""

    async def async_modify_analytics(
        self,
        hass: HomeAssistant,
        analytics_input: AnalyticsInput,
    ) -> AnalyticsModifications:
        """Modify the analytics."""


async def _async_get_analytics_platform(
    hass: HomeAssistant, domain: str
) -> AnalyticsPlatformProtocol | None:
    """Get analytics platform."""
    try:
        integration = await async_get_integration(hass, domain)
    except IntegrationNotFound:
        return None
    try:
        return await integration.async_get_platform(DOMAIN)
    except ImportError:
        return None


async def _async_get_modifier(
    hass: HomeAssistant, domain: str
) -> AnalyticsModifier | None:
    """Get analytics modifier."""
    modifiers = _async_get_modifiers(hass)
    modifier = modifiers.get(domain, Undefined)

    if modifier is not Undefined:
        return modifier

    platform = await _async_get_analytics_platform(hass, domain)
    if platform is None:
        modifiers[domain] = None
        return None

    modifier = getattr(platform, "async_modify_analytics", None)
    modifiers[domain] = modifier
    return modifier


def gen_uuid() -> str:
    """Generate a new UUID."""
    return uuid.uuid4().hex


RELEASE_CHANNEL = get_release_channel()


@dataclass
class AnalyticsData:
    """Analytics data."""

    onboarded: bool
    preferences: dict[str, bool]
    uuid: str | None = None
    submission_identifier: str | None = None
    snapshot_submission_time: float | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AnalyticsData:
        """Initialize analytics data from a dict."""
        return cls(
            data["onboarded"],
            data["preferences"],
            data["uuid"],
            data.get("submission_identifier"),
            data.get("snapshot_submission_time"),
        )


class Analytics:
    """Analytics helper class for the analytics integration."""

    def __init__(
        self,
        hass: HomeAssistant,
        snapshots_url: str | None = None,
    ) -> None:
        """Initialize the Analytics class."""
        self._hass: HomeAssistant = hass
        self._snapshots_url = snapshots_url

        self._session = async_get_clientsession(hass)
        self._data = AnalyticsData(False, {})
        self._store = Store[dict[str, Any]](hass, STORAGE_VERSION, STORAGE_KEY)
        self._basic_scheduled: CALLBACK_TYPE | None = None
        self._snapshot_scheduled: CALLBACK_TYPE | None = None

    @property
    def preferences(self) -> dict:
        """Return the current active preferences."""
        preferences = self._data.preferences
        return {
            ATTR_BASE: preferences.get(ATTR_BASE, False),
            ATTR_DIAGNOSTICS: preferences.get(ATTR_DIAGNOSTICS, False),
            ATTR_USAGE: preferences.get(ATTR_USAGE, False),
            ATTR_STATISTICS: preferences.get(ATTR_STATISTICS, False),
            ATTR_SNAPSHOTS: preferences.get(ATTR_SNAPSHOTS, False),
        }

    @property
    def onboarded(self) -> bool:
        """Return bool if the user has made a choice."""
        return self._data.onboarded

    @property
    def uuid(self) -> str | None:
        """Return the uuid for the analytics integration."""
        return self._data.uuid

    @property
    def endpoint_basic(self) -> str:
        """Return the endpoint that will receive the payload."""
        if RELEASE_CHANNEL is ReleaseChannel.DEV:
            # dev installations will contact the dev analytics environment
            return BASIC_ENDPOINT_URL_DEV
        return BASIC_ENDPOINT_URL

    @property
    def supervisor(self) -> bool:
        """Return bool if a supervisor is present."""
        return is_hassio(self._hass)

    @property
    def _snapshots_enabled(self) -> bool:
        """Check if snapshots feature is enabled via labs."""
        return async_is_preview_feature_enabled(self._hass, DOMAIN, "snapshots")

    async def load(self) -> None:
        """Load preferences."""
        stored = await self._store.async_load()
        if stored:
            self._data = AnalyticsData.from_dict(stored)
            if self._async_ensure_uuid():
                await self._save()

        if self.supervisor and not self.onboarded:
            # This may raise HassioNotReadyError if Supervisor was unreachable.
            # The caller is responsible for handling this and triggering a retry.
            supervisor_info = hassio.get_supervisor_info(self._hass)

            # User have not configured analytics, get this setting from the supervisor
            if supervisor_info[ATTR_DIAGNOSTICS] and not self.preferences.get(
                ATTR_DIAGNOSTICS, False
            ):
                self._data.preferences[ATTR_DIAGNOSTICS] = True
            elif not supervisor_info[ATTR_DIAGNOSTICS] and self.preferences.get(
                ATTR_DIAGNOSTICS, False
            ):
                self._data.preferences[ATTR_DIAGNOSTICS] = False

    @callback
    def _async_ensure_uuid(self) -> bool:
        """Generate the UUID once opted in, return True if it was generated."""
        if self._data.uuid is not None or not self.preferences[ATTR_BASE]:
            return False
        self._data.uuid = gen_uuid()
        return True

    async def _save(self) -> None:
        """Save data."""
        await self._store.async_save(dataclass_asdict(self._data))

    async def save_preferences(self, preferences: dict) -> None:
        """Save preferences."""
        preferences = PREFERENCE_SCHEMA(preferences)
        self._data.preferences.update(preferences)
        self._data.onboarded = True
        self._async_ensure_uuid()

        await self._save()

        if self.supervisor:
            await hassio.async_update_diagnostics(
                self._hass, self.preferences.get(ATTR_DIAGNOSTICS, False)
            )

    async def send_analytics(self, _: datetime | None = None) -> None:
        """Send analytics."""
        if not self.onboarded or not self.preferences.get(ATTR_BASE, False):
            return

        if (payload := await self._async_analytics_payload()) is None:
            return

        try:
            async with timeout(30):
                response = await self._session.post(self.endpoint_basic, json=payload)
                if response.status == 200:
                    LOGGER.info(
                        (
                            "Submitted analytics to Home Assistant servers. "
                            "Information submitted includes %s"
                        ),
                        payload,
                    )
                else:
                    LOGGER.warning(
                        "Sending analytics failed with statuscode %s from %s",
                        response.status,
                        self.endpoint_basic,
                    )
        except TimeoutError:
            LOGGER.error("Timeout sending analytics to %s", BASIC_ENDPOINT_URL)
        except aiohttp.ClientError as err:
            LOGGER.error("Error sending analytics to %s: %r", BASIC_ENDPOINT_URL, err)

    async def _async_analytics_payload(self) -> dict[str, Any] | None:
        """Return the analytics payload, None if the configuration is invalid."""
        hass = self._hass
        supervisor_info = None
        addons_info: dict[str, Any] | None = None
        operating_system_info: dict[str, Any] = {}

        if self.supervisor:
            # Try to pull Supervisor information, but don't fail if some or all
            # of it is unavailable due to setup failures in the hassio integration.
            with contextlib.suppress(hassio.HassioNotReadyError):
                supervisor_info = hassio.get_supervisor_info(hass)
            with contextlib.suppress(hassio.HassioNotReadyError):
                operating_system_info = hassio.get_os_info(hass)
            with contextlib.suppress(hassio.HassioNotReadyError):
                addons_info = hassio.get_addons_info(hass)

        system_info = await async_get_system_info(hass)
        integrations = []
        custom_integrations = []
        addons: list[dict[str, Any]] = []
        payload: dict = {
            ATTR_UUID: self.uuid,
            ATTR_VERSION: HA_VERSION,
            ATTR_INSTALLATION_TYPE: system_info[ATTR_INSTALLATION_TYPE],
        }

        if supervisor_info is not None:
            payload[ATTR_SUPERVISOR] = {
                ATTR_HEALTHY: supervisor_info[ATTR_HEALTHY],
                ATTR_SUPPORTED: supervisor_info[ATTR_SUPPORTED],
                ATTR_ARCH: supervisor_info[ATTR_ARCH],
            }

        if operating_system_info.get(ATTR_BOARD) is not None:
            payload[ATTR_OPERATING_SYSTEM] = {
                ATTR_BOARD: operating_system_info[ATTR_BOARD],
                ATTR_VERSION: operating_system_info[ATTR_VERSION],
            }

        if self.preferences.get(ATTR_USAGE, False) or self.preferences.get(
            ATTR_STATISTICS, False
        ):
            ent_reg = er.async_get(hass)

            try:
                yaml_configuration = await conf_util.async_hass_config_yaml(hass)
            except HomeAssistantError as err:
                LOGGER.error(err)
                return None

            configuration_set = _domains_from_yaml_config(yaml_configuration)

            er_platforms = {
                entity.platform
                for entity in ent_reg.entities.values()
                if not entity.disabled
            }

            domains = async_get_loaded_integrations(hass)
            configured_integrations = await async_get_integrations(hass, domains)
            enabled_domains = set(configured_integrations)

            for integration in configured_integrations.values():
                if isinstance(integration, IntegrationNotFound):
                    continue

                if isinstance(integration, BaseException):
                    raise integration

                if not self._async_should_report_integration(
                    integration=integration,
                    yaml_domains=configuration_set,
                    entity_registry_platforms=er_platforms,
                ):
                    continue

                if not integration.is_built_in:
                    custom_integrations.append(
                        {
                            ATTR_DOMAIN: integration.domain,
                            ATTR_VERSION: integration.version,
                        }
                    )
                    continue

                integrations.append(integration.domain)

            if addons_info:
                supervisor_client = hassio.get_supervisor_client(hass)
                installed_addons = await asyncio.gather(
                    *(supervisor_client.addons.addon_info(slug) for slug in addons_info)
                )
                addons.extend(
                    {
                        ATTR_SLUG: addon.slug,
                        ATTR_PROTECTED: addon.protected,
                        ATTR_VERSION: addon.version,
                        ATTR_AUTO_UPDATE: addon.auto_update,
                    }
                    for addon in installed_addons
                )

        if self.preferences.get(ATTR_USAGE, False):
            payload[ATTR_CERTIFICATE] = hass.http.ssl_certificate is not None
            payload[ATTR_INTEGRATIONS] = integrations
            payload[ATTR_CUSTOM_INTEGRATIONS] = custom_integrations
            if supervisor_info is not None:
                payload[ATTR_ADDONS] = addons

            if ENERGY_DOMAIN in enabled_domains:
                payload[ATTR_ENERGY] = {
                    ATTR_CONFIGURED: await energy_is_configured(hass)
                }

            if RECORDER_DOMAIN in enabled_domains:
                instance = get_recorder_instance(hass)
                engine = instance.database_engine
                if engine and engine.version is not None:
                    payload[ATTR_RECORDER] = {
                        ATTR_ENGINE: engine.dialect.value,
                        ATTR_VERSION: engine.version,
                    }

        if self.preferences.get(ATTR_STATISTICS, False):
            payload[ATTR_STATE_COUNT] = hass.states.async_entity_ids_count()
            payload[ATTR_AUTOMATION_COUNT] = hass.states.async_entity_ids_count(
                AUTOMATION_DOMAIN
            )
            payload[ATTR_INTEGRATION_COUNT] = len(integrations)
            if supervisor_info is not None:
                payload[ATTR_ADDON_COUNT] = len(addons)
            payload[ATTR_USER_COUNT] = len(
                [
                    user
                    for user in await hass.auth.async_get_users()
                    if not user.system_generated
                ]
            )

        return payload

    @callback
    def _async_should_report_integration(
        self,
        integration: Integration,
        yaml_domains: set[str],
        entity_registry_platforms: set[str],
    ) -> bool:
        """Return a bool to indicate if this integration should be reported."""
        if integration.disabled:
            return False

        # Check if the integration is defined in YAML or in the entity registry
        if (
            integration.domain in yaml_domains
            or integration.domain in entity_registry_platforms
        ):
            return True

        # Check if the integration provide a config flow
        if not integration.config_flow:
            return False

        entries = self._hass.config_entries.async_entries(integration.domain)

        # Filter out ignored and disabled entries
        return any(
            entry
            for entry in entries
            if entry.source != SOURCE_IGNORE and entry.disabled_by is None
        )

    async def async_preview(self) -> dict[str, dict[str, Any] | None]:
        """Return the payloads that would be sent right now."""
        analytics_payload = None
        snapshot_payload = None
        if self.preferences[ATTR_BASE]:
            analytics_payload = await self._async_analytics_payload()
        if self.preferences[ATTR_SNAPSHOTS] and self._snapshots_enabled:
            snapshot_payload = await _async_snapshot_payload(self._hass) or None
        return {"analytics": analytics_payload, "snapshot": snapshot_payload}

    async def send_snapshot(self, _: datetime | None = None) -> None:
        """Send a snapshot."""
        if not self.onboarded or not self.preferences.get(ATTR_SNAPSHOTS, False):
            return

        payload = await _async_snapshot_payload(self._hass)

        if not payload:
            LOGGER.info("Skipping snapshot submission, no data to send")
            return

        headers = {
            "Content-Type": "application/json",
            "User-Agent": f"home-assistant/{HA_VERSION}",
        }
        if self._data.submission_identifier is not None:
            headers["X-Device-Database-Submission-Identifier"] = (
                self._data.submission_identifier
            )

        url = (
            self._snapshots_url
            if self._snapshots_url is not None
            else SNAPSHOT_DEFAULT_URL
        )
        url += SNAPSHOT_URL_PATH

        try:
            async with timeout(30):
                response = await self._session.post(url, json=payload, headers=headers)

                if response.status == 200:  # OK
                    response_data = await response.json()
                    new_identifier = response_data.get("submission_identifier")

                    if (
                        new_identifier is not None
                        and new_identifier != self._data.submission_identifier
                    ):
                        self._data.submission_identifier = new_identifier
                        await self._save()

                    LOGGER.info(
                        "Submitted snapshot analytics to Home Assistant servers"
                    )

                elif response.status == 400:  # Bad Request
                    response_data = await response.json()
                    error_kind = response_data.get("kind", "unknown")
                    error_message = response_data.get("message", "Unknown error")

                    if error_kind == "invalid-submission-identifier":
                        # Clear the invalid identifier and retry on next cycle
                        LOGGER.warning(
                            "Invalid submission identifier to %s, clearing: %s",
                            url,
                            error_message,
                        )
                        self._data.submission_identifier = None
                        await self._save()
                    else:
                        LOGGER.warning(
                            "Malformed snapshot analytics submission (%s) to %s: %s",
                            error_kind,
                            url,
                            error_message,
                        )

                elif response.status == 503:  # Service Unavailable
                    response_text = await response.text()
                    LOGGER.warning(
                        "Snapshot analytics service %s unavailable: %s",
                        url,
                        response_text,
                    )

                else:
                    LOGGER.warning(
                        "Unexpected status code %s when submitting"
                        " snapshot analytics to %s",
                        response.status,
                        url,
                    )

        except TimeoutError:
            LOGGER.error(
                "Timeout sending snapshot analytics to %s",
                url,
            )
        except aiohttp.ClientError as err:
            LOGGER.error(
                "Error sending snapshot analytics to %s: %r",
                url,
                err,
            )

    async def async_schedule(self) -> None:
        """Schedule analytics."""
        if not self.onboarded:
            LOGGER.debug("Analytics not scheduled")
            if self._basic_scheduled is not None:
                self._basic_scheduled()
                self._basic_scheduled = None
            if self._snapshot_scheduled:
                self._snapshot_scheduled()
                self._snapshot_scheduled = None
            return

        if not self.preferences.get(ATTR_BASE, False):
            LOGGER.debug("Basic analytics not scheduled")
            if self._basic_scheduled is not None:
                self._basic_scheduled()
                self._basic_scheduled = None
        elif self._basic_scheduled is None:
            # Wait 15 min after started for basic analytics
            self._basic_scheduled = async_call_later(
                self._hass,
                900,
                HassJob(
                    self._async_schedule_basic,
                    name="basic analytics schedule",
                    cancel_on_shutdown=True,
                ),
            )

        if (
            not self.preferences.get(ATTR_SNAPSHOTS, False)
            or not self._snapshots_enabled
        ):
            LOGGER.debug("Snapshot analytics not scheduled")
            if self._snapshot_scheduled:
                self._snapshot_scheduled()
                self._snapshot_scheduled = None
        elif self._snapshot_scheduled is None:
            snapshot_submission_time = self._data.snapshot_submission_time

            interval_seconds = INTERVAL.total_seconds()

            if snapshot_submission_time is None:
                # Randomize the submission time within the 24 hours
                snapshot_submission_time = random.uniform(0, interval_seconds)
                self._data.snapshot_submission_time = snapshot_submission_time
                await self._save()
                LOGGER.debug(
                    "Initialized snapshot submission time to %s",
                    snapshot_submission_time,
                )

            # Calculate delay until next submission
            current_time = time.time()
            delay = (snapshot_submission_time - current_time) % interval_seconds

            self._snapshot_scheduled = async_call_later(
                self._hass,
                delay,
                HassJob(
                    self._async_schedule_snapshots,
                    name="snapshot analytics schedule",
                    cancel_on_shutdown=True,
                ),
            )

    async def _async_schedule_basic(self, _: datetime | None = None) -> None:
        """Schedule basic analytics."""
        await self.send_analytics()

        # Send basic analytics every day
        self._basic_scheduled = async_track_time_interval(
            self._hass,
            self.send_analytics,
            INTERVAL,
            name="basic analytics daily",
            cancel_on_shutdown=True,
        )

    async def _async_schedule_snapshots(self, _: datetime | None = None) -> None:
        """Schedule snapshot analytics."""
        await self.send_snapshot()

        # Send snapshot analytics every day
        self._snapshot_scheduled = async_track_time_interval(
            self._hass,
            self.send_snapshot,
            INTERVAL,
            name="snapshot analytics daily",
            cancel_on_shutdown=True,
        )


def _domains_from_yaml_config(yaml_configuration: dict[str, Any]) -> set[str]:
    """Extract domains from the YAML configuration."""
    domains = set(yaml_configuration)
    for platforms in conf_util.extract_platform_integrations(
        yaml_configuration, BASE_PLATFORMS
    ).values():
        domains.update(platforms)
    return domains


DEFAULT_ANALYTICS_CONFIG = AnalyticsModifications()
DEFAULT_DEVICE_ANALYTICS_CONFIG = DeviceAnalyticsModifications()
DEFAULT_ENTITY_ANALYTICS_CONFIG = EntityAnalyticsModifications()


def _device_payload(device_entry: dr.AnyDeviceEntry) -> dict[str, Any]:
    """Return the analytics payload for a device or child device."""
    if isinstance(device_entry, dr.ChildDeviceEntry):
        # A child device carries no hardware or firmware metadata of its own;
        # it is reported with its parent referenced as via_device.
        return {
            "entry_type": None,
            "has_configuration_url": False,
            "hw_version": None,
            "manufacturer": None,
            "model": None,
            "model_id": None,
            "sw_version": None,
            "via_device": device_entry.parent_device_id,
            "entities": [],
        }
    return {
        "entry_type": device_entry.entry_type,
        "has_configuration_url": device_entry.configuration_url is not None,
        "hw_version": device_entry.hw_version,
        "manufacturer": device_entry.manufacturer,
        "model": device_entry.model,
        "model_id": device_entry.model_id,
        "sw_version": device_entry.sw_version,
        "via_device": device_entry.via_device_id,
        "entities": [],
    }


async def _async_snapshot_payload(hass: HomeAssistant) -> dict:  # noqa: C901
    """Return detailed information about entities and devices for a snapshot."""
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    integration_inputs: dict[str, tuple[list[str], list[str]]] = {}
    integration_configs: dict[str, AnalyticsModifications] = {}

    removed_devices: set[str] = set()

    # Get device list
    for device_entry in (*dev_reg.devices, *dev_reg.child_devices):
        config_entry = hass.config_entries.async_get_entry(device_entry.config_entry_id)

        if config_entry is None:
            continue

        # Only full devices can be service devices; child devices never are.
        if (
            isinstance(device_entry, dr.DeviceEntry)
            and device_entry.entry_type is dr.DeviceEntryType.SERVICE
        ):
            removed_devices.add(device_entry.id)
            continue

        integration_domain = config_entry.domain

        integration_input = integration_inputs.setdefault(integration_domain, ([], []))
        integration_input[0].append(device_entry.id)

    # Get entity list
    for entity_entry in ent_reg.entities.values():
        integration_domain = entity_entry.platform

        integration_input = integration_inputs.setdefault(integration_domain, ([], []))
        integration_input[1].append(entity_entry.entity_id)

    integrations = {
        domain: integration
        for domain, integration in (
            await async_get_integrations(hass, integration_inputs.keys())
        ).items()
        if isinstance(integration, Integration)
    }

    # Filter out custom integrations and integrations that are not device or hub type
    integration_inputs = {
        domain: integration_info
        for domain, integration_info in integration_inputs.items()
        if (integration := integrations.get(domain)) is not None
        and integration.is_built_in
        and integration.manifest.get("integration_type") in ("device", "hub")
    }

    # Call integrations that implement the analytics platform
    for integration_domain, integration_input in integration_inputs.items():
        if (
            modifier := await _async_get_modifier(hass, integration_domain)
        ) is not None:
            try:
                integration_config = await modifier(
                    hass, AnalyticsInput(*integration_input)
                )
            except Exception as err:  # noqa: BLE001
                LOGGER.exception(
                    "Calling async_modify_analytics for integration '%s' failed: %s",
                    integration_domain,
                    err,
                )
                integration_configs[integration_domain] = AnalyticsModifications(
                    remove=True
                )
                continue

            if not isinstance(integration_config, AnalyticsModifications):
                LOGGER.error(  # type: ignore[unreachable]
                    "Calling async_modify_analytics for integration"
                    " '%s' did not return an AnalyticsConfig",
                    integration_domain,
                )
                integration_configs[integration_domain] = AnalyticsModifications(
                    remove=True
                )
                continue

            integration_configs[integration_domain] = integration_config

    integrations_info: dict[str, dict[str, Any]] = {}

    # We need to refer to other devices, for example in `via_device` field.
    # We don't however send the original device ids outside of Home Assistant,
    # instead we refer to devices by
    # (integration_domain, index_in_integration_device_list).
    device_id_mapping: dict[str, tuple[str, int]] = {}

    # Fill out information about devices
    for integration_domain, integration_input in integration_inputs.items():
        integration_config = integration_configs.get(
            integration_domain, DEFAULT_ANALYTICS_CONFIG
        )

        if integration_config.remove:
            continue

        integration_info = integrations_info.setdefault(
            integration_domain, {"devices": [], "entities": []}
        )

        devices_info = integration_info["devices"]

        for device_id in integration_input[0]:
            device_config = DEFAULT_DEVICE_ANALYTICS_CONFIG
            if integration_config.devices is not None:
                device_config = integration_config.devices.get(device_id, device_config)

            if device_config.remove:
                removed_devices.add(device_id)
                continue

            resolved_device = dev_reg.async_get(device_id)
            if resolved_device is None:
                # The device was removed while we were awaiting above
                removed_devices.add(device_id)
                continue

            device_id_mapping[device_id] = (integration_domain, len(devices_info))

            devices_info.append(_device_payload(resolved_device))

    # Fill out via_device with new device ids
    for integration_info in integrations_info.values():
        for device_info in integration_info["devices"]:
            if device_info["via_device"] is None:
                continue
            device_info["via_device"] = device_id_mapping.get(device_info["via_device"])

    # Fill out information about entities
    for integration_domain, integration_input in integration_inputs.items():
        integration_config = integration_configs.get(
            integration_domain, DEFAULT_ANALYTICS_CONFIG
        )

        if integration_config.remove:
            continue

        integration_info = integrations_info.setdefault(
            integration_domain, {"devices": [], "entities": []}
        )

        devices_info = integration_info["devices"]
        entities_info = integration_info["entities"]

        for entity_id in integration_input[1]:
            entity_config = DEFAULT_ENTITY_ANALYTICS_CONFIG
            if integration_config.entities is not None:
                entity_config = integration_config.entities.get(
                    entity_id, entity_config
                )

            if entity_config.remove:
                continue

            entity_entry = ent_reg.entities[entity_id]

            entity_state = hass.states.get(entity_id)

            entity_info = {
                # LIMITATION: `assumed_state` can be overridden by users;
                # we should replace it with the original value in the future.
                # It is also not present, if entity is not in the state machine,
                # which can happen for disabled entities.
                "assumed_state": (
                    entity_state.attributes.get(
                        EntityStateAttribute.ASSUMED_STATE, False
                    )
                    if entity_state is not None
                    else None
                ),
                "domain": entity_entry.domain,
                "entity_category": entity_entry.entity_category,
                "has_entity_name": entity_entry.has_entity_name,
                "original_device_class": entity_entry.original_device_class,
                # LIMITATION: `unit_of_measurement` can be overridden by users;
                # we should replace it with the original value in the future.
                "unit_of_measurement": entity_entry.unit_of_measurement,
            }

            if (device_id_ := entity_entry.device_id) is not None:
                if device_id_ in removed_devices:
                    # The device was removed, so we remove the entity too
                    continue

                if (
                    new_device_id := device_id_mapping.get(device_id_)
                ) is not None and (new_device_id[0] == integration_domain):
                    device_info = devices_info[new_device_id[1]]
                    device_info["entities"].append(entity_info)
                    continue

            entities_info.append(entity_info)

    return integrations_info


async def async_devices_payload(hass: HomeAssistant) -> dict:
    """Return detailed information about entities and devices for a direct download."""
    return {
        "version": f"home-assistant:{SNAPSHOT_VERSION}",
        "home_assistant": HA_VERSION,
        "integrations": await _async_snapshot_payload(hass),
    }
