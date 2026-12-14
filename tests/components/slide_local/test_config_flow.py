"""Test the slide_local config flow."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from ipaddress import ip_address
from typing import Any
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from goslideapi.goslideapi import (
    AuthenticationFailed,
    ClientConnectionError,
    ClientTimeoutError,
    DigestAuthCalcError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.cover import CoverState
from homeassistant.components.slide_local.const import CONF_INVERT_POSITION, DOMAIN
from homeassistant.config_entries import (
    SOURCE_HOMEKIT,
    SOURCE_IGNORE,
    SOURCE_USER,
    SOURCE_ZEROCONF,
    ConfigEntryState,
)
from homeassistant.const import (
    CONF_API_VERSION,
    CONF_HOST,
    CONF_MAC,
    CONF_PASSWORD,
    STATE_UNAVAILABLE,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from homeassistant.helpers.translation import async_get_translations

from . import get_data, setup_platform
from .const import HOST

MOCK_ZEROCONF_DATA = ZeroconfServiceInfo(
    ip_address=ip_address("127.0.0.2"),
    ip_addresses=[ip_address("127.0.0.2")],
    hostname="Slide-1234567890AB.local.",
    name="Slide-1234567890AB._http._tcp.local.",
    port=80,
    properties={
        "id": "slide-1234567890AB",
        "arch": "esp32",
        "app": "slide",
        "fw_version": "2.0.0-1683059251",
        "fw_id": "20230502-202745",
    },
    type="mock_type",
)

MOCK_HOMEKIT_DATA = ZeroconfServiceInfo(
    ip_address=ip_address("127.0.0.2"),
    ip_addresses=[ip_address("127.0.0.2")],
    hostname="Slide-1234567890AB.local.",
    name="Slide-1234567890AB._hap._tcp.local.",
    port=9000,
    properties={
        "c#": "1",
        "ff": "0",
        "id": "72:14:B5:55:8A:33",
        "md": "Slide",
        "pv": "1.1",
        "s#": "1",
        "sf": "1",
        "ci": "14",
    },
    type="_hap._tcp.local.",
)

DISCOVERY_PARAMS = pytest.mark.parametrize(
    ("source", "discovery_info"),
    [
        pytest.param(SOURCE_ZEROCONF, MOCK_ZEROCONF_DATA, id="zeroconf"),
        pytest.param(SOURCE_HOMEKIT, MOCK_HOMEKIT_DATA, id="homekit"),
    ],
)


async def test_user(
    hass: HomeAssistant, mock_slide_api: AsyncMock, mock_setup_entry: AsyncMock
) -> None:
    """Test we get the form."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: HOST,
            CONF_PASSWORD: "pwd",
        },
    )

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == HOST
    assert result2["data"][CONF_HOST] == HOST
    assert result2["data"][CONF_PASSWORD] == "pwd"
    assert result2["data"][CONF_API_VERSION] == 2
    assert result2["result"].unique_id == "12:34:56:78:90:ab"
    assert not result2["options"][CONF_INVERT_POSITION]
    assert len(mock_setup_entry.mock_calls) == 1


async def test_user_api_1(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test we get the form."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    mock_slide_api.slide_info.side_effect = [
        None,
        get_data(),
    ]

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: HOST,
            CONF_PASSWORD: "pwd",
        },
    )

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == HOST
    assert result2["data"][CONF_HOST] == HOST
    assert result2["data"][CONF_PASSWORD] == "pwd"
    assert result2["data"][CONF_API_VERSION] == 1
    assert result2["result"].unique_id == "12:34:56:78:90:ab"
    assert not result2["options"][CONF_INVERT_POSITION]
    assert len(mock_setup_entry.mock_calls) == 1


