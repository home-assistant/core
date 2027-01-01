"""Test Dynalite config flow."""

from unittest.mock import AsyncMock, Mock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components import dynalite
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData


def _gateway(*, reachable: bool = True):
    """Patch the TCP connection made to check the gateway."""
    writer = Mock(wait_closed=AsyncMock())
    return patch(
        "homeassistant.components.dynalite.config_flow.asyncio.open_connection",
        AsyncMock(
            return_value=(Mock(), writer),
            side_effect=None if reachable else ConnectionRefusedError,
        ),
    )


@pytest.mark.parametrize(
    ("setup_result", "expected_state"),
    [
        (True, ConfigEntryState.LOADED),
        (False, ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_flow(
    hass: HomeAssistant, setup_result: bool, expected_state: ConfigEntryState
) -> None:
    """Test adding a gateway, also if the entry can't connect after the check."""
    host = "1.2.3.4"
    with (
        _gateway(),
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=setup_result,
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            dynalite.DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: host},
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].state is expected_state


@pytest.mark.parametrize(
    "error", [ConnectionRefusedError, TimeoutError, UnicodeError("label empty")]
)
async def test_user_flow_cannot_connect(
    hass: HomeAssistant, error: Exception | type[Exception]
) -> None:
    """Test the form is shown again after a failed connection, and can recover."""
    result = await hass.config_entries.flow.async_init(
        dynalite.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with _gateway() as mock_connect:
        mock_connect.side_effect = error
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "gateway..local", CONF_PORT: 1234}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}
    # The form still has what the user entered
    assert {
        key.schema: key.description["suggested_value"]
        for key in result["data_schema"].schema
    } == {CONF_HOST: "gateway..local", CONF_PORT: 1234}

    with (
        _gateway(),
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "1.2.3.4", CONF_PORT: 1234}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Dynalite"
    assert result["data"] == {CONF_HOST: "1.2.3.4", CONF_PORT: 1234}
    assert result["result"].state is ConfigEntryState.LOADED


async def test_existing(hass: HomeAssistant) -> None:
    """Test when the entry exists with the same config."""
    host = "1.2.3.4"
    MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: host}).add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        result = await hass.config_entries.flow.async_init(
            dynalite.DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: host},
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_existing_abort_update(hass: HomeAssistant) -> None:
    """Test when the entry exists with a different config."""
    host = "1.2.3.4"
    port1 = 7777
    port2 = 8888
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        version=2,
        data={CONF_HOST: host, CONF_PORT: port1},
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices"
    ) as mock_dyn_dev:
        mock_dyn_dev().async_setup = AsyncMock(return_value=True)
        mock_dyn_dev.return_value.async_reset = AsyncMock()
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        mock_dyn_dev().configure.assert_called_once()
        assert mock_dyn_dev().configure.mock_calls[0][1][0]["port"] == port1
        result = await hass.config_entries.flow.async_init(
            dynalite.DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: host, CONF_PORT: port2},
        )
        await hass.async_block_till_done()
        assert mock_dyn_dev().configure.call_count == 1
        assert mock_dyn_dev().configure.mock_calls[0][1][0]["port"] == port1
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_two_entries(hass: HomeAssistant) -> None:
    """Test when two different entries exist with different hosts."""
    host1 = "1.2.3.4"
    host2 = "5.6.7.8"
    MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: host1}).add_to_hass(hass)
    with (
        _gateway(),
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            dynalite.DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: host2},
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].state is ConfigEntryState.LOADED


async def test_setup_user(hass: HomeAssistant) -> None:
    """Test configuration via the user flow."""
    host = "3.4.5.6"
    port = 1234
    result = await hass.config_entries.flow.async_init(
        dynalite.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    with (
        _gateway(),
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"host": host, "port": port},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].state is ConfigEntryState.LOADED
    assert result["title"] == "Dynalite"
    assert result["data"] == {
        "host": host,
        "port": port,
    }


async def test_setup_user_existing_host(hass: HomeAssistant) -> None:
    """Test that when we setup a host that is defined, we get an error."""
    host = "3.4.5.6"
    MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: host}).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        dynalite.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"host": host, "port": 1234},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize("port", [-1, 65536])
async def test_user_flow_invalid_port(hass: HomeAssistant, port: int) -> None:
    """Test a port that can't exist is rejected by the form."""
    result = await hass.config_entries.flow.async_init(
        dynalite.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "1.2.3.4", CONF_PORT: port}
        )


async def test_user_flow_single_connection(hass: HomeAssistant) -> None:
    """Test adding a gateway leaves only the entry's connection open."""
    result = await hass.config_entries.flow.async_init(
        dynalite.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with (
        _gateway() as mock_connect,
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ) as mock_setup,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "1.2.3.4", CONF_PORT: 1234}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    # The check's connection is closed again
    mock_connect.assert_awaited_once_with("1.2.3.4", 1234)
    mock_connect.return_value[1].close.assert_called_once()
    # Only the entry connected through the library
    mock_setup.assert_called_once()


