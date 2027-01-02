"""Test Matter border routers as a backend of the Thread integration."""

from base64 import b64encode
from typing import Any
from unittest.mock import MagicMock

from chip.clusters import Objects as clusters
from matter_server.client.exceptions import NotConnected
from matter_server.common.errors import MatterError
from matter_server.common.models import EventType
import pytest
from pytest_homeassistant.typing import WebSocketGenerator
from python_otbr_api import tlv_parser
from python_otbr_api.tlv_parser import MeshcopTLVType

from homeassistant.components.thread import dataset_store
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from .common import setup_integration_with_node_fixture, trigger_subscription_callback

from tests.components.thread import DATASET_1, DATASET_2

pytestmark = pytest.mark.usefixtures(
    "short_border_agent_discovery_timeout", "mock_thread_discovery"
)

Management = clusters.ThreadBorderRouterManagement.Commands
Commissioning = clusters.GeneralCommissioning.Commands

BORDER_AGENT_ID = bytes(range(1, 17)).hex()
PAN_CHANGE = {"1/1106/65532": 1}
NO_NETWORK = {"1/1106/4": None, "1/53/4": None}


class BorderRouter:
    """A border router which answers as the reference implementation does."""

    def __init__(self, matter_client: MagicMock) -> None:
        """Answer the commands of the client."""
        self.active = bytes.fromhex(DATASET_1)
        self.pending = b""
        # What to answer a command type with, or to raise
        self.answers: dict[type, Any] = {}
        self.sent: list[Any] = []
        matter_client.send_device_command.side_effect = self.respond

    async def respond(
        self,
        node_id: int,
        endpoint_id: int,
        command: Any,
        timed_request_timeout_ms: int | None = None,
    ) -> Any:
        """Answer a command."""
        assert node_id == 130
        is_management = command.cluster_id == clusters.ThreadBorderRouterManagement.id
        assert endpoint_id == (1 if is_management else 0)
        assert bool(timed_request_timeout_ms) == command.must_use_timed_invoke
        if (answer := self.answers.get(type(command))) is not None:
            if isinstance(answer, Exception):
                raise answer
            return answer
        if isinstance(command, Management.GetActiveDatasetRequest):
            return {"dataset": b64encode(self.active).decode()}
        if isinstance(command, Management.GetPendingDatasetRequest):
            return {"dataset": b64encode(self.pending).decode()}
        self.sent.append(command)
        if isinstance(command, Management.SetActiveDatasetRequest):
            self.active = command.activeDataset
            return None
        if isinstance(command, Management.SetPendingDatasetRequest):
            self.pending = command.pendingDataset
            return None
        return {"errorCode": 0}


@pytest.fixture(name="border_router")
def border_router_fixture(matter_client: MagicMock) -> BorderRouter:
    """Return the border router of the fixture."""
    return BorderRouter(matter_client)


async def _setup(
    hass: HomeAssistant, matter_client: MagicMock, **attributes: Any
) -> None:
    """Set up the border router, and Thread for its commands."""
    assert await async_setup_component(hass, "thread", {})
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client, override_attributes=attributes
    )