async def test_user_api_error(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test we get the form."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    mock_slide_api.slide_info.side_effect = [None, None]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: HOST,
            CONF_PASSWORD: "pwd",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"]["base"] == "unknown"

    mock_slide_api.slide_info.side_effect = [
        None,
        get_data(),
    ]

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: HOST,
            CONF_PASSWORD: "pwd",
        },
    )

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == HOST
    assert result2["data"][CONF_HOST] == HOST
    assert result2["data"][CONF_PASSWORD] == "pwd"
    assert result2["data"][CONF_API_VERSION] == 1
    assert result2["result"].unique_id == "12:34:56:78:90:ab"
    assert not result2["options"][CONF_INVERT_POSITION]
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (ClientConnectionError, "cannot_connect"),
        (ClientTimeoutError, "cannot_connect"),
        (AuthenticationFailed, "invalid_auth"),
        (DigestAuthCalcError, "invalid_auth"),
        (Exception, "unknown"),
    ],
)
async def test_api_1_exceptions(
    hass: HomeAssistant,
    exception: Exception,
    error: str,
    mock_slide_api: AsyncMock,
) -> None:
    """Test we can handle Form exceptions for api 1."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    mock_slide_api.slide_info.side_effect = [None, exception]

    # tests with connection error
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: HOST,
            CONF_PASSWORD: "pwd",
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"]["base"] == error

    # tests with all provided
    mock_slide_api.slide_info.side_effect = [
        None,
        get_data(),
    ]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: HOST,
            CONF_PASSWORD: "pwd",
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (ClientConnectionError, "cannot_connect"),
        (ClientTimeoutError, "cannot_connect"),
        (AuthenticationFailed, "invalid_auth"),
        (DigestAuthCalcError, "invalid_auth"),
        (Exception, "unknown"),
    ],
)
async def test_api_2_exceptions(
    hass: HomeAssistant,
    exception: Exception,
    error: str,
    mock_slide_api: AsyncMock,
) -> None:
    """Test we can handle Form exceptions for api 2."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    mock_slide_api.slide_info.side_effect = exception

    # tests with connection error
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: HOST,
            CONF_PASSWORD: "pwd",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"]["base"] == error

    # tests with all provided
    mock_slide_api.slide_info.side_effect = None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: HOST,
            CONF_PASSWORD: "pwd",
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_abort_if_already_setup(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
) -> None:
    """Test we abort if the device is already setup."""

    MockConfigEntry(domain=DOMAIN, unique_id="12:34:56:78:90:ab").add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: HOST,
            CONF_PASSWORD: "pwd",
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reconfigure(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: AsyncMock,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test reconfigure flow options."""

    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "127.0.0.3",
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert len(mock_setup_entry.mock_calls) == 1

    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert entry
    assert entry.data[CONF_HOST] == "127.0.0.3"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_api_v1_uses_saved_password(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfiguration uses the stored API v1 password."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, CONF_API_VERSION: 1, CONF_PASSWORD: "pwd"},
    )
    mock_slide_api.slide_info.side_effect = [None, get_data()]

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.3"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    mock_slide_api.slide_add.assert_awaited_with("127.0.0.3", "pwd", 1)
    assert mock_config_entry.data[CONF_HOST] == "127.0.0.3"
    assert mock_config_entry.data[CONF_API_VERSION] == 1
    assert mock_config_entry.data[CONF_PASSWORD] == "pwd"


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        pytest.param(ClientConnectionError, "cannot_connect", id="connection"),
        pytest.param(ClientTimeoutError, "cannot_connect", id="timeout"),
        pytest.param(AuthenticationFailed, "invalid_auth", id="authentication"),
        pytest.param(DigestAuthCalcError, "invalid_auth", id="digest"),
        pytest.param(Exception, "unknown", id="unexpected"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_api_v1_error_recovery(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: type[Exception],
    error: str,
) -> None:
    """Test reconfiguration errors and recovery with the saved password."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, CONF_API_VERSION: 1, CONF_PASSWORD: "pwd"},
    )
    mock_slide_api.slide_info.side_effect = [None, exception]

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.3"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": error}
    assert mock_config_entry.data[CONF_HOST] == HOST

    mock_slide_api.slide_info.side_effect = [None, get_data()]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.3"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    mock_slide_api.slide_add.assert_awaited_with("127.0.0.3", "pwd", 1)
    assert mock_config_entry.data[CONF_HOST] == "127.0.0.3"
    assert mock_config_entry.data[CONF_PASSWORD] == "pwd"


