"""Repairs for MQTT."""

from collections.abc import Mapping
from datetime import datetime, timedelta
from functools import partial
from ssl import PROTOCOL_TLS_CLIENT, SSLContext, SSLError
from typing import TYPE_CHECKING, Any

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from cryptography.x509 import Certificate
import probatio

from homeassistant.components.hassio import AddonError
from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_CLIENT_ID,
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.hassio import is_hassio
from homeassistant.util import dt as dt_util

from .addon import get_addon_manager
from .const import (
    CONF_BROKER,
    CONF_CERTIFICATE_FILE,
    CONF_CLIENT_CERT_FILE,
    CONF_CLIENT_KEY_FILE,
    CONF_SOCKET,
    CONF_USE_UNIX_SOCKET,
    DEFAULT_PORT,
    DOMAIN,
    ISSUE_UNIX_SOCKET_UNAVAILABLE,
)
from .util import async_hassio_socket_available, load_certificate_file

URL_MQTT_BROKER_CONFIGURATION = (
    "https://www.home-assistant.io/integrations/mqtt/#broker-configuration"
)

CERTIFICATE_CHECK_INTERVAL = timedelta(days=1)
CERTIFICATE_EXPIRY_WARNING = timedelta(days=30)
ISSUE_UNIX_SOCKET_AVAILABLE = "unix_socket_available"
ISSUE_CLIENT_CERTIFICATE_EXPIRED = "client_certificate_expired"
ISSUE_CLIENT_CERTIFICATE_RENEWED = "client_certificate_renewed"
# One issue per problem, so ignoring one problem does not hide another
CLIENT_CERTIFICATE_ISSUES = (
    "client_certificate_expiring",
    "client_certificate_file_expiring",
    ISSUE_CLIENT_CERTIFICATE_EXPIRED,
    ISSUE_CLIENT_CERTIFICATE_RENEWED,
    "client_certificate_file_invalid",
    "client_key_file_invalid",
    "client_certificate_key_mismatch",
    "ca_certificate_file_invalid",
)


class MQTTDeviceEntryMigration(RepairsFlow):
    """Handler to remove subentry for migrated MQTT device."""

    def __init__(self, entry_id: str, subentry_id: str, name: str) -> None:
        """Initialize the flow."""
        self.entry_id = entry_id
        self.subentry_id = subentry_id
        self.name = name

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of a fix flow."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the confirm step of a fix flow."""
        if user_input is not None:
            device_registry = dr.async_get(self.hass)
            subentry_device = device_registry.async_get_device_by_identifier(
                (DOMAIN, self.subentry_id), self.entry_id
            )
            entry = self.hass.config_entries.async_get_entry(self.entry_id)
            if TYPE_CHECKING:
                assert entry is not None
                assert subentry_device is not None
            self.hass.config_entries.async_remove_subentry(entry, self.subentry_id)
            return self.async_create_entry(data={})

        return self.async_show_form(
            step_id="confirm",
            data_schema=probatio.Schema({}),
            description_placeholders={"name": self.name},
        )


class MQTTClientCertificateReload(RepairsFlow):
    """Handler to reload MQTT to load a renewed client certificate."""

    def __init__(self, entry_id: str, placeholders: dict[str, str]) -> None:
        """Initialize the flow."""
        self.entry_id = entry_id
        self.placeholders = placeholders

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of a fix flow."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the confirm step of a fix flow."""
        if user_input is not None:
            self.hass.config_entries.async_schedule_reload(self.entry_id)
            return self.async_create_entry(data={})

        return self.async_show_form(
            step_id="confirm",
            data_schema=probatio.Schema({}),
            description_placeholders=self.placeholders,
        )


