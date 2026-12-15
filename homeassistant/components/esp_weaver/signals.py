"""Dispatcher signals the integration uses to talk to itself.

Over ``homeassistant.helpers.dispatcher``, not the event bus: a report every
poll and a binding per entity are neither JSON nor anything the recorder should
keep. Every signal is scoped to one node. The device layer reports to an
:class:`aioespweaver.host.IotHost`; :mod:`.host` turns that into these signals.
A node's connection is not among them: the coordinator listens to it on the
device API (``ESPWeaverApi.on_connection``).
"""

from .const import DOMAIN


def signal_binding_discovered(node_id: str) -> str:
    """Return the signal sent as ``(binding, initial_report)`` for one node.

    The resolved EntityBinding and the device instance's current report, so
    the entity starts with known values.
    """
    return f"{DOMAIN}_binding_discovered_{node_id}"


def signal_binding_removed(node_id: str) -> str:
    """Return the signal sent as ``(platform, key)`` for one node.

    For an entity the node has stopped describing.
    """
    return f"{DOMAIN}_binding_removed_{node_id}"


def signal_params_update(node_id: str) -> str:
    """Return the signal sent as ``(params,)`` for one node.

    A node's report exactly as it arrived, keyed by device instance name. Every
    entity picks out the parameters its own binding names.
    """
    return f"{DOMAIN}_params_update_{node_id}"