async def test_reconfigure_mac_mismatch(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the reconfigure mismatch message identifies both devices."""
    mock_config_entry.add_to_hass(hass)
    mock_slide_api.slide_info.return_value = {**get_data(), "mac": "112233445566"}

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.3"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert result["description_placeholders"] == {
        "host": "127.0.0.3",
        "expected_mac": "12:34:56:78:90:ab",
        "mac": "11:22:33:44:55:66",
    }
    translations = await async_get_translations(hass, "en", "config", {DOMAIN})
    assert translations[f"component.{DOMAIN}.config.abort.unique_id_mismatch"].format(
        **result["description_placeholders"]
    ) == (
        "The device at 127.0.0.3 returned MAC address 11:22:33:44:55:66, "
        "but the configured MAC address is 12:34:56:78:90:ab."
    )
    assert mock_config_entry.data[CONF_HOST] == HOST


@DISCOVERY_PARAMS
@pytest.mark.usefixtures("mock_setup_entry")
async def test_zeroconf(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    source: str,
    discovery_info: ZeroconfServiceInfo,
) -> None:
    """Test starting a flow from discovery."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source}, data=discovery_info
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "127.0.0.2"
    assert result["data"][CONF_HOST] == "127.0.0.2"
    assert not result["options"][CONF_INVERT_POSITION]
    assert result["result"].unique_id == "12:34:56:78:90:ab"


@DISCOVERY_PARAMS
async def test_discovery_rejects_new_api_v1_entry(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    source: str,
    discovery_info: ZeroconfServiceInfo,
) -> None:
    """Test a newly discovered API v1 device requires manual setup."""
    mock_slide_api.slide_info.side_effect = [None, get_data()]

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source}, data=discovery_info
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "discovery_api_v1"
    assert result["description_placeholders"] == {"host": HOST}
    assert not hass.config_entries.async_entries(DOMAIN)


@DISCOVERY_PARAMS
@pytest.mark.usefixtures("mock_setup_entry")
async def test_zeroconf_duplicate_entry(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    source: str,
    discovery_info: ZeroconfServiceInfo,
) -> None:
    """Test starting a flow from discovery."""

    MockConfigEntry(
        domain=DOMAIN, data={CONF_HOST: HOST}, unique_id="12:34:56:78:90:ab"
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source}, data=discovery_info
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_slide_api.slide_info.assert_not_awaited()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert entries[0].data[CONF_HOST] == HOST


@DISCOVERY_PARAMS
async def test_discovery_ignored_without_probe(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    source: str,
    discovery_info: ZeroconfServiceInfo,
) -> None:
    """Test ignored entries are not probed during discovery."""
    MockConfigEntry(
        domain=DOMAIN, unique_id="12:34:56:78:90:ab", source=SOURCE_IGNORE
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source}, data=discovery_info
    )

    assert result["reason"] == "already_configured"
    mock_slide_api.slide_info.assert_not_awaited()


@DISCOVERY_PARAMS
@pytest.mark.usefixtures("mock_setup_entry")
async def test_zeroconf_update_duplicate_entry(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    source: str,
    discovery_info: ZeroconfServiceInfo,
) -> None:
    """Test updating an existing entry from discovery."""

    MockConfigEntry(
        domain=DOMAIN, data={CONF_HOST: "127.0.0.3"}, unique_id="12:34:56:78:90:ab"
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source}, data=discovery_info
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"

    entries = hass.config_entries.async_entries(DOMAIN)
    assert entries[0].data[CONF_HOST] == HOST


