"""Helper methods for common tasks."""

import asyncio
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
import logging
from typing import TYPE_CHECKING, Any, Concatenate, overload

from requests.exceptions import Timeout
from soco import SoCo
import soco.config as soco_config
from soco.exceptions import SoCoException, SoCoUPnPException

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import dispatcher_send

from .const import DOMAIN, SONOS_SPEAKER_ACTIVITY, SUB_FAIL_ISSUE_ID, SUB_FAIL_URL
from .exception import SonosUpdateError

if TYPE_CHECKING:
    from .alarms import SonosAlarms
    from .entity import SonosEntity
    from .favorites import SonosFavorites
    from .household_coordinator import SonosHouseholdCoordinator
    from .media import SonosMedia
    from .speaker import SonosSpeaker

UID_PREFIX = "RINCON_"
UID_POSTFIX = "01400"

UPNP_ERROR_COMMAND_FAILED = "800"

_LOGGER = logging.getLogger(__name__)

type _SonosEntitiesType = (
    SonosSpeaker | SonosMedia | SonosEntity | SonosHouseholdCoordinator
)
type _FuncType[_T, **_P, _R] = Callable[Concatenate[_T, _P], _R]
type _ReturnFuncType[_T, **_P, _R] = Callable[Concatenate[_T, _P], _R | None]


@overload
def soco_error[_T: _SonosEntitiesType, **_P, _R](
    errorcodes: None = ...,
) -> Callable[[_FuncType[_T, _P, _R]], _FuncType[_T, _P, _R]]: ...


@overload
def soco_error[_T: _SonosEntitiesType, **_P, _R](
    errorcodes: list[str],
) -> Callable[[_FuncType[_T, _P, _R]], _ReturnFuncType[_T, _P, _R]]: ...


def soco_error[_T: _SonosEntitiesType, **_P, _R](
    errorcodes: list[str] | None = None,
) -> Callable[[_FuncType[_T, _P, _R]], _ReturnFuncType[_T, _P, _R]]:
    """Filter out specified UPnP errors and raise exceptions for service calls."""

    def decorator(funct: _FuncType[_T, _P, _R]) -> _ReturnFuncType[_T, _P, _R]:
        """Decorate functions."""

        def wrapper(self: _T, *args: _P.args, **kwargs: _P.kwargs) -> _R | None:
            """Wrap for all soco UPnP exception."""
            args_soco = next((arg for arg in args if isinstance(arg, SoCo)), None)
            try:
                result = funct(self, *args, **kwargs)
            except (OSError, SoCoException, SoCoUPnPException, Timeout) as err:
                error_code = getattr(err, "error_code", None)
                function = funct.__qualname__
                if errorcodes and error_code in errorcodes:
                    _LOGGER.debug(
                        "Error code %s ignored in call to %s", error_code, function
                    )
                    return None

                if (target := _find_target_identifier(self, args_soco)) is None:
                    raise RuntimeError("Unexpected use of soco_error") from err

                translation_key = "call_failed"
                placeholders = {
                    "target": target,
                    "error": str(err),
                }

                if error_code is not None:
                    translation_key = "upnp_call_failed"
                    placeholders["error_code"] = str(error_code)

                if str(error_code) == UPNP_ERROR_COMMAND_FAILED:
                    translation_key = "upnp_call_failed_music_service_unavailable"

                raise SonosUpdateError(
                    translation_domain=DOMAIN,
                    translation_key=translation_key,
                    translation_placeholders=placeholders,
                ) from err

            dispatch_soco = args_soco or self.soco  # type: ignore[union-attr]
            dispatcher_send(
                self.hass,
                f"{SONOS_SPEAKER_ACTIVITY}-{dispatch_soco.uid}",
                funct.__qualname__,
            )
            return result

        return wrapper

    return decorator


def _find_target_identifier(instance: Any, fallback_soco: SoCo | None) -> str | None:
    """Extract the best target identifier from the instance."""
    if entity_id := getattr(instance, "entity_id", None):
        # SonosEntity instance
        return entity_id
    if zone_name := getattr(instance, "zone_name", None):
        # SonosSpeaker instance
        return zone_name
    if speaker := getattr(instance, "speaker", None):
        # Holds a SonosSpeaker instance attribute
        return speaker.zone_name
    if soco := getattr(instance, "soco", fallback_soco):
        # Holds a SoCo instance attribute
        # Only use attributes with no I/O
        return soco._player_name or soco.ip_address  # noqa: SLF001
    return None


def hostname_to_uid(hostname: str) -> str:
    """Convert a Sonos hostname to a uid."""
    if hostname.startswith("Sonos-"):
        baseuid = hostname.removeprefix("Sonos-").replace(".local.", "")
    elif hostname.startswith("sonos"):
        baseuid = hostname.removeprefix("sonos").replace(".local.", "")
    else:
        raise ValueError(f"{hostname} is not a sonos device.")
    return f"{UID_PREFIX}{baseuid}{UID_POSTFIX}"


def sync_get_visible_zones(soco: SoCo) -> set[SoCo]:
    """Ensure I/O attributes are cached and return visible zones."""
    _ = soco.household_id
    _ = soco.uid
    return soco.visible_zones


@dataclass
class UnjoinData:
    """Class to track data necessary for unjoin coalescing."""

    speakers: list[SonosSpeaker] = field(default_factory=list)
    event: asyncio.Event = field(default_factory=asyncio.Event)
    exception: HomeAssistantError | OSError | SoCoException | None = None


@dataclass
class SonosData:
    """Storage class for platform global data."""

    discovered: OrderedDict[str, SonosSpeaker] = field(default_factory=OrderedDict)
    favorites: dict[str, SonosFavorites] = field(default_factory=dict)
    alarms: dict[str, SonosAlarms] = field(default_factory=dict)
    topology_condition: asyncio.Condition = field(default_factory=asyncio.Condition)
    hosts_heartbeat: CALLBACK_TYPE | None = None
    discovery_known: set[str] = field(default_factory=set)
    boot_counts: dict[str, int] = field(default_factory=dict)
    mdns_names: dict[str, str] = field(default_factory=dict)
    # Maps the entity unique id to the associated SonosSpeaker instance.
    unique_id_speaker_mappings: dict[str, SonosSpeaker] = field(default_factory=dict)
    unjoin_data: dict[str, UnjoinData] = field(default_factory=dict)


type SonosConfigEntry = ConfigEntry[SonosData]


@callback
def async_create_subscriptions_failed_issue(
    hass: HomeAssistant,
    config_entry: SonosConfigEntry,
    uid: str,
    speaker_name: str,
    ip_address: str,
    listener_address: str,
) -> None:
    """Create the subscription failure repair issue for a speaker."""
    translation_key = "subscriptions_failed"
    translation_placeholders = {
        "speaker_name": speaker_name,
        "device_ip": ip_address,
        "listener_address": listener_address,
        "sub_fail_url": SUB_FAIL_URL,
    }
    if advertise_ip := soco_config.EVENT_ADVERTISE_IP:
        translation_key = "subscriptions_failed_advertise"
        translation_placeholders["advertise_ip"] = advertise_ip
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"{SUB_FAIL_ISSUE_ID}_{uid}",
        config_entry_id=config_entry.entry_id,
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=translation_key,
        translation_placeholders=translation_placeholders,
    )


@callback
def async_delete_subscriptions_failed_issue(hass: HomeAssistant, uid: str) -> None:
    """Delete the subscription failure repair issue for a speaker."""
    ir.async_delete_issue(hass, DOMAIN, f"{SUB_FAIL_ISSUE_ID}_{uid}")
