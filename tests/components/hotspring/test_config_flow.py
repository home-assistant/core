"""Tests for the Hot Spring config flow."""

import asyncio
import dataclasses
from ipaddress import ip_address
from unittest.mock import MagicMock

from hotspring import (
    HotSpringConnectionError,
    HotSpringError,
    HotSpringSNADetectedError,
    Spa,
    SpaInfo,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value

from homeassistant.components.hotspring.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER, SOURCE_ZEROCONF
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

MOCK_ZEROCONF_DATA = ZeroconfServiceInfo(
    ip_address=ip_address("192.168.1.100"),
    ip_addresses=[ip_address("192.168.1.100")],
    hostname="Watkins_SpaAABBCCDDEEFF.local.",
    name="Watkins_SpaAABBCCDDEEFF._ws._tcp.local.",
    port=80,
    properties={},
    type="_ws._tcp.local.",
)


@pytest.mark.parametrize(
    ("sna_ready", "expected_update_calls"),
    [
        pytest.param(True, 0, id="hna_ready"),
        pytest.param(False, 1, id="lora_down_fallback"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_full_user_flow_implementation(
    hass: HomeAssistant,
    mock_hotspring: MagicMock,
    device_fixture: Spa,
    sna_ready: bool,
    expected_update_calls: int,
) -> None:
    """Test the full manual user flow from start to finish."""
    device_fixture.info.sna_ready = sna_ready
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )

    assert result["step_id"] == "user"
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_HOST: "192.168.1.100"}
    )

    assert result["title"] == "ConnectedSpa_DDEEFF"
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: "192.168.1.100"}
    assert result["result"].unique_id == "AA:BB:CC:DD:EE:FF"
    mock_hotspring.get_device_info.assert_called_once()
    assert mock_hotspring.update.call_count == expected_update_calls


@pytest.mark.usefixtures("mock_hotspring")
async def test_user_device_exists_abort(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test we abort the config flow if Hot Spring spa is already configured."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_HOST: "192.168.1.200"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == "192.168.1.200"


@pytest.mark.parametrize(
    ("failing_method", "sna_ready", "exception", "error_key"),
    [
        pytest.param(
            "get_device_info",
            True,
            HotSpringConnectionError,
            "cannot_connect",
            id="connection_error",
        ),
        pytest.param(
            "get_device_info",
            True,
            HotSpringError,
            "cannot_connect",
            id="generic_error",
        ),
        pytest.param(
            "update",
            False,
            HotSpringSNADetectedError,
            "sna_device",
            id="sna_device",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_errors(
    hass: HomeAssistant,
    mock_hotspring: MagicMock,
    device_fixture: Spa,
    failing_method: str,
    sna_ready: bool,
    exception: type[Exception],
    error_key: str,
) -> None:
    """Test we show user form on error and recover."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )

    assert result["step_id"] == "user"
    assert result["type"] is FlowResultType.FORM

    device_fixture.info.sna_ready = sna_ready
    getattr(mock_hotspring, failing_method).side_effect = exception
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_HOST: "192.168.1.100"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error_key}

    device_fixture.info.sna_ready = True
    getattr(mock_hotspring, failing_method).side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_HOST: "192.168.1.100"}
    )

    assert result["title"] == "ConnectedSpa_DDEEFF"
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: "192.168.1.100"}
    assert result["result"].unique_id == "AA:BB:CC:DD:EE:FF"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_no_mac_address(
    hass: HomeAssistant, mock_hotspring: MagicMock, device_fixture: Spa
) -> None:
    """Test we show user form on missing MAC address and recover."""
    device_fixture.info.root_topic = "unknownTopic123"
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_HOST: "192.168.1.100"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}

    device_fixture.info.root_topic = "mySpaAABBCCDDEEFF"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_HOST: "192.168.1.100"}
    )

    assert result["title"] == "ConnectedSpa_DDEEFF"
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: "192.168.1.100"}
    assert result["result"].unique_id == "AA:BB:CC:DD:EE:FF"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_full_zeroconf_flow_implementation(
    hass: HomeAssistant, mock_hotspring: MagicMock
) -> None:
    """Test the full zeroconf flow from start to finish."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=MOCK_ZEROCONF_DATA,
    )

    assert result["step_id"] == "zeroconf_confirm"
    assert result["type"] is FlowResultType.FORM
    assert result["description_placeholders"] == {"name": "ConnectedSpa_DDEEFF"}
    mock_hotspring.get_device_info.assert_called_once()
    mock_hotspring.update.assert_not_called()

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["title"] == "ConnectedSpa_DDEEFF"
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: "192.168.1.100"}
    assert result["result"].unique_id == "AA:BB:CC:DD:EE:FF"


@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(HotSpringConnectionError, id="connection_error"),
        pytest.param(HotSpringError, id="generic_error"),
    ],
)
async def test_zeroconf_error(
    hass: HomeAssistant,
    mock_hotspring: MagicMock,
    exception: type[Exception],
) -> None:
    """Test we abort zeroconf flow on Hot Spring error."""
    mock_hotspring.get_device_info.side_effect = exception

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=MOCK_ZEROCONF_DATA,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


