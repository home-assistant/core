"""Config flow for the OpenThread Border Router integration."""

from contextlib import suppress
import logging
from typing import TYPE_CHECKING, Any, cast, override

import aiohttp
import probatio
import python_otbr_api
from python_otbr_api import tlv_parser
from python_otbr_api.tlv_parser import MeshcopTLVType
import yarl

from homeassistant.components.hassio import AddonError, AddonManager
from homeassistant.components.homeassistant_yellow import hardware as yellow_hardware
from homeassistant.components.thread import (
    async_get_dataset_lock,
    async_get_preferred_dataset,
    async_get_propagation_windows,
    async_get_store,
    async_get_unconfirmed_changes,
    datasets_equivalent,
)
from homeassistant.config_entries import (
    SOURCE_HASSIO,
    SOURCE_RECONFIGURE,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.hassio import HassioServiceInfo
from homeassistant.util.hass_dict import HassKey

from .const import API_TIMEOUT, DEFAULT_CHANNEL, DOMAIN
from .util import (
    compose_default_network_name,
    generate_random_pan_id,
    get_allowed_channel,
)

if TYPE_CHECKING:
    from .types import OTBRConfigEntry

_LOGGER = logging.getLogger(__name__)

# Writes of the preferred dataset before one replaced during each is given up.
DATASET_WRITE_TRIES = 3


class AlreadyConfigured(HomeAssistantError):
    """Raised when the router is already configured."""


# Per app, its latest discovery: a flow held back for it configures that one.
HASSIO_DISCOVERY_KEY: HassKey[dict[str, HassioServiceInfo]] = HassKey(
    f"{DOMAIN}_hassio_discovery"
)


class DatasetPropagating(HomeAssistantError):
    """Raised while a change of the preferred network propagates or awaits confirmation."""

    def __init__(self, remaining: int, extended_pan_id: str) -> None:
        """Initialize with the network and the seconds its window has left.

        None left: the change is through, but the store has not followed it.
        """
        super().__init__()
        self.remaining = remaining
        self.extended_pan_id = extended_pan_id

    @property
    def error(self) -> str:
        """Return the form error for it."""
        return "dataset_propagating" if self.remaining else "dataset_unconfirmed"


@callback
def get_addon_manager(hass: HomeAssistant, slug: str) -> AddonManager:
    """Get the add-on manager."""
    return AddonManager(hass, _LOGGER, "OpenThread Border Router", slug)


def _is_yellow(hass: HomeAssistant) -> bool:
    """Return True if Home Assistant is running on a Home Assistant Yellow."""
    try:
        yellow_hardware.async_info(hass)
    except HomeAssistantError:
        return False
    return True


async def _title(hass: HomeAssistant, discovery_info: HassioServiceInfo) -> str:
    """Return config entry title."""
    device: str | None = None
    addon_manager = get_addon_manager(hass, discovery_info.slug)

    with suppress(AddonError):
        addon_info = await addon_manager.async_get_addon_info()
        device = addon_info.options.get("device")

    if _is_yellow(hass) and device == "/dev/ttyAMA1":
        return f"Home Assistant Yellow ({discovery_info.name})"

    if device and ("Connect_ZBT-1" in device or "SkyConnect" in device):
        return f"Home Assistant Connect ZBT-1 ({discovery_info.name})"

    if device and "Nabu_Casa_ZBT-2" in device:
        return f"Home Assistant Connect ZBT-2 ({discovery_info.name})"

    return discovery_info.name


class OTBRConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for OpenThread Border Router."""

    VERSION = 1

    _hassio_discovery: HassioServiceInfo | None = None
    # The network whose change holds the discovered router back.
    _held_for = ""
    # A router this flow wrote to without switching it on, by border agent ID
    # since a rediscovery may move it, and every preferred dataset it sent it.
    _unfinished: tuple[bytes, list[str]] | None = None

    async def _set_dataset(
        self, api: python_otbr_api.OTBR, otbr_url: str, border_agent_id: bytes
    ) -> None:
        """Connect to the OTBR and create or apply a dataset if it doesn't have one."""
        # A channel change in between would leave this router on the old channel.
        async with async_get_dataset_lock(self.hass):
            await self._async_set_dataset(api, otbr_url, border_agent_id)

    async def _async_set_dataset(
        self, api: python_otbr_api.OTBR, otbr_url: str, border_agent_id: bytes
    ) -> None:
        """Create or apply a dataset. The caller holds the dataset lock."""
        if (active := await api.get_active_dataset_tlvs()) is not None and not (
            self._unfinished is not None
            and self._unfinished[0] == border_agent_id
            # Still on a dataset this flow sent, not configured anew meanwhile.
            and any(
                datasets_equivalent(
                    tlv_parser.parse_tlv(active.hex()), tlv_parser.parse_tlv(tlvs)
                )
                for tlvs in self._unfinished[1]
            )
        ):
            return
        if self._unfinished is None or self._unfinished[0] != border_agent_id:
            self._unfinished = (border_agent_id, [])
        sent = self._unfinished[1]
        # Imports take no lock: one during the write may replace the preferred
        # dataset, which the router is not switched on with, but given anew.
        for _ in range(DATASET_WRITE_TRIES):
            if (
                written := await self._async_write_dataset(api, otbr_url, sent)
            ) is None or written == await async_get_preferred_dataset(self.hass):
                await api.set_enabled(True)
                self._unfinished = None
                return
        # Replaced during every write: its network is changing. A retry gives
        # the router the dataset anew.
        xpan = tlv_parser.parse_tlv(sent[-1]).get(MeshcopTLVType.EXTPANID)
        raise DatasetPropagating(0, str(xpan).lower())

    async def _async_write_dataset(
        self, api: python_otbr_api.OTBR, otbr_url: str, sent: list[str]
    ) -> str | None:
        """Write the preferred dataset, or a new one; return the preferred one written.

        sent collects the preferred datasets sent.
        """
        allowed_channel = await get_allowed_channel(self.hass, otbr_url)
        # Loaded before the preferred dataset is read: nothing waits
        # between that read and the write.
        windows = await async_get_propagation_windows(self.hass)
        changes = await async_get_unconfirmed_changes(self.hass)
        store = await async_get_store(self.hass)

        thread_dataset_channel = None
        thread_dataset_xpan = None
        thread_dataset_tlv = await async_get_preferred_dataset(self.hass)
        if thread_dataset_tlv:
            dataset = tlv_parser.parse_tlv(thread_dataset_tlv)
            if channel := dataset.get(MeshcopTLVType.CHANNEL):
                thread_dataset_channel = cast(tlv_parser.Channel, channel).channel
            if xpan := dataset.get(MeshcopTLVType.EXTPANID):
                thread_dataset_xpan = str(xpan).lower()

        if thread_dataset_tlv is not None and (
            not allowed_channel or allowed_channel == thread_dataset_channel
        ):
            # Until its window closes, the mesh is leaving the stored dataset,
            # and until the store follows the change it may be the old one.
            if thread_dataset_xpan and (
                (remaining := windows.pending_seconds_left(thread_dataset_xpan))
                or changes.is_unconfirmed(thread_dataset_xpan, store)
            ):
                raise DatasetPropagating(remaining, thread_dataset_xpan)
            # A write may land though its request fails.
            sent.append(thread_dataset_tlv)
            await api.set_active_dataset_tlvs(bytes.fromhex(thread_dataset_tlv))
            return thread_dataset_tlv
        _LOGGER.debug(
            "not importing TLV with channel %s for %s",
            thread_dataset_channel,
            otbr_url,
        )
        pan_id = generate_random_pan_id()
        await api.create_active_dataset(
            python_otbr_api.ActiveDataSet(
                channel=allowed_channel or DEFAULT_CHANNEL,
                network_name=compose_default_network_name(pan_id),
                pan_id=pan_id,
            )
        )
        return None

    async def _is_border_agent_id_configured(self, border_agent_id: bytes) -> bool:
        """Return True if another config entry's OTBR has the same border agent id."""
        config_entry: OTBRConfigEntry
        for config_entry in self.hass.config_entries.async_loaded_entries(DOMAIN):
            if config_entry.entry_id == self.context.get("entry_id"):
                continue
            data = config_entry.runtime_data
            try:
                other_border_agent_id = await data.get_border_agent_id()
            except HomeAssistantError:
                _LOGGER.debug(
                    "Could not read border agent id from %s", data.url, exc_info=True
                )
                continue
            _LOGGER.debug(
                "border agent id for existing url %s: %s",
                data.url,
                other_border_agent_id.hex(),
            )
            if border_agent_id == other_border_agent_id:
                return True
        return False

    async def _connect_and_configure_router(self, otbr_url: str) -> bytes:
        """Connect to the router and configure it if needed.

        Will raise if the router's border agent id is in use by another config entry.
        Returns the router's border agent id.
        """
        api = python_otbr_api.OTBR(
            otbr_url, async_get_clientsession(self.hass), API_TIMEOUT
        )
        border_agent_id = await api.get_border_agent_id()
        _LOGGER.debug("border agent id for url %s: %s", otbr_url, border_agent_id.hex())

        if self.source == SOURCE_RECONFIGURE:
            await self.async_set_unique_id(border_agent_id.hex())
            self._abort_if_unique_id_mismatch()

        if await self._is_border_agent_id_configured(border_agent_id):
            raise AlreadyConfigured

        await self._set_dataset(api, otbr_url, border_agent_id)

        return border_agent_id

    @override
    async def async_step_user(
        self, user_input: dict[str, str] | None = None
    ) -> ConfigFlowResult:
        """Set up by user."""
        errors = {}
        placeholders: dict[str, str] = {}

        if user_input is not None:
            url = user_input[CONF_URL].rstrip("/")
            try:
                border_agent_id = await self._connect_and_configure_router(url)
            except AlreadyConfigured:
                errors["base"] = "already_configured"
            except DatasetPropagating as err:
                errors["base"] = err.error
                placeholders["remaining"] = str(err.remaining)
            except (
                python_otbr_api.OTBRError,
                aiohttp.ClientError,
                TimeoutError,
            ) as exc:
                _LOGGER.debug("Failed to communicate with OTBR@%s: %s", url, exc)
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(border_agent_id.hex())
                return self.async_create_entry(
                    title="OpenThread Border Router",
                    data={CONF_URL: url},
                )

        data_schema = probatio.Schema({CONF_URL: str})
        return self.async_show_form(
            step_id="user",
            data_schema=data_schema,
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, str] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of the OTBR URL."""
        errors = {}
        placeholders: dict[str, str] = {}
        entry = self._get_reconfigure_entry()

        if entry.source == SOURCE_HASSIO:
            return self.async_abort(reason="addon_managed")

        if user_input is not None:
            url = user_input[CONF_URL].rstrip("/")
            try:
                await self._connect_and_configure_router(url)
            except AlreadyConfigured:
                errors["base"] = "already_configured"
            except DatasetPropagating as err:
                errors["base"] = err.error
                placeholders["remaining"] = str(err.remaining)
            except (
                python_otbr_api.OTBRError,
                aiohttp.ClientError,
                TimeoutError,
            ) as exc:
                _LOGGER.debug("Failed to communicate with OTBR@%s: %s", url, exc)
                errors["base"] = "cannot_connect"
            else:
                # The update listener is only registered after a successful setup
                if entry.update_listeners:
                    return self.async_update_and_abort(
                        entry, data_updates={CONF_URL: url}
                    )
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_URL: url}
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema({CONF_URL: str}), user_input or entry.data
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    @callback
    def _async_find_legacy_entry_by_host(self, host: str) -> OTBRConfigEntry | None:
        """Return an entry created by the first version of the integration.

        Those entries have no unique id, they can only be matched by host.
        This can be removed in HA Core 2027.3.
        """
        for entry in self._async_current_entries():
            if (
                entry.source == SOURCE_HASSIO
                and entry.unique_id is None
                and yarl.URL(entry.data["url"]).host == host
            ):
                return entry
        return None

    @override
    async def async_step_hassio(
        self, discovery_info: HassioServiceInfo
    ) -> ConfigFlowResult:
        """Handle hassio discovery."""
        config = discovery_info.config
        url = f"http://{config['host']}:{config['port']}"
        config_entry_data = {"url": url}

        matching_entry = self.hass.config_entries.async_entry_for_domain_unique_id(
            DOMAIN, discovery_info.uuid
        )
        if matching_entry is None:
            # Entries created by the first version of the integration have no unique
            # id and can only be matched to this discovery by host
            # This fallback can be removed in HA Core 2027.3
            matching_entry = self._async_find_legacy_entry_by_host(config["host"])

        if matching_entry is not None:
            # Update the URL in case the add-on moved, and set the unique id of
            # entries created by the first version
            # Remove the unique_id update in HA Core 2027.3
            updated = self.hass.config_entries.async_update_entry(
                matching_entry,
                data=config_entry_data,
                unique_id=discovery_info.uuid,
            )
            if matching_entry.state is ConfigEntryState.SETUP_RETRY:
                # The discovery means the add-on is back, don't wait for the
                # setup retry backoff to expire
                self.hass.config_entries.async_schedule_reload(matching_entry.entry_id)
            elif not updated and matching_entry.state is ConfigEntryState.LOADED:
                # Reload the entry since OTBR has restarted, an entry which was
                # updated is reloaded by its update listener
                await self.hass.config_entries.async_reload(matching_entry.entry_id)

            return self.async_abort(reason="already_configured")

        # A rediscovery, the app moved meanwhile, gives a flow held back for it
        # the new address, and is aborted as in progress.
        self.hass.data.setdefault(HASSIO_DISCOVERY_KEY, {})[discovery_info.uuid] = (
            discovery_info
        )
        # Set before a form is shown, so the flow can be ignored.
        await self.async_set_unique_id(discovery_info.uuid)
        return await self._async_configure_hassio_router(discovery_info)

    async def async_step_hassio_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Set up a discovered router held back by a propagating change.

        Opening the flow shows the time the change has left; the router is
        configured once confirmed, at the app's latest address.
        """
        if TYPE_CHECKING:
            assert self._hassio_discovery is not None
        if user_input is None:
            windows = await async_get_propagation_windows(self.hass)
            changes = await async_get_unconfirmed_changes(self.hass)
            remaining = windows.pending_seconds_left(self._held_for)
            error = None
            if remaining:
                error = "dataset_propagating"
            elif changes.is_unconfirmed(
                self._held_for, await async_get_store(self.hass)
            ):
                error = "dataset_unconfirmed"
            return self.async_show_form(
                step_id="hassio_confirm",
                errors={"base": error} if error else None,
                description_placeholders={"remaining": str(remaining)},
            )
        uuid = self._hassio_discovery.uuid
        return await self._async_configure_hassio_router(
            self.hass.data.get(HASSIO_DISCOVERY_KEY, {}).get(
                uuid, self._hassio_discovery
            )
        )

    async def _async_configure_hassio_router(
        self, discovery_info: HassioServiceInfo
    ) -> ConfigFlowResult:
        """Configure the app's router and create its entry."""
        config = discovery_info.config
        url = f"http://{config['host']}:{config['port']}"
        try:
            await self._connect_and_configure_router(url)
        except AlreadyConfigured:
            return self.async_abort(reason="already_configured")
        except DatasetPropagating as err:
            # Kept as a discovered flow, to be confirmed once the change is through.
            self._hassio_discovery = discovery_info
            self._held_for = err.extended_pan_id
            return self.async_show_form(
                step_id="hassio_confirm",
                errors={"base": err.error},
                description_placeholders={"remaining": str(err.remaining)},
            )
        except (
            python_otbr_api.OTBRError,
            aiohttp.ClientError,
            TimeoutError,
        ) as exc:
            _LOGGER.warning("Failed to communicate with OTBR@%s: %s", url, exc)
            return self.async_abort(reason="unknown")

        return self.async_create_entry(
            title=await _title(self.hass, discovery_info),
            data={"url": url},
        )
