"""Tests for the LibreSync config flow."""

from dataclasses import replace
from unittest.mock import AsyncMock

from aiolibresync import DiscoveredDevice
import pytest
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value

from homeassistant.components.libresync.const import DOMAIN
from homeassistant.config_entries import (
    SOURCE_IGNORE,
    SOURCE_SSDP,
    SOURCE_USER,
    ConfigEntryState,
)
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.ssdp import SsdpServiceInfo

from .conftest import FOUND, HOST, LS9, UDN

pytestmark = pytest.mark.usefixtures("mock_setup_entry")

SSDP_INFO = SsdpServiceInfo(
    ssdp_usn=f"{UDN}::urn:schemas-upnp-org:device:MediaRenderer:1",
    ssdp_st="urn:schemas-upnp-org:device:MediaRenderer:1",
    ssdp_location=f"http://{HOST}:38400/description.xml",
    upnp={"UDN": UDN, "manufacturer": "LibreWireless", "friendlyName": "Stereo"},
)

NEW_HOST = "192.168.1.99"


def _ssdp(location: str) -> SsdpServiceInfo:
    return replace(SSDP_INFO, ssdp_location=location)


@pytest.mark.usefixtures("mock_probe")
async def test_user_flow(hass: HomeAssistant) -> None:
    """Test adding a hub by address, keyed on its UDN."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Stereo"
    assert result["result"].unique_id == UDN
    assert result["data"] == {CONF_HOST: HOST}


@pytest.mark.parametrize(
    ("found", "error"),
    [
        pytest.param(None, "cannot_connect", id="cannot_connect"),
        # The control port answers, but the UPnP service does not.
        pytest.param(DiscoveredDevice(host=HOST, udn=None), "no_identity", id="no_udn"),
        # A description whose UDN element holds only whitespace.
        pytest.param(
            DiscoveredDevice(host=HOST, udn=""), "no_identity", id="empty_udn"
        ),
    ],
)
async def test_user_flow_errors(
    hass: HomeAssistant,
    mock_probe: AsyncMock,
    found: DiscoveredDevice | None,
    error: str,
) -> None:
    """Test a hub that cannot be added, and the recovery."""
    mock_probe.return_value = found
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    mock_probe.return_value = FOUND
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == UDN


@pytest.mark.usefixtures("mock_probe")
async def test_user_flow_already_configured(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the same hub cannot be added twice, and its address is updated."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={CONF_HOST: NEW_HOST}
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == HOST


@pytest.mark.usefixtures("mock_probe")
async def test_user_flow_replaces_ignored_discovery(hass: HomeAssistant) -> None:
    """Test a hub the user ignored can still be added by address."""
    MockConfigEntry(domain=DOMAIN, source=SOURCE_IGNORE, unique_id=UDN).add_to_hass(
        hass
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert [
        (entry.source, entry.unique_id)
        for entry in hass.config_entries.async_entries(DOMAIN)
    ] == [(SOURCE_USER, UDN)]


@pytest.mark.usefixtures("mock_probe_control")
async def test_ssdp_flow(hass: HomeAssistant) -> None:
    """Test a discovered hub is confirmed and keyed on its UDN."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_SSDP}, data=SSDP_INFO
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Stereo"
    assert result["result"].unique_id == UDN
    assert result["data"] == {CONF_HOST: HOST}


async def test_ssdp_already_in_progress(
    hass: HomeAssistant, mock_probe_control: AsyncMock
) -> None:
    """Test a second discovery of a hub being set up is dropped unprobed."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_SSDP}, data=SSDP_INFO
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_SSDP},
        data=replace(SSDP_INFO, ssdp_st="upnp:rootdevice"),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_in_progress"
    mock_probe_control.assert_awaited_once()


async def test_ssdp_known_hub_moved(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_probe_control: AsyncMock,
) -> None:
    """Test a known hub is followed to its new address without being contacted."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_SSDP},
        data=_ssdp(f"http://{NEW_HOST}:38400/description.xml"),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == NEW_HOST
    mock_probe_control.assert_not_awaited()


@pytest.mark.parametrize(
    ("state", "setups"),
    [
        pytest.param(ConfigEntryState.SETUP_RETRY, 1, id="retrying"),
        pytest.param(ConfigEntryState.LOADED, 0, id="loaded"),
    ],
)
async def test_ssdp_known_hub_reloads_when_retrying(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    state: ConfigEntryState,
    setups: int,
) -> None:
    """Test a hub found again at the same address retries a waiting setup."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=UDN, data={CONF_HOST: HOST}, state=state
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_SSDP}, data=SSDP_INFO
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(mock_setup_entry.mock_calls) == setups
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    "discovery",
    [
        _ssdp("http:///description.xml"),
        replace(SSDP_INFO, ssdp_usn="", upnp={"manufacturer": "LibreWireless"}),
    ],
    ids=["no_host", "no_udn"],
)
async def test_ssdp_unusable(
    hass: HomeAssistant, mock_probe_control: AsyncMock, discovery: SsdpServiceInfo
) -> None:
    """Test a discovery with no host or no UDN is dropped."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_SSDP}, data=discovery
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"
    mock_probe_control.assert_not_awaited()


