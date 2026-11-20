"""Test the Wi-Fi credentials import from Matter network managers."""

from base64 import b64encode
import logging
from typing import Any
from unittest.mock import MagicMock

from chip.clusters import Objects as clusters
from chip.clusters.Types import NullValue
from matter_server.client.exceptions import NotConnected
from matter_server.client.models import device_types
from matter_server.common.errors import NodeNotReady, UnknownError
import pytest
from pytest_homeassistant.common import MockUser
from pytest_homeassistant.typing import MockHAClientWebSocket, WebSocketGenerator

from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.helpers import device_registry as dr

from .common import setup_integration_with_node_fixture

pytestmark = pytest.mark.usefixtures("answer_reads_from_the_cache")

SSID = "TestNetwork"
PASSPHRASE = "correct horse battery staple"


def _response(passphrase: bytes) -> dict[str, str]:
    """Return a NetworkPassphraseResponse as the client delivers it."""
    return {"passphrase": b64encode(passphrase).decode()}


def _passphrase_reads(matter_client: MagicMock) -> int:
    """Return how often the passphrase was requested."""
    return sum(
        isinstance(
            call.kwargs.get("command"),
            clusters.WiFiNetworkManagement.Commands.NetworkPassphraseRequest,
        )
        for call in matter_client.send_device_command.call_args_list
    )


def _device_id(hass: HomeAssistant) -> str:
    """Return the device id of the only Matter node."""
    return next(
        device.id
        for device in dr.async_get(hass).devices
        if any(identifier[0] == "matter" for identifier in device.identifiers)
    )


async def _request_import(
    hass: HomeAssistant, client: MockHAClientWebSocket
) -> dict[str, Any]:
    """Ask to import the manager's Wi-Fi credentials; return the answer."""
    await client.send_json_auto_id(
        {"type": "matter/import_wifi_credentials", "device_id": _device_id(hass)}
    )
    return await client.receive_json()


async def _import(hass: HomeAssistant, client: MockHAClientWebSocket) -> None:
    """Import the manager's Wi-Fi credentials."""
    response = await _request_import(hass, client)
    assert response["success"], response


async def _failed_import(
    hass: HomeAssistant, client: MockHAClientWebSocket
) -> dict[str, Any]:
    """Ask to import the manager's Wi-Fi credentials; return why that failed."""
    response = await _request_import(hass, client)
    assert not response["success"]
    return response["error"]


