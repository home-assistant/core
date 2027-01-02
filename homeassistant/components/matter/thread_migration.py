"""Move commissioned Thread devices onto another Thread network.

A Thread device keeps its network in the Network Commissioning cluster, so it
moves without leaving the fabric: stage the new dataset under an armed
fail-safe, connect, and complete. A device that cannot reach the new network
returns to its previous one when the fail-safe expires.
"""

import asyncio
from base64 import b64decode
from collections.abc import Callable, Coroutine
from contextlib import suppress
from functools import partial
from typing import TYPE_CHECKING, Any

from chip.clusters import Objects as clusters
from matter_server.client.exceptions import MatterClientException
from matter_server.common.errors import MatterError
from matter_server.common.helpers.util import create_attribute_path

from homeassistant.components.thread import (
    async_check_network_not_changing,
    async_get_network_dataset,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN, LOGGER
from .thread_border_router import get_border_router_endpoints

if TYPE_CHECKING:
    from matter_server.client import MatterClient
    from matter_server.client.models.node import MatterEndpoint, MatterNode

    from .helpers import MatterConfigEntry

# Set while a migration runs; the event has it stop after the device under way
MIGRATION: HassKey[asyncio.Event] = HassKey(f"{DOMAIN}_thread_migration")

# The longest the spec allows: a sleepy device can take minutes to attach, to be
# found again and to complete
FAIL_SAFE_EXPIRY = 900  # seconds
# Counted from arming, and over before the fail-safe is, so a move reported as
# failed was not completed. Shrinks along with the fail-safe
COMPLETE_DEADLINE = 840  # seconds
COMPLETE_RETRY_DELAY = 15  # seconds

MIGRATED = "migrated"
ALREADY_ON_NETWORK = "already_on_network"

_THREAD_FEATURE = clusters.NetworkCommissioning.Bitmaps.Feature.kThreadNetworkInterface
_STATUS = clusters.NetworkCommissioning.Enums.NetworkCommissioningStatusEnum
_NO_FAIL_SAFE = clusters.GeneralCommissioning.Enums.CommissioningErrorEnum.kNoFailSafe
_ROLE = clusters.ThreadNetworkDiagnostics.Enums.RoutingRoleEnum

# End devices depend on routers of the network they leave, so they go first;
# the leader goes last.
_MIGRATION_ORDER: dict[int, int] = {
    _ROLE.kSleepyEndDevice: 0,
    _ROLE.kEndDevice: 0,
    _ROLE.kReed: 1,
    _ROLE.kRouter: 2,
    _ROLE.kLeader: 3,
}

_EXTENDED_PAN_ID_PATH = create_attribute_path(
    0,
    clusters.ThreadNetworkDiagnostics.id,
    clusters.ThreadNetworkDiagnostics.Attributes.ExtendedPanId.attribute_id,
)
_NETWORKS_PATH = create_attribute_path(
    0,
    clusters.NetworkCommissioning.id,
    clusters.NetworkCommissioning.Attributes.Networks.attribute_id,
)
_BREADCRUMB_PATH = create_attribute_path(
    0,
    clusters.GeneralCommissioning.id,
    clusters.GeneralCommissioning.Attributes.Breadcrumb.attribute_id,
)


def get_thread_network_endpoint(node: MatterNode) -> MatterEndpoint | None:
    """Return the root endpoint of a device which can be moved to another network."""
    endpoint = node.endpoints.get(0)
    if (
        endpoint is None
        or not endpoint.has_cluster(clusters.NetworkCommissioning)
        # A border router is the network, not a device on it
        or get_border_router_endpoints(node)
    ):
        return None
    feature_map = endpoint.get_attribute_value(
        None, clusters.NetworkCommissioning.Attributes.FeatureMap
    )
    if not isinstance(feature_map, int) or not feature_map & _THREAD_FEATURE:
        return None
    return endpoint


def _network_id(value: Any) -> bytes | None:
    """Return an extended PAN ID as a network ID; None when absent, null or out of range."""
    if not isinstance(value, int) or not 0 <= value < 1 << 64:
        return None
    return value.to_bytes(8, "big")


def _networks(value: Any) -> list[tuple[bytes, bool]]:
    """Return a Networks attribute as read, as (network ID, connected) pairs."""
    pairs: list[tuple[bytes, bool]] = []
    for item in value if isinstance(value, list) else []:
        with suppress(KeyError, TypeError, ValueError):
            network = b64decode(item["0"], validate=True)
            if len(network) == 8:
                pairs.append((network, item.get("1") is True))
    return pairs


def _network_of(diagnostics: Any, networks: Any, *, attached: bool) -> bytes | None:
    """Return the network a device is on, by the diagnostics and networks read from it.

    A network shown connected is the one, whatever the diagnostics, which can
    lag, still name. The diagnostics name the network a device holds while it
    is detached too: with `attached`, networks that do not show it connected
    outweigh them, none at all included. Without `attached`, a device that
    holds a single network counts as on it; that is the entry to remove before
    staging another, and it outweighs the diagnostics.
    """
    pairs = _networks(networks)
    if connected := [network for network, is_connected in pairs if is_connected]:
        return connected[0]
    if not attached and len(pairs) == 1:
        return pairs[0][0]
    if (network := _network_id(diagnostics)) is not None:
        if attached and isinstance(networks, list) and (network, True) not in pairs:
            return None
        return network
    return None


def _fail_safe_window(node: MatterNode) -> tuple[int, float]:
    """Return the fail-safe to arm and the time to complete within, from arming.

    A device ends a fail-safe at its maximum cumulative fail-safe time,
    whatever was asked for.
    """
    info = node.get_attribute_value(
        0, None, clusters.GeneralCommissioning.Attributes.BasicCommissioningInfo
    )
    limit = getattr(info, "maxCumulativeFailsafeSeconds", None)
    expiry = FAIL_SAFE_EXPIRY
    if isinstance(limit, int) and 0 < limit < expiry:
        expiry = limit
    return expiry, COMPLETE_DEADLINE * expiry / FAIL_SAFE_EXPIRY


def get_migration_order(endpoint: MatterEndpoint) -> int:
    """Return when to move the device among others: end devices first.

    A device whose role is unknown goes between the end devices and the
    routers: before the routers it may depend on, after the end devices that
    may depend on it.
    """
    role = endpoint.get_attribute_value(
        None, clusters.ThreadNetworkDiagnostics.Attributes.RoutingRole
    )
    return _MIGRATION_ORDER.get(role, 1)


def _migration_failed(detail: str) -> HomeAssistantError:
    """Return the failure of a move; its detail goes to the log."""
    LOGGER.debug("Moving a device failed: %s", detail)
    return HomeAssistantError(
        translation_domain=DOMAIN, translation_key="thread_migration_failed"
    )


def _check_network_response(response: Any, command: str, *accepted: int) -> None:
    """Raise when a Network Commissioning command reports failure.

    The status is in the response, so a failed step reads as success
    otherwise.
    """
    status = response.get("networkingStatus") if isinstance(response, dict) else None
    if status is not None and status not in (_STATUS.kSuccess, *accepted):
        detail = f"{command} returned status {status} {response.get('debugText') or ''}"
        raise _migration_failed(detail.strip())


def _check_commissioning_response(response: Any, command: str) -> None:
    """Raise when a fail-safe command reports an error, which is in the response."""
    if isinstance(response, dict) and (code := response.get("errorCode")):
        raise _migration_failed(
            f"{command} returned error {code} {response.get('debugText') or ''}".strip()
        )


async def _async_read_networks(
    matter_client: MatterClient, endpoint: MatterEndpoint, *, first: bool = False
) -> tuple[Any, Any] | None:
    """Read the network attributes from the device; None when it does not answer.

    The first read of a move refuses a device in a fail-safe transaction,
    one from before a restart too: its breadcrumb stays set until the
    transaction completes or rolls back.
    """
    paths = [_NETWORKS_PATH]
    if endpoint.has_cluster(clusters.ThreadNetworkDiagnostics):
        paths.insert(0, _EXTENDED_PAN_ID_PATH)
    if first:
        paths.append(_BREADCRUMB_PATH)
    try:
        values = await matter_client.read_attribute(endpoint.node.node_id, paths)
    except MatterError, MatterClientException:
        return None
    if first and values.get(_BREADCRUMB_PATH):
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="node_reconfiguring"
        )
    return values.get(_EXTENDED_PAN_ID_PATH), values.get(_NETWORKS_PATH)


