"""Test the Wyoming config flow."""

from ipaddress import IPv4Address
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion
from wyoming.info import Info

from homeassistant import config_entries
from homeassistant.components.wyoming.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.service_info.hassio import HassioServiceInfo
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from . import EMPTY_INFO, SATELLITE_INFO, STT_INFO, TTS_INFO

ADDON_DISCOVERY = HassioServiceInfo(
    config={
        "addon": "Piper",
        "uri": "tcp://mock-piper:10200",
    },
    name="Piper",
    slug="mock_piper",
    uuid="1234",
)

ZEROCONF_DISCOVERY = ZeroconfServiceInfo(
    ip_address=IPv4Address("127.0.0.1"),
    ip_addresses=[IPv4Address("127.0.0.1")],
    port=12345,
    hostname="localhost",
    type="_wyoming._tcp.local.",
    name="test_zeroconf_name._wyoming._tcp.local.",
    properties={},
)

pytestmark = pytest.mark.usefixtures("mock_setup_entry")


async def test_form_stt(hass: HomeAssistant, mock_setup_entry: AsyncMock) -> None:
    """Test we get the form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None

    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=STT_INFO,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "host": "1.1.1.1",
                "port": 1234,
            },
        )
        await hass.async_block_till_done()

    # pylint: disable-next=home-assistant-tests-config-flow-unique-id
    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "Test ASR"
    assert result2["data"] == {
        "host": "1.1.1.1",
        "port": 1234,
    }
    assert len(mock_setup_entry.mock_calls) == 1


async def test_form_tts(hass: HomeAssistant, mock_setup_entry: AsyncMock) -> None:
    """Test we get the form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None

    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=TTS_INFO,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "host": "1.1.1.1",
                "port": 1234,
            },
        )
        await hass.async_block_till_done()

    # pylint: disable-next=home-assistant-tests-config-flow-unique-id
    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "Test TTS"
    assert result2["data"] == {
        "host": "1.1.1.1",
        "port": 1234,
    }
    assert len(mock_setup_entry.mock_calls) == 1


async def test_form_cannot_connect(hass: HomeAssistant) -> None:
    """Test we handle cannot connect error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=None,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "host": "1.1.1.1",
                "port": 1234,
            },
        )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "cannot_connect"}

    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=STT_INFO,
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "host": "1.1.1.1",
                "port": 1234,
            },
        )

    assert result3["type"] is FlowResultType.CREATE_ENTRY


async def test_no_supported_services(hass: HomeAssistant) -> None:
    """Test we handle no supported services error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=EMPTY_INFO,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "host": "1.1.1.1",
                "port": 1234,
            },
        )

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "no_services"


@pytest.mark.parametrize("info", [STT_INFO, TTS_INFO])
async def test_hassio_addon_discovery(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    snapshot: SnapshotAssertion,
    info: Info,
) -> None:
    """Test config flow initiated by Supervisor."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        data=ADDON_DISCOVERY,
        context={"source": config_entries.SOURCE_HASSIO},
    )

    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "hassio_confirm"
    assert result.get("description_placeholders") == {"addon": "Piper"}

    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=info,
    ) as mock_wyoming:
        result2 = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result2.get("type") is FlowResultType.CREATE_ENTRY
    assert result2 == snapshot

    assert len(mock_setup_entry.mock_calls) == 1
    assert len(mock_wyoming.mock_calls) == 1


async def test_hassio_addon_already_configured(hass: HomeAssistant) -> None:
    """Test we abort discovery if the add-on is already configured."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "mock-piper", "port": 10200},
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        data=ADDON_DISCOVERY,
        context={"source": config_entries.SOURCE_HASSIO},
    )
    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "already_configured"
    assert entry.unique_id == "1234"


async def test_hassio_addon_cannot_connect(hass: HomeAssistant) -> None:
    """Test we handle cannot connect error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        data=ADDON_DISCOVERY,
        context={"source": config_entries.SOURCE_HASSIO},
    )

    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=None,
    ):
        result2 = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result2.get("type") is FlowResultType.FORM
    assert result2.get("errors") == {"base": "cannot_connect"}

    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=TTS_INFO,
    ):
        result3 = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result3.get("type") is FlowResultType.CREATE_ENTRY


async def test_hassio_addon_no_supported_services(hass: HomeAssistant) -> None:
    """Test we handle no supported services error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        data=ADDON_DISCOVERY,
        context={"source": config_entries.SOURCE_HASSIO},
    )

    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=EMPTY_INFO,
    ):
        result2 = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result2.get("type") is FlowResultType.ABORT
    assert result2.get("reason") == "no_services"