async def test_ssdp_not_a_hub(
    hass: HomeAssistant, mock_probe_control: AsyncMock
) -> None:
    """Test a renderer that does not answer on the control port is dropped."""
    mock_probe_control.return_value = False
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_SSDP}, data=SSDP_INFO
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


async def test_ssdp_ignored_hub_not_contacted(
    hass: HomeAssistant, mock_probe_control: AsyncMock
) -> None:
    """Test a hub the user ignored is dropped before anything is sent to it."""
    MockConfigEntry(domain=DOMAIN, source=SOURCE_IGNORE, unique_id=UDN).add_to_hass(
        hass
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_SSDP}, data=SSDP_INFO
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_probe_control.assert_not_awaited()


@pytest.mark.usefixtures("mock_probe_control", "mock_probe")
async def test_ssdp_dropped_after_manual_add(hass: HomeAssistant) -> None:
    """Test a pending discovery of a hub added by address meanwhile goes away."""
    discovered = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_SSDP}, data=SSDP_INFO
    )
    assert discovered["type"] is FlowResultType.FORM

    manual = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    manual = await hass.config_entries.flow.async_configure(
        manual["flow_id"], {CONF_HOST: HOST}
    )
    assert manual["type"] is FlowResultType.CREATE_ENTRY
    assert manual["result"].unique_id == UDN
    assert hass.config_entries.flow.async_progress() == []


async def test_user_flow_unsupported_hub(
    hass: HomeAssistant, mock_probe: AsyncMock, mock_lssdp: AsyncMock
) -> None:
    """Test a hub on the LS10 module is refused."""
    mock_lssdp.return_value = replace(LS9, module="LS10")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unsupported_hub"
    assert result["description_placeholders"] == {"module": "LS10"}
    mock_lssdp.assert_awaited_once_with(HOST)


@pytest.mark.usefixtures("mock_probe_control")
async def test_ssdp_unsupported_hub(hass: HomeAssistant, mock_lssdp: AsyncMock) -> None:
    """Test a discovered hub on the LS10 module is refused."""
    mock_lssdp.return_value = replace(LS9, module="LS10")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_SSDP}, data=SSDP_INFO
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unsupported_hub"
    mock_lssdp.assert_awaited_once_with(HOST)


@pytest.mark.usefixtures("mock_probe_control")
async def test_ssdp_no_lssdp_answer(hass: HomeAssistant, mock_lssdp: AsyncMock) -> None:
    """Test a hub that does not answer on LSSDP is still offered."""
    mock_lssdp.return_value = None
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_SSDP}, data=SSDP_INFO
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"


async def test_reconfigure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_probe: AsyncMock,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test the address of a hub can be changed, and the entry is reloaded."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_HOST) == HOST

    mock_probe.return_value = replace(FOUND, host=NEW_HOST)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: NEW_HOST}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == {CONF_HOST: NEW_HOST}
    mock_probe.assert_awaited_once_with(NEW_HOST)
    await hass.async_block_till_done()
    mock_setup_entry.assert_awaited_once()


@pytest.mark.parametrize(
    ("found", "error"),
    [
        pytest.param(None, "cannot_connect", id="cannot_connect"),
        pytest.param(DiscoveredDevice(host=HOST, udn=None), "no_identity", id="no_udn"),
    ],
)
async def test_reconfigure_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_probe: AsyncMock,
    found: DiscoveredDevice | None,
    error: str,
) -> None:
    """Test an address that does not answer as a hub, and the recovery."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)

    mock_probe.return_value = found
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: NEW_HOST}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_HOST) == NEW_HOST
    )

    mock_probe.return_value = replace(FOUND, host=NEW_HOST)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: NEW_HOST}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == {CONF_HOST: NEW_HOST}


async def test_reconfigure_another_hub(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_probe: AsyncMock
) -> None:
    """Test an address that answers as another hub is refused."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)

    mock_probe.return_value = replace(
        FOUND, host=NEW_HOST, udn="uuid:00000000-0000-0000-0000-000000000000"
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: NEW_HOST}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert mock_config_entry.data == {CONF_HOST: HOST}


async def test_reconfigure_unsupported_hub(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_probe: AsyncMock,
    mock_lssdp: AsyncMock,
) -> None:
    """Test an address that answers as a hub on the LS10 module is refused."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)

    mock_lssdp.return_value = replace(LS9, module="LS10")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: NEW_HOST}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unsupported_hub"
    assert result["description_placeholders"] == {"module": "LS10"}
    assert mock_config_entry.data == {CONF_HOST: HOST}
    mock_lssdp.assert_awaited_once_with(NEW_HOST)


@pytest.mark.usefixtures("mock_probe_control")
async def test_reconfigure_hub_being_discovered(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_probe: AsyncMock
) -> None:
    """Test an address of another hub, with a discovery pending, is refused."""
    other_udn = "uuid:00000000-0000-0000-0000-000000000000"
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_SSDP},
        data=replace(
            SSDP_INFO,
            ssdp_location=f"http://{NEW_HOST}:38400/description.xml",
            upnp={**SSDP_INFO.upnp, "UDN": other_udn},
        ),
    )
    result = await mock_config_entry.start_reconfigure_flow(hass)

    mock_probe.return_value = replace(FOUND, host=NEW_HOST, udn=other_udn)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: NEW_HOST}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