async def _async_run[_R](
    hass: HomeAssistant,
    entry: MatterConfigEntry,
    migrate: Callable[[], Coroutine[Any, Any, _R]],
) -> _R:
    """Run a migration until it is done or the config entry is unloaded.

    One at a time: another one could take a router ahead of the devices which
    depend on it. If the caller is cancelled, the device under way is finished.
    """
    if MIGRATION in hass.data:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="thread_migration_running"
        )
    stopped = hass.data[MIGRATION] = asyncio.Event()

    async def async_run() -> _R:
        try:
            return await migrate()
        finally:
            del hass.data[MIGRATION]

    task = entry.async_create_background_task(
        hass, async_run(), "matter thread migration"
    )
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if not task.cancelled():
            stopped.set()
            raise
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="matter_unloaded"
        ) from None


async def async_migrate_device(
    hass: HomeAssistant,
    entry: MatterConfigEntry,
    endpoint: MatterEndpoint,
    extended_pan_id: str,
) -> str:
    """Move a Thread device to a stored network."""
    target = bytes.fromhex(extended_pan_id)
    matter_client = entry.runtime_data.adapter.matter_client
    return await _async_run(
        hass, entry, partial(_async_migrate, hass, matter_client, endpoint, target)
    )


async def async_migrate_fleet(
    hass: HomeAssistant, entry: MatterConfigEntry, extended_pan_id: str
) -> dict[str, list[dict[str, Any]]]:
    """Move all Thread devices to a stored network, and report on each."""
    target = bytes.fromhex(extended_pan_id)
    matter_client = entry.runtime_data.adapter.matter_client
    return await _async_run(
        hass, entry, partial(_async_migrate_fleet, hass, matter_client, target)
    )