async def _setup_entry(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up an entry without connecting to a gateway."""
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def test_reconfigure(hass: HomeAssistant) -> None:
    """Test changing the gateway address keeps the rest of the config."""
    area = {"1": {"name": "Kitchen"}}
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        title="1.2.3.4",
        data={CONF_HOST: "1.2.3.4", CONF_PORT: 12345, "area": area},
    )
    await _setup_entry(hass, entry)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    with _gateway(reachable=False):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "5.6.7.8", CONF_PORT: 4321}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    with (
        _gateway() as mock_connect,
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_reset"
        ) as mock_reset,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "5.6.7.8", CONF_PORT: 4321}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    mock_connect.assert_awaited_once_with("5.6.7.8", 4321)
    # The check's connection is closed again
    mock_connect.return_value[1].close.assert_called_once()
    assert entry.data == {CONF_HOST: "5.6.7.8", CONF_PORT: 4321, "area": area}
    assert entry.title == "5.6.7.8"
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.host == "5.6.7.8"
    # The connection to the old address is closed
    mock_reset.assert_called_once()


async def test_reconfigure_port_only(hass: HomeAssistant) -> None:
    """Test changing only the port connects to the gateway again."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4", CONF_PORT: 12345}
    )
    await _setup_entry(hass, entry)
    bridge = entry.runtime_data

    result = await entry.start_reconfigure_flow(hass)
    with (
        _gateway(),
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ) as mock_setup,
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_reset"
        ) as mock_reset,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "1.2.3.4", CONF_PORT: 4321}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {CONF_HOST: "1.2.3.4", CONF_PORT: 4321}
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data is not bridge
    assert entry.runtime_data.port == 4321
    mock_setup.assert_called_once()
    mock_reset.assert_called_once()


async def test_reconfigure_keeps_custom_title(hass: HomeAssistant) -> None:
    """Test a title the user changed is not replaced by the new host."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN, title="House", data={CONF_HOST: "1.2.3.4"}
    )
    await _setup_entry(hass, entry)

    result = await entry.start_reconfigure_flow(hass)
    with (
        _gateway(),
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
        patch("homeassistant.components.dynalite.bridge.DynaliteDevices.async_reset"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "5.6.7.8", CONF_PORT: 4321}
        )
        await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert entry.title == "House"
    assert entry.data[CONF_HOST] == "5.6.7.8"


async def test_reconfigure_host_of_other_entry(hass: HomeAssistant) -> None:
    """Test the host of another configured gateway is rejected."""
    MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "5.6.7.8"}).add_to_hass(
        hass
    )
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    await _setup_entry(hass, entry)

    result = await entry.start_reconfigure_flow(hass)
    with _gateway():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "5.6.7.8", CONF_PORT: 12345}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data == {CONF_HOST: "1.2.3.4"}


async def test_reconfigure_host_taken_while_connecting(hass: HomeAssistant) -> None:
    """Test a host that another entry takes during the check is rejected."""
    other = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "9.9.9.9"})
    other.add_to_hass(hass)
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    await _setup_entry(hass, entry)

    result = await entry.start_reconfigure_flow(hass)
    with (
        _gateway() as mock_connect,
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
        patch("homeassistant.components.dynalite.bridge.DynaliteDevices.async_reset"),
    ):
        connection = mock_connect.return_value

        async def _take_host(host: str, port: int) -> tuple[Mock, Mock]:
            hass.config_entries.async_update_entry(other, data={CONF_HOST: host})
            return connection

        mock_connect.side_effect = _take_host
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "5.6.7.8", CONF_PORT: 12345}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data == {CONF_HOST: "1.2.3.4"}


async def test_reconfigure_after_failed_setup(hass: HomeAssistant) -> None:
    """Test a corrected address is used straight away if setup had failed."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4", CONF_PORT: 12345}
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=False,
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY

    result = await entry.start_reconfigure_flow(hass)
    with (
        _gateway(),
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ) as mock_setup,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "5.6.7.8", CONF_PORT: 12345}
        )
        await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.host == "5.6.7.8"
    mock_setup.assert_called_once()


async def test_user_flow_host_taken_while_connecting(hass: HomeAssistant) -> None:
    """Test a host that another entry takes during the check isn't added again."""
    other = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "9.9.9.9"})
    other.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        dynalite.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with (
        _gateway() as mock_connect,
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
        patch("homeassistant.components.dynalite.bridge.DynaliteDevices.async_reset"),
    ):
        connection = mock_connect.return_value

        async def _take_host(host: str, port: int) -> tuple[Mock, Mock]:
            hass.config_entries.async_update_entry(other, data={CONF_HOST: host})
            return connection

        mock_connect.side_effect = _take_host
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "5.6.7.8", CONF_PORT: 12345}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_entries(dynalite.DOMAIN) == [other]
