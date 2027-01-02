"""Test the Kodi config flow."""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import replace
from ipaddress import ip_address
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, PropertyMock, patch

from pykodi.kodi import KodiWSConnection
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.kodi.config_flow import (
    CannotConnectError,
    InvalidAuthError,
)
from homeassistant.components.kodi.const import CONF_WS_PORT, DEFAULT_TIMEOUT, DOMAIN
from homeassistant.const import (
    CONF_HOST,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .util import (
    TEST_CREDENTIALS,
    TEST_DISCOVERY,
    TEST_DISCOVERY_WO_UUID,
    TEST_HOST,
    TEST_WS_PORT,
    UUID,
    MockConnection,
    MockWSConnection,
    get_kodi_connection,
)


@contextmanager
def _patch_kodi_success() -> Generator[None]:
    """Patch a reachable Kodi and the entry setup."""
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
        patch(
            "homeassistant.components.kodi.async_setup_entry",
            return_value=None,
        ),
    ):
        yield


@pytest.fixture
async def user_flow(hass: HomeAssistant) -> str:
    """Return a user-initiated flow after filling in host info."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    return result["flow_id"]


@pytest.mark.parametrize(
    "host",
    [pytest.param("1.1.1.1", id="ip"), pytest.param("HOSTNAME.local.", id="host_name")],
)
async def test_user_flow(hass: HomeAssistant, user_flow: str, host: str) -> None:
    """Test a successful user initiated flow."""
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
        patch(
            "homeassistant.components.kodi.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result = await hass.config_entries.flow.async_configure(
            user_flow, {**TEST_HOST, CONF_HOST: host}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id is None
    assert result["title"] == host
    assert result["data"] == {
        **TEST_HOST,
        CONF_HOST: host,
        **TEST_WS_PORT,
        "password": None,
        "username": None,
        "name": None,
        "timeout": DEFAULT_TIMEOUT,
    }

    assert len(mock_setup_entry.mock_calls) == 1


async def test_form_valid_auth(hass: HomeAssistant, user_flow: str) -> None:
    """Test we handle valid auth."""
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            side_effect=InvalidAuthError,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        result = await hass.config_entries.flow.async_configure(user_flow, TEST_HOST)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["errors"] == {}

    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
        patch(
            "homeassistant.components.kodi.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], TEST_CREDENTIALS
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_HOST["host"]
    assert result["data"] == {
        **TEST_HOST,
        **TEST_WS_PORT,
        **TEST_CREDENTIALS,
        "name": None,
        "timeout": DEFAULT_TIMEOUT,
    }

    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    "credentials",
    [
        pytest.param({CONF_USERNAME: "", CONF_PASSWORD: ""}, id="empty"),
        pytest.param({}, id="omitted"),
    ],
)
async def test_form_credentials_left_empty(
    hass: HomeAssistant, user_flow: str, credentials: dict[str, str]
) -> None:
    """Test credentials cleared after a rejected login are stored as None."""
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            side_effect=InvalidAuthError,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        await hass.config_entries.flow.async_configure(user_flow, TEST_HOST)
        result = await hass.config_entries.flow.async_configure(
            user_flow, TEST_CREDENTIALS
        )
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": "invalid_auth"}

    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ) as connection,
        patch(
            "homeassistant.components.kodi.async_setup_entry",
            return_value=None,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], credentials
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_USERNAME] is None
    assert result["data"][CONF_PASSWORD] is None
    for request in connection.call_args_list:
        assert request.args[3:5] == (None, None)


async def test_form_valid_ws_port(hass: HomeAssistant, user_flow: str) -> None:
    """Test we handle valid websocket port."""
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch.object(
            MockWSConnection,
            "connect",
            AsyncMock(side_effect=CannotConnectError),
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            new=get_kodi_connection,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(user_flow, TEST_HOST)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "ws_port"
    assert result["errors"] == {}

    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
        patch(
            "homeassistant.components.kodi.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], TEST_WS_PORT
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_HOST["host"]
    assert result["data"] == {
        **TEST_HOST,
        **TEST_WS_PORT,
        "password": None,
        "username": None,
        "name": None,
        "timeout": DEFAULT_TIMEOUT,
    }

    assert len(mock_setup_entry.mock_calls) == 1


async def test_form_empty_ws_port(hass: HomeAssistant, user_flow: str) -> None:
    """Test we handle an empty websocket port input."""
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch.object(
            MockWSConnection,
            "connect",
            AsyncMock(side_effect=CannotConnectError),
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            new=get_kodi_connection,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(user_flow, TEST_HOST)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "ws_port"
    assert result["errors"] == {}

    with patch(
        "homeassistant.components.kodi.async_setup_entry",
        return_value=None,
    ) as mock_setup_entry:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"ws_port": 0}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_HOST["host"]
    assert result["data"] == {
        **TEST_HOST,
        "ws_port": None,
        "password": None,
        "username": None,
        "name": None,
        "timeout": DEFAULT_TIMEOUT,
    }

    assert len(mock_setup_entry.mock_calls) == 1


async def test_form_invalid_auth(hass: HomeAssistant, user_flow: str) -> None:
    """Test we handle invalid auth."""
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            side_effect=InvalidAuthError,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        result = await hass.config_entries.flow.async_configure(user_flow, TEST_HOST)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["errors"] == {}

    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            side_effect=InvalidAuthError,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], TEST_CREDENTIALS
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": "invalid_auth"}

    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            side_effect=CannotConnectError,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], TEST_CREDENTIALS
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": "cannot_connect"}

    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            side_effect=Exception,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], TEST_CREDENTIALS
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": "unknown"}

    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch.object(
            MockWSConnection,
            "connect",
            AsyncMock(side_effect=CannotConnectError),
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            new=get_kodi_connection,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], TEST_CREDENTIALS
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "ws_port"
    assert result["errors"] == {}

    with _patch_kodi_success():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], TEST_WS_PORT
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_form_cannot_connect_http(hass: HomeAssistant, user_flow: str) -> None:
    """Test we handle cannot connect over HTTP error."""
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            side_effect=CannotConnectError,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        result = await hass.config_entries.flow.async_configure(user_flow, TEST_HOST)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}

    with _patch_kodi_success():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], TEST_HOST
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_form_exception_http(hass: HomeAssistant, user_flow: str) -> None:
    """Test we handle generic exception over HTTP."""
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            side_effect=Exception,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        result = await hass.config_entries.flow.async_configure(user_flow, TEST_HOST)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "unknown"}

    with _patch_kodi_success():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], TEST_HOST
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_form_cannot_connect_ws(hass: HomeAssistant, user_flow: str) -> None:
    """Test we handle cannot connect over WebSocket error."""
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch.object(
            MockWSConnection,
            "connect",
            AsyncMock(side_effect=CannotConnectError),
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            new=get_kodi_connection,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(user_flow, TEST_HOST)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "ws_port"
    assert result["errors"] == {}

    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch.object(
            MockWSConnection, "connected", new_callable=PropertyMock(return_value=False)
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            new=get_kodi_connection,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], TEST_WS_PORT
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "ws_port"
    assert result["errors"] == {"base": "cannot_connect"}

    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            side_effect=CannotConnectError,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            new=get_kodi_connection,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], TEST_WS_PORT
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "ws_port"
    assert result["errors"] == {"base": "cannot_connect"}

    with _patch_kodi_success():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], TEST_WS_PORT
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_form_exception_ws(hass: HomeAssistant, user_flow: str) -> None:
    """Test we handle generic exception over WebSocket."""
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch.object(
            MockWSConnection,
            "connect",
            AsyncMock(side_effect=CannotConnectError),
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            new=get_kodi_connection,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(user_flow, TEST_HOST)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "ws_port"
    assert result["errors"] == {}

    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch.object(MockWSConnection, "connect", AsyncMock(side_effect=Exception)),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            new=get_kodi_connection,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], TEST_WS_PORT
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "ws_port"
    assert result["errors"] == {"base": "unknown"}

    with _patch_kodi_success():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], TEST_WS_PORT
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_discovery(hass: HomeAssistant) -> None:
    """Test discovery flow works."""
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=TEST_DISCOVERY,
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"

    with patch(
        "homeassistant.components.kodi.async_setup_entry",
        return_value=None,
    ) as mock_setup_entry:
        result = await hass.config_entries.flow.async_configure(
            flow_id=result["flow_id"], user_input={}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "hostname"
    assert result["data"] == {
        **TEST_HOST,
        **TEST_WS_PORT,
        "password": None,
        "username": None,
        "name": "hostname",
        "timeout": DEFAULT_TIMEOUT,
    }
    assert result["result"].unique_id == UUID

    assert len(mock_setup_entry.mock_calls) == 1


async def test_discovery_cannot_connect_http(hass: HomeAssistant) -> None:
    """Test discovery aborts if cannot connect."""
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            side_effect=CannotConnectError,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=TEST_DISCOVERY,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(CannotConnectError, "cannot_connect", id="cannot_connect"),
        pytest.param(Exception, "unknown", id="unknown"),
    ],
)
async def test_discovery_cannot_connect_ws(
    hass: HomeAssistant, side_effect: type[Exception], error: str
) -> None:
    """Test the WebSocket port step of discovery shows errors and can recover."""
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch.object(
            MockWSConnection,
            "connect",
            AsyncMock(side_effect=CannotConnectError),
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            new=get_kodi_connection,
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=TEST_DISCOVERY,
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "ws_port"
    assert result["errors"] == {}

    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            side_effect=side_effect,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], TEST_WS_PORT
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "ws_port"
    assert result["errors"] == {"base": error}

    with _patch_kodi_success():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], TEST_WS_PORT
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == UUID


async def test_discovery_exception_http(hass: HomeAssistant) -> None:
    """Test we handle generic exception during discovery validation."""
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            side_effect=Exception,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=TEST_DISCOVERY,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unknown"


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(InvalidAuthError, "invalid_auth", id="invalid_auth"),
        pytest.param(CannotConnectError, "cannot_connect", id="cannot_connect"),
        pytest.param(Exception, "unknown", id="unknown"),
    ],
)
async def test_discovery_invalid_auth(
    hass: HomeAssistant, side_effect: type[Exception], error: str
) -> None:
    """Test the credentials step of discovery shows errors and can recover."""
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            side_effect=InvalidAuthError,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=TEST_DISCOVERY,
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["errors"] == {}

    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            side_effect=side_effect,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], TEST_CREDENTIALS
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": error}

    with _patch_kodi_success():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], TEST_CREDENTIALS
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == UUID


async def test_discovery_duplicate_data(hass: HomeAssistant) -> None:
    """Test discovery aborts if same mDNS packet arrives."""
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=TEST_DISCOVERY,
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_ZEROCONF}, data=TEST_DISCOVERY
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_in_progress"


async def test_discovery_updates_unique_id(hass: HomeAssistant) -> None:
    """Test a duplicate discovery id aborts and updates existing entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UUID,
        data={"host": "dummy", "port": 11, "namename": "dummy.local."},
    )

    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_ZEROCONF}, data=TEST_DISCOVERY
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"

    assert entry.data["host"] == "1.1.1.1"
    assert entry.data["port"] == 8080
    assert entry.data["name"] == "hostname"


