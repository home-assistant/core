"""Test the Monoprice 6-Zone Amplifier config flow."""

import asyncio
from collections.abc import AsyncGenerator
import os
import pty
import threading
from unittest.mock import Mock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from serialx import SerialException

from homeassistant import config_entries
from homeassistant.components.monoprice.const import (
    CONF_SOURCE_1,
    CONF_SOURCE_4,
    CONF_SOURCE_5,
    CONF_SOURCES,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

CONFIG = {
    CONF_PORT: "/test/port",
    CONF_SOURCE_1: "one",
    CONF_SOURCE_4: "four",
    CONF_SOURCE_5: "    ",
}


async def test_form(hass: HomeAssistant) -> None:
    """Test we get the form."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    with (
        patch(
            "homeassistant.components.monoprice.config_flow.get_monoprice",
            return_value=True,
        ),
        patch(
            "homeassistant.components.monoprice.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"], CONFIG
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == CONFIG[CONF_PORT]
    assert result2["data"] == {
        CONF_PORT: CONFIG[CONF_PORT],
        CONF_SOURCES: {"1": CONFIG[CONF_SOURCE_1], "4": CONFIG[CONF_SOURCE_4]},
    }
    assert len(mock_setup_entry.mock_calls) == 1


async def test_form_cannot_connect(hass: HomeAssistant) -> None:
    """Test we handle cannot connect error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with patch(
        "homeassistant.components.monoprice.config_flow.get_monoprice",
        side_effect=SerialException,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"], CONFIG
        )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "cannot_connect"}

    with (
        patch(
            "homeassistant.components.monoprice.config_flow.get_monoprice",
            return_value=True,
        ),
        patch(
            "homeassistant.components.monoprice.async_setup_entry",
            return_value=None,
        ),
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result["flow_id"], CONFIG
        )

    assert result3["type"] is FlowResultType.CREATE_ENTRY