@DISCOVERY_PARAMS
@pytest.mark.usefixtures("mock_setup_entry")
async def test_discovery_updates_api_v1_entry(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    source: str,
    discovery_info: ZeroconfServiceInfo,
) -> None:
    """Test rediscovery authenticates with the stored API v1 password."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="12:34:56:78:90:ab",
        data={
            CONF_HOST: "127.0.0.3",
            CONF_API_VERSION: 1,
            CONF_PASSWORD: "device-code",
        },
    )
    entry.add_to_hass(hass)
    mock_slide_api.slide_info.side_effect = [None, get_data()]

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source}, data=discovery_info
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == HOST
    mock_slide_api.slide_add.assert_awaited_with(HOST, "device-code", 1)


@DISCOVERY_PARAMS
@pytest.mark.parametrize(
    ("responses", "expected_calls"),
    [
        pytest.param([ClientConnectionError, get_data()], 2, id="connection-error"),
        pytest.param([None, None, get_data()], 3, id="empty-response"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_discovery_retries_transient_failure(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    source: str,
    discovery_info: ZeroconfServiceInfo,
    responses: list[Any],
    expected_calls: int,
) -> None:
    """Test a discovered address is updated only after a successful retry."""
    mock_config_entry.add_to_hass(hass)
    discovery_info = replace(
        discovery_info,
        ip_address=ip_address("127.0.0.3"),
        ip_addresses=[ip_address("127.0.0.3")],
    )
    mock_slide_api.slide_info.side_effect = responses

    async def wait_for_retry(delay: float) -> None:
        assert mock_config_entry.data[CONF_HOST] == HOST

    with patch(
        "homeassistant.components.slide_local.config_flow.sleep",
        side_effect=wait_for_retry,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}, data=discovery_info
        )

    assert result["reason"] == "already_configured"
    assert mock_slide_api.slide_info.await_count == expected_calls
    assert mock_config_entry.data[CONF_HOST] == "127.0.0.3"


@DISCOVERY_PARAMS
@pytest.mark.usefixtures("mock_setup_entry")
async def test_discovery_retries_are_bounded(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    source: str,
    discovery_info: ZeroconfServiceInfo,
) -> None:
    """Test a failed candidate is never saved after all retries."""
    mock_config_entry.add_to_hass(hass)
    discovery_info = replace(
        discovery_info,
        ip_address=ip_address("127.0.0.3"),
        ip_addresses=[ip_address("127.0.0.3")],
    )
    mock_slide_api.slide_info.side_effect = ClientConnectionError

    with patch(
        "homeassistant.components.slide_local.config_flow.sleep",
        new_callable=AsyncMock,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}, data=discovery_info
        )

    assert result["reason"] == "discovery_connection_failed"
    assert mock_slide_api.slide_info.await_count == 3
    assert mock_config_entry.data[CONF_HOST] == HOST


@DISCOVERY_PARAMS
@pytest.mark.usefixtures("mock_setup_entry")
async def test_discovery_stops_retrying_when_host_changes(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    source: str,
    discovery_info: ZeroconfServiceInfo,
) -> None:
    """Test a retry does not overwrite an address updated during the delay."""
    mock_config_entry.add_to_hass(hass)
    discovery_info = replace(
        discovery_info,
        ip_address=ip_address("127.0.0.3"),
        ip_addresses=[ip_address("127.0.0.3")],
    )
    mock_slide_api.slide_info.side_effect = ClientConnectionError

    async def update_host(delay: float) -> None:
        hass.config_entries.async_update_entry(
            mock_config_entry,
            data={**mock_config_entry.data, CONF_HOST: "127.0.0.4"},
        )

    with patch(
        "homeassistant.components.slide_local.config_flow.sleep",
        side_effect=update_host,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}, data=discovery_info
        )

    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == "127.0.0.4"
    mock_slide_api.slide_info.assert_awaited_once_with("127.0.0.3")


@DISCOVERY_PARAMS
@pytest.mark.usefixtures("mock_setup_entry")
async def test_discovery_does_not_overwrite_host_changed_during_probe(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    source: str,
    discovery_info: ZeroconfServiceInfo,
) -> None:
    """Test a successful probe does not overwrite a newer host update."""
    mock_config_entry.add_to_hass(hass)
    started = asyncio.Event()
    release = asyncio.Event()

    async def slide_info(host: str) -> dict[str, Any]:
        started.set()
        await release.wait()
        return get_data()

    mock_slide_api.slide_info.side_effect = slide_info
    discovery_info = replace(
        discovery_info,
        ip_address=ip_address("127.0.0.3"),
        ip_addresses=[ip_address("127.0.0.3")],
    )
    pending = asyncio.create_task(
        hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}, data=discovery_info
        )
    )
    await started.wait()
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_HOST: "127.0.0.4"}
    )
    release.set()

    assert (await pending)["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == "127.0.0.4"


@DISCOVERY_PARAMS
@pytest.mark.usefixtures("mock_setup_entry")
async def test_same_host_discovery_does_not_cancel_new_address_probe(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    source: str,
    discovery_info: ZeroconfServiceInfo,
) -> None:
    """Test rediscovery of the old address does not cancel a new address probe."""
    mock_config_entry.add_to_hass(hass)
    started = asyncio.Event()
    release = asyncio.Event()

    async def slide_info(host: str) -> dict[str, Any]:
        started.set()
        await release.wait()
        return get_data()

    mock_slide_api.slide_info.side_effect = slide_info
    new_address = replace(
        discovery_info,
        ip_address=ip_address("127.0.0.3"),
        ip_addresses=[ip_address("127.0.0.3")],
    )
    pending = asyncio.create_task(
        hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}, data=new_address
        )
    )
    await started.wait()
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source}, data=discovery_info
    )
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == HOST

    release.set()
    assert (await pending)["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == "127.0.0.3"
    mock_slide_api.slide_info.assert_awaited_once_with("127.0.0.3")


@DISCOVERY_PARAMS
@pytest.mark.parametrize(
    ("first", "second", "expected_host"),
    [
        pytest.param("older", "newer", HOST, id="older-completes-first"),
        pytest.param("newer", "older", "127.0.0.4", id="newer-completes-first"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_newer_discovery_supersedes_older_probe(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    source: str,
    discovery_info: ZeroconfServiceInfo,
    first: str,
    second: str,
    expected_host: str,
) -> None:
    """Test a newer candidate supersedes an older probe in either completion order."""
    mock_config_entry.add_to_hass(hass)
    older_started = asyncio.Event()
    newer_started = asyncio.Event()
    release_older = asyncio.Event()
    release_newer = asyncio.Event()
    events = {
        "127.0.0.3": (older_started, release_older),
        "127.0.0.4": (newer_started, release_newer),
    }

    async def slide_info(host: str) -> dict[str, Any]:
        start, unblock = events[host]
        start.set()
        await unblock.wait()
        return get_data()

    mock_slide_api.slide_info.side_effect = slide_info
    older_info = replace(
        discovery_info,
        ip_address=ip_address("127.0.0.3"),
        ip_addresses=[ip_address("127.0.0.3")],
    )
    newer_info = replace(
        discovery_info,
        ip_address=ip_address("127.0.0.4"),
        ip_addresses=[ip_address("127.0.0.4")],
    )
    older = asyncio.create_task(
        hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}, data=older_info
        )
    )
    await older_started.wait()
    newer = asyncio.create_task(
        hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}, data=newer_info
        )
    )
    await newer_started.wait()
    releases = {"older": release_older, "newer": release_newer}
    flows = {"older": older, "newer": newer}
    releases[first].set()
    assert (await flows[first])["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == expected_host

    releases[second].set()
    assert (await flows[second])["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == "127.0.0.4"


@DISCOVERY_PARAMS
async def test_zeroconf_mac_mismatch_does_not_update_entry(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    source: str,
    discovery_info: ZeroconfServiceInfo,
) -> None:
    """Test mismatched discovery leaves a working entry unchanged and available."""
    await setup_platform(hass, mock_config_entry, [Platform.COVER])
    assert hass.states.get("cover.slide_bedroom").state == CoverState.OPEN

    mock_slide_api.slide_info.return_value = {
        **get_data(),
        "mac": "112233445566",
    }
    discovery_info = replace(
        discovery_info,
        ip_address=ip_address("127.0.0.3"),
        ip_addresses=[ip_address("127.0.0.3")],
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source}, data=discovery_info
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "discovered_mac_mismatch"
    assert result["description_placeholders"] == {
        "ip": "127.0.0.3",
        "discovered_mac": "12:34:56:78:90:ab",
        "mac": "11:22:33:44:55:66",
    }
    translations = await async_get_translations(hass, "en", "config", {DOMAIN})
    assert translations[
        f"component.{DOMAIN}.config.abort.discovered_mac_mismatch"
    ].format(**result["description_placeholders"]) == (
        "The device at 127.0.0.3 returned MAC address 11:22:33:44:55:66, "
        "but discovery reported MAC address 12:34:56:78:90:ab."
    )
    assert mock_config_entry.data[CONF_HOST] == HOST
    assert hass.states.get("cover.slide_bedroom").state == CoverState.OPEN


@DISCOVERY_PARAMS
async def test_discovery_recovers_entry_after_ip_reassignment(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    source: str,
    discovery_info: ZeroconfServiceInfo,
) -> None:
    """Test a reassigned IP does not attach the wrong device to an entry."""
    data_a = {**get_data(), "device_name": "Slide A"}
    data_b = {**get_data(), "mac": "112233445566", "device_name": "Slide B"}
    responses = {"127.0.0.2": data_a, "127.0.0.3": data_b}
    mock_slide_api.slide_info.side_effect = lambda host: responses[host].copy()

    entry_a = mock_config_entry
    entry_b = MockConfigEntry(
        domain=DOMAIN,
        unique_id="11:22:33:44:55:66",
        data={**entry_a.data, CONF_MAC: "11:22:33:44:55:66"},
        options=dict(entry_a.options),
    )
    await setup_platform(hass, entry_a, [Platform.COVER])
    await setup_platform(hass, entry_b, [Platform.COVER])

    assert entry_a.state is ConfigEntryState.LOADED
    assert entry_b.state is ConfigEntryState.SETUP_RETRY
    assert (
        len(dr.async_entries_for_config_entry(device_registry, entry_a.entry_id)) == 1
    )
    assert not dr.async_entries_for_config_entry(device_registry, entry_b.entry_id)

    discovery_info = replace(
        discovery_info,
        ip_address=ip_address("127.0.0.3"),
        ip_addresses=[ip_address("127.0.0.3")],
        name=discovery_info.name.replace("1234567890AB", "112233445566"),
        properties={**discovery_info.properties, "id": "slide-112233445566"},
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source}, data=discovery_info
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry_b.data[CONF_HOST] == "127.0.0.3"
    assert entry_b.state is ConfigEntryState.LOADED

    responses.update({"127.0.0.2": data_b, "127.0.0.3": data_a})
    freezer.tick(delta=timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("cover.slide_a").state == STATE_UNAVAILABLE
    assert hass.states.get("cover.slide_b").state == STATE_UNAVAILABLE

    discovery_b = replace(
        discovery_info,
        ip_address=ip_address("127.0.0.2"),
        ip_addresses=[ip_address("127.0.0.2")],
    )
    discovery_a = replace(
        discovery_info,
        name=discovery_info.name.replace("112233445566", "1234567890AB"),
        properties={**discovery_info.properties, "id": "slide-1234567890AB"},
    )
    await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source}, data=discovery_a
    )
    await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source}, data=discovery_b
    )
    await hass.async_block_till_done()

    assert entry_a.data[CONF_HOST] == "127.0.0.3"
    assert entry_b.data[CONF_HOST] == "127.0.0.2"
    assert hass.states.get("cover.slide_a").state == CoverState.OPEN
    assert hass.states.get("cover.slide_b").state == CoverState.OPEN
    assert (
        len(dr.async_entries_for_config_entry(device_registry, entry_a.entry_id)) == 1
    )
    assert (
        len(dr.async_entries_for_config_entry(device_registry, entry_b.entry_id)) == 1
    )
    assert device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "1234567890ab"), entry_a.entry_id
    )
    assert device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "112233445566"), entry_b.entry_id
    )


@pytest.mark.parametrize(
    ("exception"),
    [
        (ClientConnectionError),
        (ClientTimeoutError),
        (AuthenticationFailed),
        (DigestAuthCalcError),
        (Exception),
    ],
)
@DISCOVERY_PARAMS
@pytest.mark.usefixtures("mock_setup_entry")
async def test_zeroconf_connection_error(
    hass: HomeAssistant,
    exception: Exception,
    mock_slide_api: AsyncMock,
    source: str,
    discovery_info: ZeroconfServiceInfo,
) -> None:
    """Test starting a flow from discovery."""

    MockConfigEntry(
        domain=DOMAIN, data={CONF_HOST: "slide_host"}, unique_id="12:34:56:78:90:cd"
    ).add_to_hass(hass)

    mock_slide_api.slide_info.side_effect = exception

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source}, data=discovery_info
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "discovery_connection_failed"


async def test_options_flow(
    hass: HomeAssistant, mock_slide_api: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test options flow works correctly."""
    await setup_platform(hass, mock_config_entry, [Platform.COVER])

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_INVERT_POSITION: True,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == {
        CONF_INVERT_POSITION: True,
    }