@pytest.fixture(name="client")
async def client_fixture(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> MockHAClientWebSocket:
    """Return the websocket client of an administrator."""
    return await hass_ws_client(hass)


@pytest.fixture(name="passphrase_response")
def passphrase_response_fixture(matter_client: MagicMock) -> dict[str, str]:
    """Make NetworkPassphraseRequest return PASSPHRASE."""
    response = _response(PASSPHRASE.encode())
    matter_client.send_device_command.return_value = response
    return response


@pytest.mark.usefixtures("passphrase_response")
async def test_manager_is_not_read_without_an_import(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """The passphrase is privileged and only read when the user asks."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    await hass.async_block_till_done()

    assert _passphrase_reads(matter_client) == 0
    matter_client.set_wifi_credentials.assert_not_awaited()


@pytest.mark.usefixtures("passphrase_response")
async def test_import_hands_the_credentials_to_the_server(
    hass: HomeAssistant, matter_client: MagicMock, client: MockHAClientWebSocket
) -> None:
    """The import reads the passphrase and hands the network to the server."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )

    await _import(hass, client)

    assert _passphrase_reads(matter_client) == 1
    assert matter_client.send_device_command.call_args.kwargs["node_id"] == 90
    assert matter_client.send_device_command.call_args.kwargs["endpoint_id"] == 1
    matter_client.set_wifi_credentials.assert_awaited_once_with(
        ssid=SSID, credentials=PASSPHRASE
    )


@pytest.mark.usefixtures("passphrase_response")
async def test_only_an_administrator_imports_the_credentials(
    hass: HomeAssistant,
    matter_client: MagicMock,
    client: MockHAClientWebSocket,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    """The import replaces the server's credentials, which only an administrator sets."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    user_client = await hass_ws_client(hass, hass_read_only_access_token)

    error = await _failed_import(hass, user_client)
    assert error["code"] == "unauthorized"
    assert _passphrase_reads(matter_client) == 0

    await _import(hass, client)
    matter_client.set_wifi_credentials.assert_awaited_once_with(
        ssid=SSID, credentials=PASSPHRASE
    )


@pytest.mark.parametrize(
    ("device_type", "manager"),
    [
        (device_types.NetworkInfrastructureManager.device_type, True),
        (device_types.ThreadBorderRouter.device_type, False),
    ],
)
async def test_network_capabilities(
    hass: HomeAssistant,
    matter_client: MagicMock,
    client: MockHAClientWebSocket,
    device_type: int,
    manager: bool,
) -> None:
    """The frontend learns whether a device shares its Wi-Fi network."""
    await setup_integration_with_node_fixture(
        hass,
        "thread_border_router",
        matter_client,
        override_attributes={"1/29/0": [{"0": device_type, "1": 1}]},
    )
    await client.send_json_auto_id(
        {"type": "matter/network_capabilities", "device_id": _device_id(hass)}
    )

    response = await client.receive_json()

    assert response["result"]["import_wifi_credentials"] is manager


async def test_no_import_from_a_thread_border_router(
    hass: HomeAssistant, matter_client: MagicMock, client: MockHAClientWebSocket
) -> None:
    """Only a network infrastructure manager shares its Wi-Fi network."""
    await setup_integration_with_node_fixture(
        hass,
        "thread_border_router",
        matter_client,
        override_attributes={
            "1/29/0": [{"0": device_types.ThreadBorderRouter.device_type, "1": 1}]
        },
    )

    error = await _failed_import(hass, client)

    assert error["translation_key"] == "not_a_wifi_network_manager"
    assert _passphrase_reads(matter_client) == 0


async def test_no_import_without_the_cluster(
    hass: HomeAssistant, matter_client: MagicMock, client: MockHAClientWebSocket
) -> None:
    """A device without the Wi-Fi Network Management cluster is not imported from."""
    await setup_integration_with_node_fixture(hass, "eve_contact_sensor", matter_client)

    error = await _failed_import(hass, client)

    assert error["translation_key"] == "not_a_wifi_network_manager"


@pytest.mark.parametrize("ssid", [NullValue, ""])
@pytest.mark.usefixtures("passphrase_response")
async def test_a_manager_sharing_no_network_is_not_read(
    hass: HomeAssistant,
    matter_client: MagicMock,
    client: MockHAClientWebSocket,
    ssid: object,
) -> None:
    """Sharing switched off reads as no SSID; the import fails without a read."""
    await setup_integration_with_node_fixture(
        hass,
        "thread_border_router",
        matter_client,
        override_attributes={"1/1105/0": ssid},
    )

    error = await _failed_import(hass, client)

    assert error["translation_key"] == "wifi_network_not_shared"
    assert _passphrase_reads(matter_client) == 0
    matter_client.set_wifi_credentials.assert_not_awaited()


@pytest.mark.parametrize(
    "response",
    [
        None,
        {"passphrase": None},
        {"passphrase": ""},
        {"passphrase": "%%%not-base64%%%"},
        _response(b"\xff\xfe"),
    ],
)
async def test_an_unusable_response_fails_the_import(
    hass: HomeAssistant,
    matter_client: MagicMock,
    client: MockHAClientWebSocket,
    response: dict[str, str | None] | None,
) -> None:
    """A response without a readable passphrase is reported, nothing imported."""
    matter_client.send_device_command.return_value = response
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )

    error = await _failed_import(hass, client)

    assert error["translation_key"] == "wifi_credentials_unusable"
    matter_client.set_wifi_credentials.assert_not_awaited()


@pytest.mark.parametrize("ssid", [b64encode(b"\xff\xfe").decode(), "%%%not-base64%%%"])
@pytest.mark.usefixtures("passphrase_response")
async def test_an_ssid_that_is_not_text_is_not_read(
    hass: HomeAssistant,
    matter_client: MagicMock,
    client: MockHAClientWebSocket,
    ssid: str,
) -> None:
    """The Matter server takes the SSID as text; another one fails the import."""
    await setup_integration_with_node_fixture(
        hass,
        "thread_border_router",
        matter_client,
        override_attributes={"1/1105/0": ssid},
    )

    error = await _failed_import(hass, client)

    assert error["translation_key"] == "wifi_credentials_unusable"
    assert _passphrase_reads(matter_client) == 0


@pytest.mark.usefixtures("passphrase_response")
async def test_a_manager_without_a_passphrase_surrogate_is_not_read(
    hass: HomeAssistant, matter_client: MagicMock, client: MockHAClientWebSocket
) -> None:
    """Without the surrogate, a passphrase changed during the read goes unnoticed."""
    await setup_integration_with_node_fixture(
        hass,
        "thread_border_router",
        matter_client,
        override_attributes={"1/1105/1": None},
    )

    error = await _failed_import(hass, client)

    assert error["translation_key"] == "wifi_credentials_unusable"
    assert _passphrase_reads(matter_client) == 0


@pytest.mark.parametrize(
    "changed",
    [
        {"1/1105/0": b64encode(b"OtherNetwork").decode()},
        {"1/1105/1": 1785200000001},
    ],
    ids=["network", "passphrase"],
)
@pytest.mark.usefixtures("passphrase_response")
async def test_credentials_changed_during_the_read_are_not_stored(
    hass: HomeAssistant,
    matter_client: MagicMock,
    client: MockHAClientWebSocket,
    changed: dict[str, Any],
) -> None:
    """A passphrase answered after the network or passphrase changed is not stored."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    # The manager changed while the passphrase was asked for, before it
    # reported that.
    answers = iter([{}, changed])

    async def read(node_id: int, attribute_path: list[str]) -> dict[str, Any]:
        attributes = matter_client.get_node(node_id).node_data.attributes
        return {path: attributes.get(path) for path in attribute_path} | next(answers)

    matter_client.read_attribute.side_effect = read

    error = await _failed_import(hass, client)

    assert error["translation_key"] == "wifi_network_changed"
    matter_client.set_wifi_credentials.assert_not_awaited()


@pytest.mark.usefixtures("passphrase_response")
async def test_an_unreadable_network_fails_the_import(
    hass: HomeAssistant, matter_client: MagicMock, client: MockHAClientWebSocket
) -> None:
    """A manager whose network cannot be read is not asked for a passphrase."""
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )
    matter_client.read_attribute.side_effect = NotConnected()

    error = await _failed_import(hass, client)

    assert error["translation_key"] == "wifi_credentials_import_failed"
    assert _passphrase_reads(matter_client) == 0


@pytest.mark.parametrize(
    "error", [NodeNotReady("node not ready"), UnknownError(), NotConnected()]
)
async def test_a_failed_read_fails_the_import(
    hass: HomeAssistant,
    matter_client: MagicMock,
    client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    """A read the server fails is reported to the user without its text, logged with it."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.matter")
    matter_client.send_device_command.side_effect = error
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )

    failure = await _failed_import(hass, client)

    assert failure["translation_key"] == "wifi_credentials_import_failed"
    assert failure["translation_placeholders"] is None
    assert f"Could not import the Wi-Fi credentials: {error!r}" in caplog.text
    matter_client.set_wifi_credentials.assert_not_awaited()


@pytest.mark.usefixtures("passphrase_response")
async def test_a_failed_store_fails_the_import(
    hass: HomeAssistant, matter_client: MagicMock, client: MockHAClientWebSocket
) -> None:
    """Credentials the server does not store are reported to the user."""
    matter_client.set_wifi_credentials.side_effect = UnknownError("store failed")
    await setup_integration_with_node_fixture(
        hass, "thread_border_router", matter_client
    )

    error = await _failed_import(hass, client)

    assert error["translation_key"] == "wifi_credentials_import_failed"
    assert error["translation_placeholders"] is None


async def test_set_wifi_credentials_action(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """The action hands the credentials to the Matter server."""
    await setup_integration_with_node_fixture(hass, "eve_contact_sensor", matter_client)

    await hass.services.async_call(
        "matter",
        "set_wifi_credentials",
        {"ssid": "IoT", "password": "hunter2hunter2"},
        blocking=True,
    )

    matter_client.set_wifi_credentials.assert_awaited_once_with(
        ssid="IoT", credentials="hunter2hunter2"
    )


async def test_set_wifi_credentials_action_failure(
    hass: HomeAssistant, matter_client: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Credentials the server does not store fail the action; the cause is logged."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.matter")
    matter_client.set_wifi_credentials.side_effect = NotConnected()
    await setup_integration_with_node_fixture(hass, "eve_contact_sensor", matter_client)

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            "matter",
            "set_wifi_credentials",
            {"ssid": "IoT", "password": "hunter2hunter2"},
            blocking=True,
        )

    assert exc_info.value.translation_key == "wifi_credentials_set_failed"
    assert exc_info.value.translation_placeholders is None
    assert "Could not set the Wi-Fi credentials: NotConnected()" in caplog.text


async def test_set_wifi_credentials_action_without_matter(
    hass: HomeAssistant, matter_client: MagicMock
) -> None:
    """The action explains that Matter is not loaded."""
    await setup_integration_with_node_fixture(hass, "eve_contact_sensor", matter_client)
    entry = hass.config_entries.async_entries("matter")[0]
    await hass.config_entries.async_unload(entry.entry_id)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            "matter",
            "set_wifi_credentials",
            {"ssid": "IoT", "password": "hunter2hunter2"},
            blocking=True,
        )

    assert exc_info.value.translation_key == "matter_not_set_up"
    matter_client.set_wifi_credentials.assert_not_awaited()


async def test_set_wifi_credentials_action_is_admin_only(
    hass: HomeAssistant, matter_client: MagicMock, hass_read_only_user: MockUser
) -> None:
    """Only an administrator can change the commissioning credentials."""
    await setup_integration_with_node_fixture(hass, "eve_contact_sensor", matter_client)

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            "matter",
            "set_wifi_credentials",
            {"ssid": "IoT", "password": "hunter2hunter2"},
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )

    matter_client.set_wifi_credentials.assert_not_awaited()