async def _send(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, command: str, **data: Any
) -> dict[str, Any]:
    """Send a command of the Thread integration."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": f"thread/{command}"} | data)
    return await client.receive_json()


async def _change(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, command: str, **data: Any
) -> dict[str, Any]:
    """Send a command which changes the border router."""
    return await _send(
        hass, hass_ws_client, command, border_agent_id=BORDER_AGENT_ID, **data
    )


@pytest.mark.parametrize(
    ("attributes", "active", "expected"),
    [
        pytest.param(
            {},
            bytes.fromhex(DATASET_1),
            {
                "can_set_active_dataset": False,
                "can_set_pending_dataset": False,
                "channel": 15,
                "extended_pan_id": "1111111122222222",
            },
            id="no_pan_change",
        ),
        pytest.param(
            PAN_CHANGE,
            bytes.fromhex(DATASET_1),
            {
                "can_set_active_dataset": False,
                "can_set_pending_dataset": True,
                "channel": 15,
                "extended_pan_id": "1111111122222222",
            },
            id="pan_change",
        ),
        pytest.param(
            NO_NETWORK,
            b"",
            {
                "can_set_active_dataset": True,
                "can_set_pending_dataset": False,
                "channel": None,
                "extended_pan_id": None,
            },
            id="no_network",
        ),
    ],
)
async def test_list(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
    border_router: BorderRouter,
    caplog: pytest.LogCaptureFixture,
    attributes: dict[str, Any],
    active: bytes,
    expected: dict[str, Any],
) -> None:
    """Test the Thread integration lists a Matter border router."""
    border_router.active = active
    await _setup(hass, matter_client, **attributes)

    msg = await _send(hass, hass_ws_client, "list_border_routers")

    assert msg["result"]["border_routers"] == [
        {
            "border_agent_id": BORDER_AGENT_ID,
            "can_reset": False,
            "extended_address": "1122334455667788",
            "source": "matter",
        }
        | expected
    ]
    # No other endpoint is taken for a border router
    assert "Failed to read a matter border router" not in caplog.text
    # Listing a network doesn't store it
    assert not (await dataset_store.async_get_store(hass)).datasets


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(MatterError("no"), id="error"),
        pytest.param({}, id="no_dataset"),
        pytest.param({"dataset": "not base64"}, id="malformed"),
        pytest.param([], id="unexpected"),
    ],
)
async def test_dataset_not_read(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
    border_router: BorderRouter,
    caplog: pytest.LogCaptureFixture,
    answer: Any,
) -> None:
    """Test a border router which doesn't tell its dataset is not listed."""
    border_router.answers = {Management.GetActiveDatasetRequest: answer}
    await _setup(hass, matter_client)

    msg = await _send(hass, hass_ws_client, "list_border_routers")

    assert msg["result"]["border_routers"] == []
    assert "Could not read the Thread dataset of the border router" in caplog.text


@pytest.mark.usefixtures("border_router")
@pytest.mark.parametrize(
    ("attributes", "available"),
    [
        pytest.param({"1/1106/1": None}, True, id="no_border_agent_id"),
        pytest.param({}, False, id="unavailable"),
    ],
)
async def test_not_listed(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
    attributes: dict[str, Any],
    available: bool,
) -> None:
    """Test a border router which can't be addressed is not listed."""
    await _setup(hass, matter_client, **attributes)
    matter_client.get_node(130).node_data.available = available

    msg = await _send(hass, hass_ws_client, "list_border_routers")

    assert msg["result"]["border_routers"] == []


@pytest.mark.parametrize("extended_address", [None, 1 << 64])
async def test_no_extended_address(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
    border_router: BorderRouter,
    extended_address: int | None,
) -> None:
    """Test a border router doesn't have to report its extended address."""
    border_router.active = b""
    await _setup(hass, matter_client, **NO_NETWORK, **{"1/53/63": extended_address})

    msg = await _change(hass, hass_ws_client, "create_network")

    assert msg["success"]
    (entry,) = (await dataset_store.async_get_store(hass)).datasets.values()
    assert entry.preferred_extended_address is None


async def test_create_network(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
    border_router: BorderRouter,
) -> None:
    """Test a border router without a network forms one under its fail-safe."""
    border_router.active = b""
    await _setup(hass, matter_client, **NO_NETWORK)

    msg = await _change(hass, hass_ws_client, "create_network", channel=20)

    assert msg["success"]
    assert border_router.sent == [
        Commissioning.ArmFailSafe(expiryLengthSeconds=120),
        Management.SetActiveDatasetRequest(activeDataset=border_router.active),
        Commissioning.CommissioningComplete(),
    ]
    (entry,) = (await dataset_store.async_get_store(hass)).datasets.values()
    assert entry.source == "matter"
    assert entry.tlv == border_router.active.hex()
    assert entry.channel == 20
    assert entry.preferred_border_agent_id == BORDER_AGENT_ID


async def test_set_network(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
    border_router: BorderRouter,
) -> None:
    """Test a border router without a network joins a stored one."""
    border_router.active = b""
    await _setup(hass, matter_client, **NO_NETWORK)
    await dataset_store.async_add_dataset(hass, "test", DATASET_2)
    store = await dataset_store.async_get_store(hass)

    msg = await _change(
        hass, hass_ws_client, "set_network", dataset_id=next(iter(store.datasets))
    )

    assert msg["success"]
    assert border_router.active == bytes.fromhex(DATASET_2)