async def _async_migrate_fleet(
    hass: HomeAssistant, matter_client: MatterClient, target: bytes
) -> dict[str, list[dict[str, Any]]]:
    """Move the Thread devices one at a time, end devices first.

    Once a device fails to move, the routers it may depend on are held back:
    those of a later tier, and after a router the rest of its own. An offline
    device holds nothing back.
    """
    report: dict[str, list[dict[str, Any]]] = {
        "migrated": [],
        "skipped": [],
        "failed": [],
        "held_back": [],
    }
    queue: list[tuple[int, int, MatterEndpoint]] = []
    for node in matter_client.get_nodes():
        if (endpoint := get_thread_network_endpoint(node)) is None:
            continue
        if node.available:
            queue.append((get_migration_order(endpoint), node.node_id, endpoint))
        else:
            report["failed"].append(
                {"name": node.name, "node_id": node.node_id, "reason": "offline"}
            )

    failed_order: int | None = None
    for order, node_id, endpoint in sorted(queue, key=lambda item: item[:2]):
        if hass.data[MIGRATION].is_set():
            break
        device = {"name": endpoint.node.name, "node_id": node_id}
        if failed_order is not None and (
            order > failed_order or order == failed_order > 0
        ):
            moved = await _async_is_on_network(matter_client, endpoint, target)
            report["skipped" if moved else "held_back"].append(device)
            continue
        try:
            result = await _async_migrate(hass, matter_client, endpoint, target)
        except HomeAssistantError as err:
            LOGGER.debug("Could not move node %s: %s", node_id, err)
            report["failed"].append(device | {"reason": err.translation_key})
            if failed_order is None:
                failed_order = order
        else:
            report["migrated" if result == MIGRATED else "skipped"].append(device)
    return report


async def _async_is_on_network(
    matter_client: MatterClient, endpoint: MatterEndpoint, network_id: bytes
) -> bool:
    """Return whether the device says it is attached to a network."""
    if (live := await _async_read_networks(matter_client, endpoint)) is None:
        return False
    return _network_of(*live, attached=True) == network_id


async def _async_get_dataset(hass: HomeAssistant, network_id: bytes) -> bytes:
    """Return the stored dataset of a network, which can change during a migration."""
    if (dataset := await async_get_network_dataset(hass, network_id.hex())) is None:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="thread_migration_dataset_gone"
        )
    return bytes.fromhex(dataset)


def _check_time_left(deadline: float) -> None:
    """Raise when a switch started now could no longer be completed."""
    if asyncio.get_running_loop().time() >= deadline:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="thread_migration_not_switched"
        )


async def _within[_T](target: Coroutine[Any, Any, _T], deadline: float) -> _T | None:
    """Await until the deadline, a loop time; None when it is over."""
    try:
        async with asyncio.timeout_at(deadline):
            return await target
    except TimeoutError:
        return None