def _entry_at_address(
    host: str = "1.1.1.1",
    port: int = 8080,
    unique_id: str | None = None,
    disabled_by: config_entries.ConfigEntryDisabler | None = None,
) -> MockConfigEntry:
    """Return an entry for the Kodi at the given address."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=unique_id,
        disabled_by=disabled_by,
        data={
            **TEST_HOST,
            CONF_HOST: host,
            CONF_PORT: port,
            CONF_SSL: True,
            **TEST_WS_PORT,
            **TEST_CREDENTIALS,
            CONF_NAME: "Living room",
        },
    )


@pytest.mark.parametrize(
    "unique_id",
    [pytest.param(None, id="added_by_hand"), pytest.param(UUID, id="discovered")],
)
@pytest.mark.parametrize(
    ("entry_host", "host"),
    [
        pytest.param("1.1.1.1", "1.1.1.1", id="same_host"),
        pytest.param("hostname.local", "HOSTNAME.local", id="upper_case"),
        pytest.param("hostname.local", "hostname.local.", id="trailing_dot"),
        pytest.param("HOSTNAME.local.", "hostname.local", id="stored_spelling"),
        pytest.param("Ködi.local", "Ködi.local.", id="non_ascii_trailing_dot"),
        pytest.param("Ködi.local", "KÖDI.LOCAL", id="non_ascii_case"),
        pytest.param("kodi.local", "\u212aodi.local", id="kelvin_sign"),
        pytest.param("fd12::ab", "fd12:0:0:0:0:0:0:ab", id="ipv6_full_form"),
        pytest.param("fd12::ab", "[FD12::AB]", id="ipv6_brackets"),
        pytest.param("kodi box", "kodi box.", id="not_a_host_name"),
        pytest.param("localhost.", "localhost\u3002", id="ideographic_full_stop"),
        pytest.param("localhost", "localhost..", id="two_trailing_dots"),
        pytest.param("1.1.1.1", "user@1.1.1.1", id="user_info"),
        pytest.param("localhost", "local\thost", id="tab"),
        pytest.param("fe80::1%eth0", "[FE80::1%eth0]", id="ipv6_zone"),
    ],
)
async def test_user_flow_already_configured(
    hass: HomeAssistant,
    user_flow: str,
    unique_id: str | None,
    entry_host: str,
    host: str,
) -> None:
    """Test the user flow aborts for a configured address without connecting."""
    _entry_at_address(host=entry_host, port=8081).add_to_hass(hass)
    _entry_at_address(host=entry_host, unique_id=unique_id).add_to_hass(hass)

    with patch(
        "homeassistant.components.kodi.config_flow.get_kodi_connection"
    ) as mock_get_connection:
        result = await hass.config_entries.flow.async_configure(
            user_flow, {**TEST_HOST, CONF_HOST: host}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_get_connection.assert_not_called()


@pytest.mark.parametrize(
    ("entry_host", "host", "port"),
    [
        pytest.param("1.1.1.1", "1.1.1.1", 8081, id="other_port"),
        pytest.param("2.2.2.2", "1.1.1.1", 8080, id="other_host"),
        pytest.param("kodi.ος", "kodi.ΟΣ", 8080, id="non_ascii_name"),
        pytest.param("kodi box", "other box", 8080, id="other_not_a_host_name"),
        pytest.param("/kodi", "/other", 8080, id="no_host"),
        pytest.param("kodi/one", "kodi/two", 8080, id="path"),
        pytest.param("kodi", "kodi?two", 8080, id="query"),
        pytest.param("kodi", "kodi#two", 8080, id="fragment"),
        pytest.param("localhost", "[::1]@/", 8080, id="malformed_host"),
        pytest.param("fe80::1%eth0", "fe80::1%eth0.", 8080, id="ipv6_zone_dot"),
        pytest.param("1.1.1.1", "[1.1.1.1", 8080, id="open_bracket"),
        pytest.param("1.1.1.1", "1.1.1.1]", 8080, id="close_bracket"),
        pytest.param("1.1.1.1", "[1.1.1.1]", 8080, id="ipv4_in_brackets"),
        pytest.param("fe80::1%eth0", "fe80::1%ETH0", 8080, id="ipv6_zone_case"),
        pytest.param("fe80::1%eth0", "fe80::1%25eth0", 8080, id="ipv6_zone_encoded"),
    ],
)
async def test_user_flow_other_address(
    hass: HomeAssistant, user_flow: str, entry_host: str, host: str, port: int
) -> None:
    """Test the user flow adds a Kodi at an address that is not configured."""
    _entry_at_address(host=entry_host, port=port).add_to_hass(hass)

    with _patch_kodi_success():
        result = await hass.config_entries.flow.async_configure(
            user_flow, {**TEST_HOST, CONF_HOST: host}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_PORT] == 8080
    assert result["result"].unique_id is None


@pytest.mark.parametrize(
    "unique_id",
    [pytest.param(None, id="added_by_hand"), pytest.param(UUID, id="discovered")],
)
async def test_user_flow_address_configured_meanwhile(
    hass: HomeAssistant, user_flow: str, unique_id: str | None
) -> None:
    """Test the user flow aborts if the address got configured while it waited."""
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            side_effect=InvalidAuthError,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            user_flow, {**TEST_HOST, CONF_HOST: "hostname.local"}
        )
    assert result["step_id"] == "credentials"

    _entry_at_address(host="HOSTNAME.local.", unique_id=unique_id).add_to_hass(hass)
    with _patch_kodi_success():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], TEST_CREDENTIALS
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


@contextmanager
def _patch_ws_unreachable() -> Generator[None]:
    """Let the HTTP check pass and the WebSocket check fail."""
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch.object(
            MockWSConnection,
            "connect",
            AsyncMock(side_effect=CannotConnectError),
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            new=get_kodi_connection,
        ),
    ):
        yield


@pytest.mark.parametrize(
    "unique_id",
    [pytest.param(None, id="added_by_hand"), pytest.param(UUID, id="discovered")],
)
async def test_user_flow_at_ws_port_address_configured_meanwhile(
    hass: HomeAssistant, user_flow: str, unique_id: str | None
) -> None:
    """Test the user flow at the WebSocket port aborts for an address added meanwhile."""
    with _patch_ws_unreachable():
        result = await hass.config_entries.flow.async_configure(
            user_flow, {**TEST_HOST, CONF_HOST: "hostname.local"}
        )
    assert result["step_id"] == "ws_port"

    _entry_at_address(host="HOSTNAME.local.", unique_id=unique_id).add_to_hass(hass)
    with _patch_kodi_success():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_WS_PORT: 0}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_discovery_at_ws_port_entry_added_meanwhile(
    hass: HomeAssistant,
) -> None:
    """Test discovery at the WebSocket port aborts for a Kodi added by hand meanwhile."""
    with _patch_ws_unreachable():
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=TEST_DISCOVERY,
        )
    assert result["step_id"] == "ws_port"

    entry = _entry_at_address()
    entry.add_to_hass(hass)
    with _patch_kodi_success():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_WS_PORT: 0}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_entries(DOMAIN) == [entry]


@pytest.mark.parametrize(
    "disabled_by",
    [
        pytest.param(None, id="enabled"),
        pytest.param(config_entries.ConfigEntryDisabler.USER, id="disabled"),
    ],
)
async def test_discovery_aborts_for_entry_added_by_hand(
    hass: HomeAssistant, disabled_by: config_entries.ConfigEntryDisabler | None
) -> None:
    """Test discovery leaves an entry added by hand at its address alone."""
    _entry_at_address(host="2.2.2.2").add_to_hass(hass)
    entry = _entry_at_address(disabled_by=disabled_by)
    entry.add_to_hass(hass)
    data = dict(entry.data)

    with patch(
        "homeassistant.components.kodi.config_flow.get_kodi_connection"
    ) as mock_get_connection:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=TEST_DISCOVERY,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.unique_id is None
    assert entry.data == data
    mock_get_connection.assert_not_called()


TEST_DISCOVERY_MORE_IPS = replace(
    TEST_DISCOVERY,
    ip_addresses=[ip_address("1.1.1.1"), ip_address("1.1.1.2"), ip_address("fd12::ab")],
)


@pytest.mark.parametrize(
    ("host", "hostname", "port"),
    [
        pytest.param("hostname.local", "hostname.local.", 8181, id="host_name"),
        pytest.param("HOSTNAME.local", "hostname.local.", 8080, id="upper_case_entry"),
        pytest.param(
            "hostname.local", "HOSTNAME.local.", 8080, id="upper_case_discovery"
        ),
        pytest.param("hostname.local.", "hostname.local.", 8080, id="trailing_dot"),
        pytest.param("1.1.1.2", "hostname.local.", 8080, id="second_ip"),
        pytest.param("FD12::AB", "hostname.local.", 8080, id="ipv6_third"),
        pytest.param(
            "[fd12:0:0:0:0:0:0:ab]", "hostname.local.", 8080, id="ipv6_full_form"
        ),
    ],
)
async def test_discovery_aborts_for_entry_added_by_hand_by_name(
    hass: HomeAssistant, host: str, hostname: str, port: int
) -> None:
    """Test discovery leaves an entry added by hand at another advertised host."""
    entry = _entry_at_address(host=host, port=port)
    entry.add_to_hass(hass)
    data = dict(entry.data)
    discovery = replace(TEST_DISCOVERY_MORE_IPS, hostname=hostname, port=port)

    with patch(
        "homeassistant.components.kodi.config_flow.get_kodi_connection"
    ) as mock_get_connection:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=discovery,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.unique_id is None
    assert entry.data == data
    mock_get_connection.assert_not_called()


@pytest.mark.parametrize(
    ("host", "port", "unique_id"),
    [
        pytest.param("1.1.1.1", 8081, None, id="other_port"),
        pytest.param("2.2.2.2", 8080, None, id="other_host"),
        pytest.param(
            "1.1.1.1", 8080, "22222222-2222-2222-2222-222222222222", id="other_kodi"
        ),
        pytest.param("otherhost.local", 8080, None, id="other_host_name"),
        pytest.param("hostname.local.example", 8080, None, id="prefix_of_host_name"),
    ],
)
async def test_discovery_next_to_other_entry(
    hass: HomeAssistant, host: str, port: int, unique_id: str | None
) -> None:
    """Test discovery goes on next to an entry of another address or another Kodi."""
    entry = _entry_at_address(host=host, port=port, unique_id=unique_id)
    entry.add_to_hass(hass)
    data = dict(entry.data)

    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=TEST_DISCOVERY,
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"
    assert entry.unique_id == unique_id

    with patch("homeassistant.components.kodi.async_setup_entry", return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == UUID
    assert entry.unique_id == unique_id
    assert entry.data == data


@pytest.mark.parametrize(
    "host",
    [
        pytest.param("1.1.1.1", id="first_ip"),
        pytest.param("HOSTNAME.local.", id="host_name"),
        pytest.param("fd12::ab", id="third_ip"),
    ],
)
async def test_discovery_confirm_after_entry_added_meanwhile(
    hass: HomeAssistant, host: str
) -> None:
    """Test confirming a discovery aborts if the Kodi was added by hand meanwhile."""
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=TEST_DISCOVERY_MORE_IPS,
        )
    assert result["step_id"] == "discovery_confirm"

    entry = _entry_at_address(host=host)
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.unique_id is None
    assert hass.config_entries.async_entries(DOMAIN) == [entry]


async def test_discovery_updates_known_kodi_next_to_entry_added_by_hand(
    hass: HomeAssistant,
) -> None:
    """Test discovery updates its known Kodi before it checks the entries added by hand."""
    by_hand = _entry_at_address()
    by_hand.add_to_hass(hass)
    by_hand_data = dict(by_hand.data)
    known = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UUID,
        data={**REAUTH_ENTRY_DATA, CONF_PORT: 8081, CONF_NAME: "old"},
    )
    known.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_ZEROCONF}, data=TEST_DISCOVERY
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert known.data[CONF_PORT] == 8080
    assert known.data[CONF_NAME] == "hostname"
    assert by_hand.unique_id is None
    assert by_hand.data == by_hand_data


async def test_discovery_next_to_ignored_kodi(hass: HomeAssistant) -> None:
    """Test discovery goes on next to an ignored discovery of another Kodi."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IGNORE},
        data={"unique_id": "22222222-2222-2222-2222-222222222222", "title": "Other"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "22222222-2222-2222-2222-222222222222"

    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=TEST_DISCOVERY,
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"


async def test_discovery_without_unique_id(hass: HomeAssistant) -> None:
    """Test a discovery flow with no unique id aborts."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=TEST_DISCOVERY_WO_UUID,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_uuid"


REAUTH_ENTRY_DATA = {
    CONF_NAME: "name",
    CONF_HOST: "1.1.1.1",
    CONF_PORT: 8080,
    CONF_WS_PORT: 9090,
    CONF_USERNAME: "user",
    CONF_PASSWORD: "old_password",
    CONF_SSL: False,
}


async def test_reauth(hass: HomeAssistant) -> None:
    """Test reauth updates the credentials."""
    entry = MockConfigEntry(domain=DOMAIN, data=REAUTH_ENTRY_DATA, unique_id=UUID)
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    with (
        _patch_kodi_success(),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ) as mock_get_connection,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "new_user", CONF_PASSWORD: "new_password"},
        )
        await hass.async_block_till_done()

    mock_get_connection.assert_called_once_with(
        "1.1.1.1", 8080, None, "new_user", "new_password", False, session=ANY
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data == REAUTH_ENTRY_DATA | {
        CONF_USERNAME: "new_user",
        CONF_PASSWORD: "new_password",
    }


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(InvalidAuthError, "invalid_auth", id="invalid_auth"),
        pytest.param(CannotConnectError, "cannot_connect", id="cannot_connect"),
        pytest.param(Exception, "unknown", id="unknown"),
    ],
)
async def test_reauth_errors(
    hass: HomeAssistant, side_effect: type[Exception], error: str
) -> None:
    """Test reauth handles errors and can recover."""
    entry = MockConfigEntry(domain=DOMAIN, data=REAUTH_ENTRY_DATA, unique_id=UUID)
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)

    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            side_effect=side_effect,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "new_user", CONF_PASSWORD: "wrong_password"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": error}

    with _patch_kodi_success():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "new_user", CONF_PASSWORD: "new_password"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new_password"


@pytest.mark.parametrize(
    ("ws_port", "expected_ws_port"),
    [
        pytest.param({CONF_WS_PORT: 9091}, 9091, id="ws_port"),
        pytest.param({}, None, id="no_ws_port"),
    ],
)
async def test_reconfigure(
    hass: HomeAssistant, ws_port: dict[str, int], expected_ws_port: int | None
) -> None:
    """Test reconfigure updates the connection settings."""
    entry = MockConfigEntry(domain=DOMAIN, data=REAUTH_ENTRY_DATA, unique_id=UUID)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    with _patch_kodi_success():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "2.2.2.2", CONF_PORT: 8081, CONF_SSL: True, **ws_port},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == REAUTH_ENTRY_DATA | {
        CONF_HOST: "2.2.2.2",
        CONF_PORT: 8081,
        CONF_SSL: True,
        CONF_WS_PORT: expected_ws_port,
    }


@pytest.mark.parametrize(
    ("side_effect", "connection", "error"),
    [
        pytest.param(
            InvalidAuthError, MockConnection(), "invalid_auth", id="invalid_auth"
        ),
        pytest.param(
            [True, InvalidAuthError],
            MockConnection(),
            "invalid_auth",
            id="ws_invalid_auth",
        ),
        pytest.param(
            CannotConnectError, MockConnection(), "cannot_connect", id="cannot_connect"
        ),
        pytest.param(
            None,
            MockConnection(connected=False),
            "ws_cannot_connect",
            id="ws_cannot_connect",
        ),
        pytest.param(Exception, MockConnection(), "unknown", id="unknown"),
    ],
)
async def test_reconfigure_errors(
    hass: HomeAssistant,
    side_effect: type[Exception] | list[bool | type[Exception]] | None,
    connection: MockConnection,
    error: str,
) -> None:
    """Test reconfigure handles errors and can recover."""
    entry = MockConfigEntry(domain=DOMAIN, data=REAUTH_ENTRY_DATA, unique_id=UUID)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            side_effect=side_effect,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=connection,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_HOST: "2.2.2.2",
                CONF_PORT: 8080,
                CONF_SSL: False,
                CONF_WS_PORT: 9090,
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": error}

    with _patch_kodi_success():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_HOST: "2.2.2.2",
                CONF_PORT: 8080,
                CONF_SSL: False,
                CONF_WS_PORT: 9090,
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == "2.2.2.2"


async def test_reconfigure_credentials(hass: HomeAssistant) -> None:
    """Test reconfigure validates a new host with updated credentials."""
    entry = MockConfigEntry(domain=DOMAIN, data=REAUTH_ENTRY_DATA, unique_id=UUID)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    with (
        _patch_kodi_success(),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ) as mock_get_connection,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_HOST: "2.2.2.2",
                CONF_PORT: 8080,
                CONF_SSL: False,
                CONF_USERNAME: "new_user",
                CONF_PASSWORD: "new_password",
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    mock_get_connection.assert_called_once_with(
        "2.2.2.2", 8080, None, "new_user", "new_password", False, session=ANY
    )
    assert entry.data[CONF_USERNAME] == "new_user"
    assert entry.data[CONF_PASSWORD] == "new_password"


@pytest.mark.parametrize(
    "password",
    [
        pytest.param({}, id="omitted"),
        pytest.param({CONF_PASSWORD: ""}, id="empty"),
    ],
)
async def test_reconfigure_keeps_password(
    hass: HomeAssistant, password: dict[str, str]
) -> None:
    """Test reconfigure keeps the stored password when none is submitted."""
    entry = MockConfigEntry(domain=DOMAIN, data=REAUTH_ENTRY_DATA, unique_id=UUID)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    with (
        _patch_kodi_success(),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ) as mock_get_connection,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_HOST: "2.2.2.2",
                CONF_PORT: 8080,
                CONF_SSL: False,
                CONF_USERNAME: "user",
                **password,
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    mock_get_connection.assert_called_once_with(
        "2.2.2.2", 8080, None, "user", "old_password", False, session=ANY
    )
    assert entry.data[CONF_PASSWORD] == "old_password"


async def test_reconfigure_closes_ws_connection(hass: HomeAssistant) -> None:
    """Test the temporary WebSocket connection is closed after validation."""
    entry = MockConfigEntry(domain=DOMAIN, data=REAUTH_ENTRY_DATA, unique_id=UUID)
    entry.add_to_hass(hass)
    ws_connection = MockWSConnection()

    result = await entry.start_reconfigure_flow(hass)

    with (
        _patch_kodi_success(),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            side_effect=[MockConnection(), ws_connection],
        ),
        patch.object(ws_connection, "close") as mock_close,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_HOST: "2.2.2.2",
                CONF_PORT: 8080,
                CONF_SSL: False,
                CONF_WS_PORT: 9090,
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    mock_close.assert_awaited_once()


def _ws_probe_factory(probe: MagicMock) -> Callable[..., Any]:
    """Return a connection factory that hands out the given WebSocket probe."""

    def factory(host: str, port: int, ws_port: int | None, *args: Any, **kwargs: Any):
        if ws_port is None:
            return MockConnection()
        return probe

    return factory


def _ws_probe(close_error: Exception | None = None) -> MagicMock:
    """Return a connected WebSocket probe."""
    probe = MagicMock(spec=KodiWSConnection)
    probe.connected = True
    probe.close.side_effect = close_error
    return probe


@pytest.mark.parametrize(
    "close_error",
    [pytest.param(None, id="closed"), pytest.param(TimeoutError(), id="close_error")],
)
async def test_ws_probe_closed_after_success(
    hass: HomeAssistant, user_flow: str, close_error: Exception | None
) -> None:
    """Test the WebSocket probe is closed after a successful check."""
    probe = _ws_probe(close_error)
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            side_effect=_ws_probe_factory(probe),
        ),
        patch(
            "homeassistant.components.kodi.async_setup_entry",
            return_value=None,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(user_flow, TEST_HOST)
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id is None
    probe.close.assert_awaited_once_with()


@pytest.mark.parametrize(
    "close_error",
    [pytest.param(None, id="closed"), pytest.param(TimeoutError(), id="close_error")],
)
async def test_ws_probe_closed_after_failure(
    hass: HomeAssistant, user_flow: str, close_error: Exception | None
) -> None:
    """Test the WebSocket probe is closed when the check fails."""
    probe = _ws_probe(close_error)
    probe.connect.side_effect = CannotConnectError
    with (
        patch(
            "homeassistant.components.kodi.config_flow.Kodi.ping",
            return_value=True,
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            side_effect=_ws_probe_factory(probe),
        ),
    ):
        result = await hass.config_entries.flow.async_configure(user_flow, TEST_HOST)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "ws_port"
    probe.close.assert_awaited_once_with()


RECONFIGURE_INPUT = {CONF_HOST: "2.2.2.2", CONF_PORT: 8081, CONF_SSL: False}


@pytest.mark.parametrize(
    ("unique_id", "disabled_by"),
    [
        pytest.param(None, None, id="added_by_hand"),
        pytest.param(UUID, None, id="discovered"),
        pytest.param(UUID, config_entries.ConfigEntryDisabler.USER, id="disabled"),
    ],
)
@pytest.mark.parametrize(
    ("other_host", "host"),
    [
        pytest.param("2.2.2.2", "2.2.2.2", id="same_host"),
        pytest.param("hostname.local", "HOSTNAME.local", id="upper_case"),
        pytest.param("hostname.local", "hostname.local.", id="trailing_dot"),
        pytest.param("HOSTNAME.local.", "hostname.local", id="stored_spelling"),
        pytest.param("fd12::ab", "[FD12:0:0:0:0:0:0:AB]", id="ipv6_forms"),
    ],
)
async def test_reconfigure_already_configured(
    hass: HomeAssistant,
    unique_id: str | None,
    disabled_by: config_entries.ConfigEntryDisabler | None,
    other_host: str,
    host: str,
) -> None:
    """Test reconfigure aborts for the address of another entry without connecting."""
    _entry_at_address(
        host=other_host, port=8081, unique_id=unique_id, disabled_by=disabled_by
    ).add_to_hass(hass)
    entry = MockConfigEntry(domain=DOMAIN, data=REAUTH_ENTRY_DATA)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    with patch(
        "homeassistant.components.kodi.config_flow.get_kodi_connection"
    ) as mock_get_connection:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**RECONFIGURE_INPUT, CONF_HOST: host}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data == REAUTH_ENTRY_DATA
    mock_get_connection.assert_not_called()


@pytest.mark.parametrize(
    ("other_host", "other_port", "user_input"),
    [
        pytest.param(
            "2.2.2.2",
            8081,
            {CONF_HOST: "1.1.1.1", CONF_PORT: 8080, CONF_SSL: True},
            id="own_address",
        ),
        pytest.param("2.2.2.2", 8080, RECONFIGURE_INPUT, id="other_port"),
        pytest.param("3.3.3.3", 8081, RECONFIGURE_INPUT, id="other_host"),
        pytest.param(
            "1.1.1.1",
            8080,
            {CONF_HOST: "1.1.1.1", CONF_PORT: 8080, CONF_SSL: True},
            id="shared_address",
        ),
        pytest.param(
            "localhost",
            8080,
            {CONF_HOST: "[::1]@/", CONF_PORT: 8080, CONF_SSL: False},
            id="malformed_host",
        ),
    ],
)
async def test_reconfigure_next_to_other_entry(
    hass: HomeAssistant, other_host: str, other_port: int, user_input: dict[str, Any]
) -> None:
    """Test reconfigure saves next to another entry."""
    _entry_at_address(host=other_host, port=other_port).add_to_hass(hass)
    entry = MockConfigEntry(domain=DOMAIN, data=REAUTH_ENTRY_DATA)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    with _patch_kodi_success():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == user_input[CONF_HOST]
    assert entry.data[CONF_PORT] == user_input[CONF_PORT]
    assert entry.data[CONF_SSL] == user_input[CONF_SSL]


async def test_reconfigure_own_host_in_other_case(hass: HomeAssistant) -> None:
    """Test reconfigure saves another spelling of its host next to an entry there."""
    _entry_at_address(host="hostname.local").add_to_hass(hass)
    entry = MockConfigEntry(
        domain=DOMAIN, data={**REAUTH_ENTRY_DATA, CONF_HOST: "HOSTNAME.local"}
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    with _patch_kodi_success():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "hostname.local.", CONF_PORT: 8080, CONF_SSL: False},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == "hostname.local."


async def test_reconfigure_next_to_ignored_kodi(hass: HomeAssistant) -> None:
    """Test reconfigure saves next to an ignored discovery."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IGNORE},
        data={"unique_id": "22222222-2222-2222-2222-222222222222", "title": "Other"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "22222222-2222-2222-2222-222222222222"
    entry = MockConfigEntry(domain=DOMAIN, data=REAUTH_ENTRY_DATA)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    with _patch_kodi_success():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], RECONFIGURE_INPUT
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == RECONFIGURE_INPUT[CONF_HOST]


async def test_reconfigure_to_another_port_of_its_host(hass: HomeAssistant) -> None:
    """Test reconfigure aborts for another port of its host that another entry has."""
    _entry_at_address(port=8081).add_to_hass(hass)
    entry = MockConfigEntry(domain=DOMAIN, data=REAUTH_ENTRY_DATA)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    with patch(
        "homeassistant.components.kodi.config_flow.get_kodi_connection"
    ) as mock_get_connection:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "1.1.1.1", CONF_PORT: 8081, CONF_SSL: False}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data == REAUTH_ENTRY_DATA
    mock_get_connection.assert_not_called()


async def test_reconfigure_address_configured_meanwhile(hass: HomeAssistant) -> None:
    """Test reconfigure aborts when another entry gets the address during the check."""
    entry = MockConfigEntry(domain=DOMAIN, data=REAUTH_ENTRY_DATA)
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)

    # The last check, so only the check right before the save sees the entry
    async def connect_websocket() -> None:
        _entry_at_address(host="HOSTNAME.local.", port=8081).add_to_hass(hass)

    with (
        patch("homeassistant.components.kodi.config_flow.Kodi.ping", return_value=True),
        patch.object(
            MockWSConnection, "connect", AsyncMock(side_effect=connect_websocket)
        ),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            new=get_kodi_connection,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {**RECONFIGURE_INPUT, CONF_HOST: "hostname.local", **TEST_WS_PORT},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data == REAUTH_ENTRY_DATA