async def test_generic_exception(hass: HomeAssistant) -> None:
    """Test we handle cannot generic exception."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with patch(
        "homeassistant.components.monoprice.config_flow.get_monoprice",
        side_effect=Exception,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"], CONFIG
        )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "unknown"}

    with (
        patch(
            "homeassistant.components.monoprice.config_flow.get_monoprice",
            return_value=True,
        ),
        patch(
            "homeassistant.components.monoprice.async_setup_entry",
            return_value=None,
        ),
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result["flow_id"], CONFIG
        )

    assert result3["type"] is FlowResultType.CREATE_ENTRY


async def test_reconfigure(hass: HomeAssistant) -> None:
    """Test reconfiguring the serial port of an already loaded entry.

    A custom title (anything other than the previous port) is preserved.
    """
    conf = {CONF_PORT: "/test/port", CONF_SOURCES: {"1": "one"}}

    config_entry = MockConfigEntry(domain=DOMAIN, data=conf, title="Mock Title")
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.monoprice.config_flow.get_monoprice",
            return_value=Mock(),
        ),
        patch("homeassistant.components.monoprice.get_monoprice", return_value=Mock()),
        patch(
            "homeassistant.components.monoprice.media_player.async_setup_entry",
            return_value=True,
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        result = await config_entry.start_reconfigure_flow(hass)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reconfigure"

        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PORT: "/test/other_port"}
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_PORT] == "/test/other_port"
    assert config_entry.data[CONF_SOURCES] == {"1": "one"}
    assert config_entry.title == "Mock Title"


@pytest.fixture
async def loaded_entry(hass: HomeAssistant) -> AsyncGenerator[MockConfigEntry]:
    """Expose the port opened by the running entry."""
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_PORT: "/old", CONF_SOURCES: {}})
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.monoprice.get_monoprice",
            side_effect=lambda port: Mock(port=port),
        ),
        patch("homeassistant.components.monoprice.media_player.async_setup_entry"),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        yield entry


async def test_disconnect_during_unload(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    """A submitted port change finishes if the request goes away during unload."""
    entered = asyncio.Event()
    release = asyncio.Event()
    unload_platforms = hass.config_entries.async_unload_platforms_or_raise

    async def slow_unload(entry: MockConfigEntry, platforms: list[Platform]) -> None:
        entered.set()
        await release.wait()
        await unload_platforms(entry, platforms)

    flow = await loaded_entry.start_reconfigure_flow(hass)
    with (
        patch.object(
            hass.config_entries, "async_unload_platforms_or_raise", slow_unload
        ),
        patch("homeassistant.components.monoprice.config_flow.get_monoprice"),
    ):
        request = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                flow["flow_id"], {CONF_PORT: "/new"}
            )
        )
        try:
            await entered.wait()
            assert loaded_entry.state is ConfigEntryState.UNLOAD_IN_PROGRESS
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
        finally:
            release.set()
        await hass.async_block_till_done()

    assert loaded_entry.state is ConfigEntryState.LOADED
    assert loaded_entry.data[CONF_PORT] == "/new"
    assert loaded_entry.runtime_data.client.port == "/new"


async def test_disconnect_during_failed_probe(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    """A failed executor probe puts the old port back after a disconnect."""
    entered = asyncio.Event()
    release = threading.Event()

    def failing_probe(port: str) -> None:
        hass.loop.call_soon_threadsafe(entered.set)
        assert release.wait(10)
        raise SerialException

    flow = await loaded_entry.start_reconfigure_flow(hass)
    with patch(
        "homeassistant.components.monoprice.config_flow.get_monoprice", failing_probe
    ):
        request = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                flow["flow_id"], {CONF_PORT: "/new"}
            )
        )
        try:
            await entered.wait()
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
            assert loaded_entry.state is ConfigEntryState.NOT_LOADED
        finally:
            release.set()
        await hass.async_block_till_done()

    assert loaded_entry.state is ConfigEntryState.LOADED
    assert loaded_entry.data[CONF_PORT] == "/old"
    assert loaded_entry.runtime_data.client.port == "/old"


async def test_reconfigure_updates_auto_title(hass: HomeAssistant) -> None:
    """Test reconfiguring updates the title when it still matches the port."""
    conf = {CONF_PORT: "/test/port", CONF_SOURCES: {"1": "one"}}

    config_entry = MockConfigEntry(domain=DOMAIN, data=conf, title="/test/port")
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.monoprice.config_flow.get_monoprice",
            return_value=Mock(),
        ),
        patch("homeassistant.components.monoprice.get_monoprice", return_value=Mock()),
        patch(
            "homeassistant.components.monoprice.media_player.async_setup_entry",
            return_value=True,
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        result = await config_entry.start_reconfigure_flow(hass)

        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PORT: "/test/other_port"}
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_PORT] == "/test/other_port"
    assert config_entry.title == "/test/other_port"


async def test_reconfigure_same_port(hass: HomeAssistant) -> None:
    """Test reconfiguring to the same port releases it before probing.

    The loaded entry holds the port open exclusively, so probing it again
    without releasing it first would fail even though nothing is wrong.
    """
    conf = {CONF_PORT: "/test/port", CONF_SOURCES: {"1": "one"}}

    config_entry = MockConfigEntry(domain=DOMAIN, data=conf)
    config_entry.add_to_hass(hass)

    with (
        patch("homeassistant.components.monoprice.get_monoprice", return_value=Mock()),
        patch(
            "homeassistant.components.monoprice.media_player.async_setup_entry",
            return_value=True,
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        assert config_entry.state is ConfigEntryState.LOADED

        result = await config_entry.start_reconfigure_flow(hass)

        state_when_probed: ConfigEntryState | None = None

        def _probe(port: str) -> Mock:
            nonlocal state_when_probed
            state_when_probed = config_entry.state
            return Mock()

        with patch(
            "homeassistant.components.monoprice.config_flow.get_monoprice",
            side_effect=_probe,
        ):
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_PORT: "/test/port"}
            )
            await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "reconfigure_successful"
    assert state_when_probed is ConfigEntryState.NOT_LOADED
    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.data[CONF_PORT] == "/test/port"


async def test_reconfigure_releases_probe_connection(hass: HomeAssistant) -> None:
    """Test the entry reloads with a real, exclusively locked serial port.

    The probe connection opened to validate the new port must be released
    before the entry reloads, or reacquiring the port's exclusive lock
    fails and setup errors out.
    """
    initial_fd, initial_slave_fd = pty.openpty()
    new_fd, new_slave_fd = pty.openpty()
    initial_port = os.ttyname(initial_slave_fd)
    new_port = os.ttyname(new_slave_fd)

    conf = {CONF_PORT: initial_port, CONF_SOURCES: {"1": "one"}}
    config_entry = MockConfigEntry(domain=DOMAIN, data=conf)
    config_entry.add_to_hass(hass)

    try:
        with patch(
            "homeassistant.components.monoprice.media_player.async_setup_entry",
            return_value=True,
        ):
            assert await hass.config_entries.async_setup(config_entry.entry_id)
            await hass.async_block_till_done()
            assert config_entry.state is ConfigEntryState.LOADED

            result = await config_entry.start_reconfigure_flow(hass)
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_PORT: new_port}
            )
            await hass.async_block_till_done()

        assert result2["type"] is FlowResultType.ABORT
        assert result2["reason"] == "reconfigure_successful"
        assert config_entry.state is ConfigEntryState.LOADED
        assert config_entry.data[CONF_PORT] == new_port
    finally:
        os.close(initial_fd)
        os.close(initial_slave_fd)
        os.close(new_fd)
        os.close(new_slave_fd)


async def test_reconfigure_unload_failed(hass: HomeAssistant) -> None:
    """Test we abort reconfiguration if the entry cannot be unloaded first."""
    conf = {CONF_PORT: "/test/port", CONF_SOURCES: {"1": "one"}}

    config_entry = MockConfigEntry(domain=DOMAIN, data=conf)
    config_entry.add_to_hass(hass)

    with (
        patch("homeassistant.components.monoprice.get_monoprice", return_value=Mock()),
        patch(
            "homeassistant.components.monoprice.media_player.async_setup_entry",
            return_value=True,
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        result = await config_entry.start_reconfigure_flow(hass)

        with patch.object(hass.config_entries, "async_unload", return_value=False):
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_PORT: "/test/other_port"}
            )

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "reconfigure_unload_failed"
    assert config_entry.data[CONF_PORT] == "/test/port"


async def test_reconfigure_non_recoverable_state(hass: HomeAssistant) -> None:
    """Test we abort instead of raising when the entry is non-recoverable.

    A real unload failure leaves the entry in FAILED_UNLOAD, which is not
    recoverable: calling async_unload() again raises OperationNotAllowed
    instead of returning False.
    """
    conf = {CONF_PORT: "/test/port", CONF_SOURCES: {"1": "one"}}

    config_entry = MockConfigEntry(domain=DOMAIN, data=conf)
    config_entry.add_to_hass(hass)

    with (
        patch("homeassistant.components.monoprice.get_monoprice", return_value=Mock()),
        patch(
            "homeassistant.components.monoprice.media_player.async_setup_entry",
            return_value=True,
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        with patch("homeassistant.components.monoprice.cleanup", side_effect=Exception):
            assert not await hass.config_entries.async_unload(config_entry.entry_id)

        assert config_entry.state is ConfigEntryState.FAILED_UNLOAD

        result = await config_entry.start_reconfigure_flow(hass)
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PORT: "/test/other_port"}
        )

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "reconfigure_unload_failed"


async def test_reconfigure_cannot_connect(hass: HomeAssistant) -> None:
    """Test we handle cannot connect error during reconfiguration."""
    conf = {CONF_PORT: "/test/port", CONF_SOURCES: {"1": "one"}}

    config_entry = MockConfigEntry(domain=DOMAIN, data=conf)
    config_entry.add_to_hass(hass)

    with (
        patch("homeassistant.components.monoprice.get_monoprice", return_value=Mock()),
        patch(
            "homeassistant.components.monoprice.media_player.async_setup_entry",
            return_value=True,
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        result = await config_entry.start_reconfigure_flow(hass)

        with patch(
            "homeassistant.components.monoprice.config_flow.get_monoprice",
            side_effect=SerialException,
        ):
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_PORT: "/test/other_port"}
            )

        assert result2["type"] is FlowResultType.FORM
        assert result2["step_id"] == "reconfigure"
        assert result2["errors"] == {"base": "cannot_connect"}
        assert config_entry.data[CONF_PORT] == "/test/port"

        with patch(
            "homeassistant.components.monoprice.config_flow.get_monoprice",
            return_value=Mock(),
        ):
            result3 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_PORT: "/test/other_port"}
            )
            await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.ABORT
    assert result3["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_PORT] == "/test/other_port"


async def test_reconfigure_generic_exception(hass: HomeAssistant) -> None:
    """Test we handle a generic exception during reconfiguration."""
    conf = {CONF_PORT: "/test/port", CONF_SOURCES: {"1": "one"}}

    config_entry = MockConfigEntry(domain=DOMAIN, data=conf)
    config_entry.add_to_hass(hass)

    with (
        patch("homeassistant.components.monoprice.get_monoprice", return_value=Mock()),
        patch(
            "homeassistant.components.monoprice.media_player.async_setup_entry",
            return_value=True,
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        result = await config_entry.start_reconfigure_flow(hass)

        with patch(
            "homeassistant.components.monoprice.config_flow.get_monoprice",
            side_effect=Exception,
        ):
            result2 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_PORT: "/test/other_port"}
            )

        assert result2["type"] is FlowResultType.FORM
        assert result2["step_id"] == "reconfigure"
        assert result2["errors"] == {"base": "unknown"}
        assert config_entry.data[CONF_PORT] == "/test/port"

        with patch(
            "homeassistant.components.monoprice.config_flow.get_monoprice",
            return_value=Mock(),
        ):
            result3 = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_PORT: "/test/other_port"}
            )
            await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.ABORT
    assert result3["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_PORT] == "/test/other_port"


async def test_options_flow(hass: HomeAssistant) -> None:
    """Test config flow options."""
    conf = {CONF_PORT: "/test/port", CONF_SOURCES: {"4": "four"}}

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data=conf,
    )
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.monoprice.async_setup_entry", return_value=None
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        result = await hass.config_entries.options.async_init(config_entry.entry_id)

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "init"

        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={CONF_SOURCE_1: "one", CONF_SOURCE_4: "", CONF_SOURCE_5: "five"},
        )

        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert config_entry.options[CONF_SOURCES] == {"1": "one", "5": "five"}