class MQTTUnixSocketUnavailable(RepairsFlow):
    """Handler to switch the MQTT connection back to the network."""

    def __init__(self, entry_id: str, broker: str) -> None:
        """Initialize the flow."""
        self.entry_id = entry_id
        self.broker = broker

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of a fix flow."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the confirm step of a fix flow."""
        if user_input is not None:
            try:
                discovery = await get_addon_manager(
                    self.hass
                ).async_get_addon_discovery_info()
            except AddonError:
                return self.async_abort(reason="discovery_unavailable")
            if discovery[CONF_HOST] != self.broker or not (
                discovery.get(CONF_USERNAME) and discovery.get(CONF_PASSWORD)
            ):
                return self.async_abort(reason="discovery_unavailable")
            entry = self.hass.config_entries.async_get_entry(self.entry_id)
            if entry is None or entry.data.get(CONF_BROKER) != self.broker:
                return self.async_abort(reason="entry_changed")
            self.hass.config_entries.async_update_entry(
                entry,
                data=entry.data
                | {
                    CONF_BROKER: discovery[CONF_HOST],
                    CONF_PORT: discovery[CONF_PORT],
                    CONF_USERNAME: discovery[CONF_USERNAME],
                    CONF_PASSWORD: discovery[CONF_PASSWORD],
                    CONF_USE_UNIX_SOCKET: False,
                },
            )
            return self.async_create_entry(data={})

        return self.async_show_form(
            step_id="confirm",
            data_schema=probatio.Schema({}),
            description_placeholders={"broker": self.broker},
        )


class MQTTUnixSocketAvailable(RepairsFlow):
    """Handler to switch the MQTT connection to the unix socket of the app."""

    def __init__(self, entry_id: str, broker: str) -> None:
        """Initialize the flow."""
        self.entry_id = entry_id
        self.broker = broker

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of a fix flow."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the confirm step of a fix flow."""
        if user_input is not None:
            try:
                discovery = await get_addon_manager(
                    self.hass
                ).async_get_addon_discovery_info()
            except AddonError:
                return self.async_abort(reason="discovery_unavailable")
            if discovery[CONF_HOST] != self.broker or not (
                await async_hassio_socket_available(self.hass, discovery)
            ):
                return self.async_abort(reason="socket_unavailable")
            entry = self.hass.config_entries.async_get_entry(self.entry_id)
            if entry is None or entry.data.get(CONF_BROKER) != self.broker:
                return self.async_abort(reason="entry_changed")
            entry_data = dict(entry.data)
            socket_data = entry_data | {
                CONF_SOCKET: discovery[CONF_SOCKET],
                CONF_USE_UNIX_SOCKET: True,
            }
            from .client import try_connection  # noqa: PLC0415

            probe_data = {k: v for k, v in socket_data.items() if k != CONF_CLIENT_ID}
            try:
                can_connect = await self.hass.async_add_executor_job(
                    try_connection, probe_data
                )
            except OSError:
                can_connect = False
            if not can_connect:
                return self.async_abort(reason="cannot_connect")
            if (
                entry := self.hass.config_entries.async_get_entry(self.entry_id)
            ) is None or dict(entry.data) != entry_data:
                return self.async_abort(reason="entry_changed")
            self.hass.config_entries.async_update_entry(entry, data=socket_data)
            return self.async_create_entry(data={})

        return self.async_show_form(
            step_id="confirm",
            data_schema=probatio.Schema({}),
            description_placeholders={"broker": self.broker},
        )


async def async_get_app_discovery(
    hass: HomeAssistant, entry: ConfigEntry
) -> Mapping[str, Any] | None:
    """Return the Mosquitto app discovery if the entry connects to the app broker."""
    if not is_hassio(hass):
        return None
    try:
        discovery = await get_addon_manager(hass).async_get_addon_discovery_info()
    except AddonError:
        return None
    if discovery[CONF_HOST] != (entry.data | entry.options)[CONF_BROKER]:
        return None
    return discovery