async def test_zeroconf_sna_device_aborts_without_updating_hna(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hotspring: MagicMock,
    device_fixture: Spa,
) -> None:
    """Test SNA discovery aborts and does not overwrite a configured HNA host."""
    mock_config_entry.add_to_hass(hass)
    device_fixture.info.sna_ready = False
    mock_hotspring.update.side_effect = HotSpringSNADetectedError

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=dataclasses.replace(
            MOCK_ZEROCONF_DATA,
            ip_address=ip_address("192.168.1.200"),
            ip_addresses=[ip_address("192.168.1.200")],
        ),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "sna_device"
    assert mock_config_entry.data[CONF_HOST] == "192.168.1.100"


async def test_zeroconf_device_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hotspring: MagicMock,
) -> None:
    """Test we abort zeroconf flow and update host if already configured."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=dataclasses.replace(
            MOCK_ZEROCONF_DATA,
            ip_address=ip_address("192.168.1.200"),
            ip_addresses=[ip_address("192.168.1.200")],
        ),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == "192.168.1.200"
    mock_hotspring.get_device_info.assert_called_once()
    mock_hotspring.update.assert_not_called()


async def test_zeroconf_same_host_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hotspring: MagicMock,
) -> None:
    """Test zeroconf aborts without probing when host is already configured."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=MOCK_ZEROCONF_DATA,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_hotspring.get_device_info.assert_not_called()
    mock_hotspring.update.assert_not_called()


async def test_zeroconf_already_in_progress(
    hass: HomeAssistant,
    mock_hotspring: MagicMock,
    device_fixture: Spa,
) -> None:
    """Test overlapping zeroconf flows for the same host abort without probing."""
    probe_started = asyncio.Event()
    allow_finish = asyncio.Event()

    async def _slow_get_device_info() -> SpaInfo:
        probe_started.set()
        await allow_finish.wait()
        return device_fixture.info

    mock_hotspring.get_device_info.side_effect = _slow_get_device_info

    first_task = hass.async_create_task(
        hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_ZEROCONF},
            data=MOCK_ZEROCONF_DATA,
        )
    )
    await probe_started.wait()
    mock_hotspring.get_device_info.side_effect = None

    try:
        result2 = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_ZEROCONF},
            data=MOCK_ZEROCONF_DATA,
        )
    finally:
        allow_finish.set()
    result = await first_task

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_in_progress"
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"
    mock_hotspring.get_device_info.assert_called_once()
    mock_hotspring.update.assert_not_called()


@pytest.mark.usefixtures("mock_setup_entry")
async def test_full_reconfigure_flow_success(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hotspring: MagicMock,
) -> None:
    """Test the full reconfigure flow from start to finish."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)

    assert result["step_id"] == "user"
    assert result["type"] is FlowResultType.FORM
    assert result["data_schema"] is not None
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_HOST)
        == "192.168.1.100"
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_HOST: "192.168.1.200"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    assert mock_config_entry.data[CONF_HOST] == "192.168.1.200"


async def test_full_reconfigure_flow_unique_id_mismatch(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hotspring: MagicMock,
    device_fixture: Spa,
) -> None:
    """Test reconfiguration failure when the unique ID changes."""
    mock_config_entry.add_to_hass(hass)
    device_fixture.info.root_topic = "mySpa112233445566"

    result = await mock_config_entry.start_reconfigure_flow(hass)

    assert result["step_id"] == "user"
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_HOST: "192.168.1.200"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_full_reconfigure_flow_connection_error_and_success(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hotspring: MagicMock,
) -> None:
    """Test reconfigure flow with connection error and recovery."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)

    assert result["step_id"] == "user"
    assert result["type"] is FlowResultType.FORM
    assert result["data_schema"] is not None
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_HOST)
        == "192.168.1.100"
    )

    mock_hotspring.get_device_info.side_effect = HotSpringConnectionError
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_HOST: "192.168.1.200"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}
    assert result["data_schema"] is not None
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_HOST)
        == "192.168.1.200"
    )

    mock_hotspring.get_device_info.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_HOST: "192.168.1.200"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_HOST] == "192.168.1.200"