@pytest.mark.parametrize(
    ("answers", "sent"),
    [
        pytest.param(
            {Commissioning.ArmFailSafe: {"errorCode": 4}}, [], id="fail_safe_refused"
        ),
        pytest.param(
            {Management.SetActiveDatasetRequest: MatterError("busy")},
            [Commissioning.ArmFailSafe, Commissioning.ArmFailSafe],
            id="write_fails",
        ),
        pytest.param(
            {Commissioning.CommissioningComplete: {"errorCode": 1}},
            [
                Commissioning.ArmFailSafe,
                Management.SetActiveDatasetRequest,
                Commissioning.ArmFailSafe,
            ],
            id="completion_refused",
        ),
    ],
)
async def test_create_network_rolled_back(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
    border_router: BorderRouter,
    answers: dict[type, Any],
    sent: list[type],
) -> None:
    """Test a border router is reverted if it can't be given a network."""
    border_router.active = b""
    border_router.answers = answers
    await _setup(hass, matter_client, **NO_NETWORK)

    msg = await _change(hass, hass_ws_client, "create_network")

    assert msg["error"]["translation_key"] == "thread_dataset_write_failed"
    assert [type(command) for command in border_router.sent] == sent
    # Whatever was sent last disarms the fail-safe
    assert all(
        command == Commissioning.ArmFailSafe(expiryLengthSeconds=0)
        for command in border_router.sent[-1:]
    )
    assert not (await dataset_store.async_get_store(hass)).datasets


async def test_change_network(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
    border_router: BorderRouter,
) -> None:
    """Test a border router hands a pending dataset to its network, one at a time."""
    await _setup(hass, matter_client, **PAN_CHANGE)

    msg = await _change(hass, hass_ws_client, "set_channel", channel=20)

    assert msg["success"]
    assert border_router.sent == [
        Management.SetPendingDatasetRequest(pendingDataset=border_router.pending)
    ]
    pending = tlv_parser.parse_tlv(border_router.pending.hex())
    assert pending[MeshcopTLVType.CHANNEL] == tlv_parser.Channel.from_channel(20)

    msg = await _change(hass, hass_ws_client, "set_channel", channel=21)

    assert msg["error"]["translation_key"] == "thread_dataset_pending"
    assert len(border_router.sent) == 1


@pytest.mark.parametrize(
    ("attributes", "answers", "translation_key"),
    [
        pytest.param({}, {}, "thread_pending_dataset_unsupported", id="unsupported"),
        pytest.param(
            PAN_CHANGE,
            {Management.GetPendingDatasetRequest: NotConnected("lost")},
            "thread_dataset_read_failed",
            id="read_fails",
        ),
        pytest.param(
            PAN_CHANGE,
            {Management.SetPendingDatasetRequest: MatterError("no")},
            "thread_dataset_write_failed",
            id="write_fails",
        ),
    ],
)
async def test_change_network_fails(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
    border_router: BorderRouter,
    attributes: dict[str, Any],
    answers: dict[type, Any],
    translation_key: str,
) -> None:
    """Test a border router which doesn't take a pending dataset is reported."""
    border_router.answers = answers
    await _setup(hass, matter_client, **attributes)

    msg = await _change(hass, hass_ws_client, "set_channel", channel=20)

    assert msg["error"]["translation_domain"] == "matter"
    assert msg["error"]["translation_key"] == translation_key
    assert border_router.sent == []


@pytest.mark.usefixtures("border_router")
async def test_border_router_comes_and_goes(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, matter_client: MagicMock
) -> None:
    """Test the border routers follow the nodes and endpoints of the Matter server."""
    await _setup(hass, matter_client)
    node = matter_client.get_node(130)
    endpoint = {"node_id": 130, "endpoint_id": 1}

    for event, data, count in (
        (EventType.ENDPOINT_REMOVED, endpoint, 0),
        # Of a border router which is gone already
        (EventType.ENDPOINT_REMOVED, endpoint, 0),
        (EventType.ENDPOINT_ADDED, endpoint, 1),
        (EventType.NODE_UPDATED, node, 1),
        (EventType.NODE_REMOVED, 130, 0),
        (EventType.NODE_ADDED, node, 1),
    ):
        await trigger_subscription_callback(hass, matter_client, event, data)
        msg = await _send(hass, hass_ws_client, "list_border_routers")
        assert len(msg["result"]["border_routers"]) == count, event


@pytest.mark.usefixtures("border_router")
async def test_unload(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, matter_client: MagicMock
) -> None:
    """Test a border router goes away with the Matter integration."""
    await _setup(hass, matter_client)
    (config_entry,) = hass.config_entries.async_entries("matter")
    msg = await _send(hass, hass_ws_client, "list_border_routers")
    assert len(msg["result"]["border_routers"]) == 1

    assert await hass.config_entries.async_unload(config_entry.entry_id)

    msg = await _send(hass, hass_ws_client, "list_border_routers")
    assert msg["result"]["border_routers"] == []