@callback
def async_create_unix_socket_unavailable_issue(
    hass: HomeAssistant, entry: ConfigEntry, discovery: Mapping[str, Any]
) -> None:
    """Create an issue to make the network connection permanent after a fallback."""
    if (
        CONF_SOCKET not in discovery
        and discovery.get(CONF_USERNAME)
        and discovery.get(CONF_PASSWORD)
    ):
        ir.async_create_issue(
            hass,
            DOMAIN,
            ISSUE_UNIX_SOCKET_UNAVAILABLE,
            config_entry_id=entry.entry_id,
            is_fixable=True,
            severity=ir.IssueSeverity.ERROR,
            data={"entry_id": entry.entry_id, CONF_HOST: discovery[CONF_HOST]},
            translation_key=ISSUE_UNIX_SOCKET_UNAVAILABLE,
            translation_placeholders={"broker": discovery[CONF_HOST]},
        )


async def async_check_unix_socket_available(
    hass: HomeAssistant, entry: ConfigEntry
) -> None:
    """Create an issue if the Mosquitto app offers a unix socket the entry does not use."""
    conf = entry.data | entry.options
    if not (
        is_hassio(hass) and CONF_BROKER in conf and not conf.get(CONF_USE_UNIX_SOCKET)
    ):
        ir.async_delete_issue(hass, DOMAIN, ISSUE_UNIX_SOCKET_AVAILABLE)
        return
    try:
        discovery = await get_addon_manager(hass).async_get_addon_discovery_info()
    except AddonError:
        return
    if (
        discovery[CONF_HOST] == conf[CONF_BROKER]
        and discovery[CONF_PORT] == conf.get(CONF_PORT, DEFAULT_PORT)
        and discovery.get(CONF_USERNAME) == conf.get(CONF_USERNAME)
        and await async_hassio_socket_available(hass, discovery)
    ):
        ir.async_create_issue(
            hass,
            DOMAIN,
            ISSUE_UNIX_SOCKET_AVAILABLE,
            config_entry_id=entry.entry_id,
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            data={"entry_id": entry.entry_id, CONF_HOST: discovery[CONF_HOST]},
            translation_key=ISSUE_UNIX_SOCKET_AVAILABLE,
            translation_placeholders={"broker": discovery[CONF_HOST]},
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, ISSUE_UNIX_SOCKET_AVAILABLE)


@callback
def _async_delete_client_certificate_issues(
    hass: HomeAssistant, keep: str | None = None
) -> None:
    """Delete the client certificate issues, except the issue to keep."""
    for issue_id in CLIENT_CERTIFICATE_ISSUES:
        if issue_id != keep:
            ir.async_delete_issue(hass, DOMAIN, issue_id)