async def test_zeroconf_discovery(
    hass: HomeAssistant, snapshot: SnapshotAssertion
) -> None:
    """Test config flow initiated by Supervisor."""
    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=SATELLITE_INFO,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            data=ZEROCONF_DISCOVERY,
            context={"source": config_entries.SOURCE_ZEROCONF},
        )

    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "zeroconf_confirm"
    assert result.get("description_placeholders") == {
        "name": SATELLITE_INFO.satellite.name
    }

    result2 = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result2.get("type") is FlowResultType.CREATE_ENTRY
    assert result2 == snapshot


async def test_zeroconf_discovery_no_port(
    hass: HomeAssistant, snapshot: SnapshotAssertion
) -> None:
    """Test discovery when the zeroconf service does not have a port."""
    with (
        patch(
            "homeassistant.components.wyoming.data.load_wyoming_info",
            return_value=SATELLITE_INFO,
        ),
        patch.object(ZEROCONF_DISCOVERY, "port", None),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            data=ZEROCONF_DISCOVERY,
            context={"source": config_entries.SOURCE_ZEROCONF},
        )

    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "no_port"


async def test_zeroconf_discovery_no_services(
    hass: HomeAssistant, snapshot: SnapshotAssertion
) -> None:
    """Test discovery when there are no supported services on the client."""
    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=Info(),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            data=ZEROCONF_DISCOVERY,
            context={"source": config_entries.SOURCE_ZEROCONF},
        )

    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "no_services"


async def test_zeroconf_discovery_already_configured(
    hass: HomeAssistant, snapshot: SnapshotAssertion
) -> None:
    """Test config flow initiated by Supervisor."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "127.0.0.1", "port": 12345},
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=SATELLITE_INFO,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            data=ZEROCONF_DISCOVERY,
            context={"source": config_entries.SOURCE_ZEROCONF},
        )

    assert result.get("type") is FlowResultType.ABORT
    assert entry.unique_id == "test_zeroconf_name._wyoming._tcp.local._Test Satellite"


@pytest.mark.parametrize(
    "data",
    [
        pytest.param({"host": "192.168.1.5", "port": 12345}, id="new_host"),
        pytest.param({"host": "127.0.0.1", "port": 10300}, id="new_port"),
    ],
)
async def test_zeroconf_discovery_updates_host(
    hass: HomeAssistant, data: dict[str, Any]
) -> None:
    """Test discovery moves a configured service to its new address."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=data,
        unique_id="test_zeroconf_name._wyoming._tcp.local._Test Satellite",
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=SATELLITE_INFO,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            data=ZEROCONF_DISCOVERY,
            context={"source": config_entries.SOURCE_ZEROCONF},
        )

    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "already_configured"
    assert entry.data == {"host": "127.0.0.1", "port": 12345}


async def test_zeroconf_discovery_keeps_host_used_by_other_entry(
    hass: HomeAssistant,
) -> None:
    """Test discovery doesn't move an entry onto another entry's address."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "192.168.1.5", "port": 12345},
        unique_id="test_zeroconf_name._wyoming._tcp.local._Test Satellite",
    )
    entry.add_to_hass(hass)
    other_entry = MockConfigEntry(
        domain=DOMAIN, data={"host": "127.0.0.1", "port": 12345}
    )
    other_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=SATELLITE_INFO,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            data=ZEROCONF_DISCOVERY,
            context={"source": config_entries.SOURCE_ZEROCONF},
        )

    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "already_configured"
    assert entry.data == {"host": "192.168.1.5", "port": 12345}
    assert other_entry.data == {"host": "127.0.0.1", "port": 12345}
    assert other_entry.unique_id is None


async def test_zeroconf_discovery_updates_host_of_loaded_entry(
    hass: HomeAssistant,
    stt_config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test discovery of a loaded entry leaves the reload to its update listener."""
    hass.config_entries.async_update_entry(
        stt_config_entry, unique_id="test_zeroconf_name._wyoming._tcp.local._Test ASR"
    )
    await hass.config_entries.async_setup(stt_config_entry.entry_id)
    update_listener = AsyncMock()
    stt_config_entry.add_update_listener(update_listener)

    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=STT_INFO,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            data=ZEROCONF_DISCOVERY,
            context={"source": config_entries.SOURCE_ZEROCONF},
        )
        await hass.async_block_till_done()

    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "already_configured"
    assert stt_config_entry.data == {"host": "127.0.0.1", "port": 12345}
    assert stt_config_entry.state is ConfigEntryState.LOADED
    assert len(update_listener.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1
    assert "has an update listener" not in caplog.text


async def test_zeroconf_discovery_retries_entry_at_new_host(
    hass: HomeAssistant,
    stt_config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test discovery of an entry in setup retry reloads it at the new address."""
    hass.config_entries.async_update_entry(
        stt_config_entry, unique_id="test_zeroconf_name._wyoming._tcp.local._Test ASR"
    )
    hosts: list[tuple[str, int]] = []

    async def setup_entry(hass: HomeAssistant, entry: MockConfigEntry) -> None:
        hosts.append((entry.data["host"], entry.data["port"]))
        if entry.data["host"] == "1.2.3.4":
            raise ConfigEntryNotReady

    mock_setup_entry.side_effect = setup_entry
    await hass.config_entries.async_setup(stt_config_entry.entry_id)
    assert stt_config_entry.state is ConfigEntryState.SETUP_RETRY

    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=STT_INFO,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            data=ZEROCONF_DISCOVERY,
            context={"source": config_entries.SOURCE_ZEROCONF},
        )
        await hass.async_block_till_done()

    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "already_configured"
    assert stt_config_entry.data == {"host": "127.0.0.1", "port": 12345}
    assert stt_config_entry.state is ConfigEntryState.LOADED
    assert hosts == [("1.2.3.4", 1234), ("127.0.0.1", 12345)]


async def test_bad_config_entry(hass: HomeAssistant) -> None:
    """Test we can continue if a config entry is missing info."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},  # no host/port
    )
    entry.add_to_hass(hass)

    # hassio
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        data=ADDON_DISCOVERY,
        context={"source": config_entries.SOURCE_HASSIO},
    )
    assert result.get("type") is FlowResultType.FORM

    # zeroconf
    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=SATELLITE_INFO,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            data=ZEROCONF_DISCOVERY,
            context={"source": config_entries.SOURCE_ZEROCONF},
        )
        assert result.get("type") is FlowResultType.FORM