async def _async_migrate(
    hass: HomeAssistant,
    matter_client: MatterClient,
    endpoint: MatterEndpoint,
    target: bytes,
) -> str:
    """Move a device: stage the dataset under a fail-safe, connect and complete."""
    # The cache can name a network the device has left
    if (
        live := await _async_read_networks(matter_client, endpoint, first=True)
    ) is None:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="thread_network_unreadable"
        )
    if _network_of(*live, attached=True) == target:
        return ALREADY_ON_NETWORK
    previous = _network_of(*live, attached=False)
    # The device could join, or return to, a network which has switched by then
    for network_id in (target, previous):
        if network_id is not None:
            await async_check_network_not_changing(hass, network_id.hex())

    node = endpoint.node
    commissioning = clusters.GeneralCommissioning.Commands
    network = clusters.NetworkCommissioning.Commands
    loop = asyncio.get_running_loop()
    expiry, complete_within = _fail_safe_window(node)
    deadline = loop.time() + complete_within

    async def send(command: Any) -> Any:
        try:
            async with asyncio.timeout_at(deadline):
                return await matter_client.send_device_command(
                    node_id=node.node_id, endpoint_id=0, command=command
                )
        except TimeoutError as err:
            raise _migration_failed(
                f"no answer to {command.__class__.__name__}"
            ) from err
        except (MatterError, MatterClientException) as err:
            raise _migration_failed(str(err) or err.__class__.__name__) from err

    async def disarm() -> None:
        # Has the device return to its network now, not when the fail-safe expires
        with suppress(MatterError, MatterClientException, TimeoutError):
            async with asyncio.timeout(COMPLETE_RETRY_DELAY):
                await matter_client.send_device_command(
                    node_id=node.node_id,
                    endpoint_id=0,
                    command=commissioning.ArmFailSafe(expiryLengthSeconds=0),
                )

    _check_commissioning_response(
        await send(commissioning.ArmFailSafe(expiryLengthSeconds=expiry, breadcrumb=1)),
        "ArmFailSafe",
    )
    try:
        if previous not in (None, target):
            # A device takes no second network
            _check_network_response(
                await send(network.RemoveNetwork(networkID=previous, breadcrumb=2)),
                "RemoveNetwork",
                _STATUS.kNetworkIDNotFound,
            )
        _check_network_response(
            await send(
                network.AddOrUpdateThreadNetwork(
                    operationalDataset=await _async_get_dataset(hass, target),
                    breadcrumb=3,
                )
            ),
            "AddOrUpdateThreadNetwork",
        )
        _check_time_left(deadline)
        try:
            response = await send(
                network.ConnectNetwork(networkID=target, breadcrumb=4)
            )
        except HomeAssistantError:
            # The device detaches as it acts on this, so the answer may be lost
            LOGGER.debug("No answer to ConnectNetwork from node %s", node.node_id)
        else:
            _check_network_response(response, "ConnectNetwork")
    except HomeAssistantError:
        await disarm()
        raise

    # Completed only once the device answers from the new network
    unanswered = False
    current: bytes | None = None
    while loop.time() < deadline:
        live = await _within(_async_read_networks(matter_client, endpoint), deadline)
        current = _network_of(*live, attached=True) if live is not None else None
        if current == target and loop.time() < deadline:
            try:
                async with asyncio.timeout_at(deadline):
                    response = await matter_client.send_device_command(
                        node_id=node.node_id,
                        endpoint_id=0,
                        command=commissioning.CommissioningComplete(),
                    )
            except MatterError, MatterClientException, TimeoutError:
                # The device may have completed with only the answer lost
                unanswered = True
            else:
                # Without a fail-safe it did
                if not (
                    unanswered
                    and isinstance(response, dict)
                    and response.get("errorCode") == _NO_FAIL_SAFE
                ):
                    _check_commissioning_response(response, "CommissioningComplete")
                return MIGRATED
        # Has the controller look up the address the device has now
        with suppress(MatterError, MatterClientException):
            await _within(matter_client.ping_node(node.node_id), deadline)
        await asyncio.sleep(max(0.0, min(COMPLETE_RETRY_DELAY, deadline - loop.time())))

    if unanswered:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="thread_migration_unconfirmed"
        )
    if current not in (None, target):
        await disarm()
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="thread_migration_not_switched"
        )
    raise HomeAssistantError(
        translation_domain=DOMAIN, translation_key="thread_migration_unreachable"
    )