async def async_setup_client_certificate_check(
    hass: HomeAssistant,
    entry: ConfigEntry,
    config: dict[str, Any],
    loaded_certificate: Certificate | None,
) -> None:
    """Check the expiry of the loaded client certificate on setup and daily."""
    if loaded_certificate is None:
        _async_delete_client_certificate_issues(hass)
        return
    loaded_expiry = loaded_certificate.not_valid_after_utc
    # Short-lived certificates are renewed in the last third of their validity
    expiry_warning = min(
        CERTIFICATE_EXPIRY_WARNING,
        (loaded_expiry - loaded_certificate.not_valid_before_utc) / 3,
    )
    client_cert_file: str | None = config.get(CONF_CLIENT_CERT_FILE)

    def _check_installed_certificate() -> Certificate | tuple[str, dict[str, str]]:
        """Check the installed certificate files.

        Returns the installed client certificate,
        or the translation key and placeholders of the problem found.
        """
        if TYPE_CHECKING:
            assert client_cert_file is not None
        if (installed_certificate := load_certificate_file(client_cert_file)) is None:
            return "client_certificate_file_invalid", {}
        client_key_file: str = config[CONF_CLIENT_KEY_FILE]
        try:
            with open(client_key_file, "rb") as file:
                load_pem_private_key(file.read(), password=None)
        except OSError, TypeError, ValueError, UnsupportedAlgorithm:
            return "client_key_file_invalid", {"client_key_file": client_key_file}
        context = SSLContext(PROTOCOL_TLS_CLIENT)
        try:
            context.load_cert_chain(client_cert_file, client_key_file)
        except SSLError:
            return "client_certificate_key_mismatch", {
                "client_key_file": client_key_file
            }
        except OSError:
            # The files were replaced after they were read
            return "client_certificate_file_invalid", {}
        if ca_cert_file := config.get(CONF_CERTIFICATE_FILE):
            try:
                context.load_verify_locations(ca_cert_file)
            except OSError:
                return "ca_certificate_file_invalid", {"ca_cert_file": ca_cert_file}
        return installed_certificate

    async def _async_check_client_certificate(now: datetime) -> None:
        """Create or remove the client certificate issue."""
        if loaded_expiry - now > expiry_warning:
            _async_delete_client_certificate_issues(hass)
            return

        placeholders = {
            "broker": config[CONF_BROKER],
            "expiry": loaded_expiry.date().isoformat(),
        }
        expired = loaded_expiry <= now
        if not client_cert_file:
            issue_id = (
                ISSUE_CLIENT_CERTIFICATE_EXPIRED
                if expired
                else "client_certificate_expiring"
            )
        else:
            placeholders["client_cert_file"] = client_cert_file
            result = await hass.async_add_executor_job(_check_installed_certificate)
            # An expired certificate takes precedence over invalid files,
            # so an ignored file issue cannot hide it
            if (
                not isinstance(result, tuple)
                and result.not_valid_after_utc > max(loaded_expiry, now)
                and result.not_valid_before_utc <= now
            ):
                issue_id = ISSUE_CLIENT_CERTIFICATE_RENEWED
            elif expired:
                issue_id = ISSUE_CLIENT_CERTIFICATE_EXPIRED
            elif isinstance(result, tuple):
                issue_id, problem_placeholders = result
                placeholders |= problem_placeholders
            else:
                issue_id = "client_certificate_file_expiring"

        _async_delete_client_certificate_issues(hass, keep=issue_id)
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            config_entry_id=entry.entry_id,
            is_fixable=issue_id == ISSUE_CLIENT_CERTIFICATE_RENEWED,
            severity=(
                ir.IssueSeverity.ERROR
                if issue_id == ISSUE_CLIENT_CERTIFICATE_EXPIRED
                else ir.IssueSeverity.WARNING
            ),
            data={"entry_id": entry.entry_id, **placeholders},
            translation_key=issue_id,
            translation_placeholders=placeholders,
        )

    await _async_check_client_certificate(dt_util.utcnow())
    entry.async_on_unload(
        async_track_time_interval(
            hass, _async_check_client_certificate, CERTIFICATE_CHECK_INTERVAL
        )
    )
    entry.async_on_unload(partial(_async_delete_client_certificate_issues, hass))


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create flow."""
    if TYPE_CHECKING:
        assert data is not None
    if issue_id == ISSUE_CLIENT_CERTIFICATE_RENEWED:
        return MQTTClientCertificateReload(
            entry_id=str(data["entry_id"]),
            placeholders={
                key: str(data[key]) for key in ("broker", "expiry", "client_cert_file")
            },
        )
    if issue_id == ISSUE_UNIX_SOCKET_UNAVAILABLE:
        return MQTTUnixSocketUnavailable(
            entry_id=str(data["entry_id"]), broker=str(data[CONF_HOST])
        )
    if issue_id == ISSUE_UNIX_SOCKET_AVAILABLE:
        return MQTTUnixSocketAvailable(
            entry_id=str(data["entry_id"]), broker=str(data[CONF_HOST])
        )
    entry_id: str = data["entry_id"]  # type: ignore[assignment]
    subentry_id: str = data["subentry_id"]  # type: ignore[assignment]
    name: str = data["name"]  # type: ignore[assignment]
    return MQTTDeviceEntryMigration(
        entry_id=entry_id,
        subentry_id=subentry_id,
        name=name,
    )