@pytest.mark.parametrize(
    "user_input",
    [
        pytest.param({"host": "1.1.1.1", "port": 4321}, id="new_host_port"),
        pytest.param({"host": "1.2.3.4", "port": 1234}, id="unchanged"),
    ],
)
async def test_reconfigure(
    hass: HomeAssistant,
    stt_config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
    user_input: dict[str, Any],
) -> None:
    """Test reconfiguring the host and port of an entry that is not loaded."""
    result = await stt_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=STT_INFO,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert stt_config_entry.data == user_input
    assert stt_config_entry.state is ConfigEntryState.LOADED
    assert len(mock_setup_entry.mock_calls) == 1


async def test_reconfigure_with_update_listener(
    hass: HomeAssistant,
    stt_config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test reconfiguring a loaded entry leaves the reload to its update listener."""
    await hass.config_entries.async_setup(stt_config_entry.entry_id)
    update_listener = AsyncMock()
    stt_config_entry.add_update_listener(update_listener)

    result = await stt_config_entry.start_reconfigure_flow(hass)
    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=STT_INFO,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"host": "1.1.1.1", "port": 4321}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert stt_config_entry.data == {"host": "1.1.1.1", "port": 4321}
    assert stt_config_entry.state is ConfigEntryState.LOADED
    assert len(update_listener.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1
    assert "has an update listener" not in caplog.text


@pytest.mark.parametrize(
    ("info", "error"),
    [
        pytest.param(None, "cannot_connect", id="cannot_connect"),
        pytest.param(EMPTY_INFO, "no_services", id="no_services"),
    ],
)
async def test_reconfigure_errors(
    hass: HomeAssistant,
    stt_config_entry: MockConfigEntry,
    info: Info | None,
    error: str,
) -> None:
    """Test errors during reconfiguration and recovering from them."""
    result = await stt_config_entry.start_reconfigure_flow(hass)

    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=info,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"host": "1.1.1.1", "port": 4321}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=STT_INFO,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"host": "1.1.1.1", "port": 4321}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert stt_config_entry.data == {"host": "1.1.1.1", "port": 4321}


async def test_reconfigure_already_configured(
    hass: HomeAssistant, stt_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring to the endpoint of another entry aborts."""
    MockConfigEntry(domain=DOMAIN, data={"host": "1.1.1.1", "port": 4321}).add_to_hass(
        hass
    )

    result = await stt_config_entry.start_reconfigure_flow(hass)
    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        return_value=STT_INFO,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"host": "1.1.1.1", "port": 4321}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert stt_config_entry.data == {"host": "1.2.3.4", "port": 1234}


async def test_reconfigure_already_configured_during_connect(
    hass: HomeAssistant, stt_config_entry: MockConfigEntry
) -> None:
    """Test an entry claiming the endpoint during the connection check aborts."""

    async def add_entry_and_load_info(*args: Any, **kwargs: Any) -> Info:
        # Simulates a concurrent flow saving the same endpoint while we connect
        MockConfigEntry(
            domain=DOMAIN, data={"host": "1.1.1.1", "port": 4321}
        ).add_to_hass(hass)
        return STT_INFO

    result = await stt_config_entry.start_reconfigure_flow(hass)
    with patch(
        "homeassistant.components.wyoming.data.load_wyoming_info",
        side_effect=add_entry_and_load_info,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"host": "1.1.1.1", "port": 4321}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert stt_config_entry.data == {"host": "1.2.3.4", "port": 1234}
