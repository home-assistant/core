"""Constants used by the izone component."""

from collections.abc import Mapping
from datetime import timedelta

from pizone import ControllerEndpoint, VerifyFailure

from homeassistant.helpers.dispatcher import SignalType

DOMAIN = "izone"

TIMEOUT_DISCOVERY = 5
DISCOVERY_IDLE_SECONDS = 4 * TIMEOUT_DISCOVERY
# Match legacy pizone DISCOVERY_SLEEP (~5 min) for new-device hunt cadence.
DISCOVERY_SCAN_INTERVAL = timedelta(minutes=5)

SIGNAL_AUTOMATIC_HOST_UPDATE = SignalType[
    str, Mapping[str, object], Mapping[str, object]
]("izone_automatic_host_update")

SIGNAL_EXPLICIT_HOST_SAVE = SignalType[str]("izone_explicit_host_save")

SIGNAL_LEGACY_ENTRY_BOUND = SignalType[str, Mapping[str, object], Mapping[str, object]](
    "izone_legacy_entry_bound"
)

SIGNAL_ENDPOINT_DISCOVERED = SignalType[ControllerEndpoint]("izone_endpoint_discovered")

VERIFY_FAILURE_KEYS = {
    VerifyFailure.UNRESOLVED: "host_unresolved",
    VerifyFailure.NO_REPLY: "cannot_connect",
    VerifyFailure.UNREADABLE: "unreadable_reply",
    VerifyFailure.OTHER_UID: "other_controller",
}
