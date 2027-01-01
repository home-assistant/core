"""Test Govee light local config flow."""

import asyncio
from errno import EADDRINUSE, ENETUNREACH
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.govee_light_local.const import (
    CLEANUP_TIMEOUT,
    CONF_FINGERPRINT,
    DOMAIN,
)
from homeassistant.components.network import Adapter
from homeassistant.const import CONF_DEVICE, CONF_IP_ADDRESS, CONF_MODEL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult, FlowResultType

from .conftest import (
    DISABLED_NETWORK_ADAPTERS,
    EXPECTED_LISTENING_ADDRESSES,
    NETWORK_ADAPTERS,
    answer_scans,
    create_device,
    create_entry,
    scan_reply,
    setup_light,
)

IMPORT_DATA = {
    CONF_IP_ADDRESS: "192.168.1.100",
    CONF_FINGERPRINT: "asdawdqwdqwd",
    CONF_MODEL: "H615A",
}


def _device_options(result: FlowResult) -> dict[str, str]:
    """Return the lamps the user can pick from."""
    return result["data_schema"].schema[CONF_DEVICE].container


@pytest.mark.usefixtures("mock_network_adapters")
async def test_user_flow(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_govee_api: AsyncMock,
) -> None:
    """Test the user picks one of the lamps found on every enabled adapter."""

    answer_scans(
        mock_govee_api,
        create_device(mock_govee_api),
        create_device(
            mock_govee_api, ip="192.168.1.101", fingerprint="other", sku="H615B"
        ),
    )

    with patch(
        "homeassistant.components.govee_light_local.coordinator.GoveeController",
        return_value=mock_govee_api,
    ) as mock_controller:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert _device_options(result) == {
        "asdawdqwdqwd": "H615A (192.168.1.100)",
        "other": "H615B (192.168.1.101)",
    }
    assert mock_controller.call_count == 1
    assert (
        mock_controller.call_args.kwargs["listening_addresses"]
        == EXPECTED_LISTENING_ADDRESSES
    )
    mock_govee_api.start.assert_awaited_once_with(require_all=False)
    mock_govee_api.cleanup.assert_called_once_with(timeout=CLEANUP_TIMEOUT)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE: "other"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "H615B"
    assert result["data"] == {CONF_IP_ADDRESS: "192.168.1.101"}
    assert result["result"].unique_id == "other"
    mock_setup_entry.assert_awaited_once()


@pytest.mark.parametrize(
    ("adapters", "start_side_effect", "start_calls", "cleanup_calls"),
    [
        pytest.param(NETWORK_ADAPTERS, None, 1, 1, id="no_reply"),
        pytest.param(
            NETWORK_ADAPTERS,
            OSError(EADDRINUSE, "Address already in use"),
            1,
            1,
            id="bind_error",
        ),
        pytest.param(
            DISABLED_NETWORK_ADAPTERS, None, 0, 0, id="no_listening_addresses"
        ),
    ],
)
async def test_user_flow_no_devices(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_govee_api: AsyncMock,
    adapters: list[Adapter],
    start_side_effect: OSError | None,
    start_calls: int,
    cleanup_calls: int,
) -> None:
    """Test the user flow aborts when no lamp answers or it cannot listen."""

    mock_govee_api.start.side_effect = start_side_effect

    with patch(
        "homeassistant.components.network.async_get_adapters", return_value=adapters
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"

    assert mock_govee_api.start.await_count == start_calls
    assert mock_govee_api.cleanup.call_count == cleanup_calls
    mock_setup_entry.assert_not_called()


@pytest.mark.usefixtures("mock_network_adapters", "mock_setup_entry")
async def test_user_flow_scan_error(
    hass: HomeAssistant, mock_govee_api: AsyncMock
) -> None:
    """Test the user flow aborts and releases the port when the scan fails."""
    mock_govee_api.send_discovery_message.side_effect = OSError(
        ENETUNREACH, "Network is unreachable"
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"
    mock_govee_api.cleanup.assert_called_once()


async def test_user_flow_with_devices_set_up(
    hass: HomeAssistant, mock_govee_api: AsyncMock
) -> None:
    """Test set up lamps are not listed, and their controller does the scan."""

    await setup_light(hass, mock_govee_api)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"

    answer_scans(
        mock_govee_api,
        create_device(
            mock_govee_api, ip="192.168.1.101", fingerprint="other", sku="H615B"
        ),
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert _device_options(result) == {"other": "H615B (192.168.1.101)"}
    mock_govee_api.start.assert_awaited_once()
    mock_govee_api.cleanup.assert_not_called()


async def test_user_flow_lists_only_answering_lamps(
    hass: HomeAssistant, mock_govee_api: AsyncMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test a lamp that was heard before but went silent is not listed."""

    await setup_light(hass, mock_govee_api)
    silent_device = create_device(
        mock_govee_api, ip="192.168.1.101", fingerprint="silent", sku="H615B"
    )
    scan_reply(mock_govee_api, silent_device)
    await hass.async_block_till_done()
    assert silent_device in mock_govee_api.devices
    # A scan reply by itself does not offer the lamp.
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)

    freezer.tick(60)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_lamp_configured_before_selection(
    hass: HomeAssistant, mock_govee_api: AsyncMock
) -> None:
    """Test picking a lamp that got its entry while the form was open aborts."""

    device = create_device(mock_govee_api)
    answer_scans(mock_govee_api, device)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    entry = create_entry(hass, device)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE: "asdawdqwdqwd"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_entries(DOMAIN) == [entry]


async def test_user_flow_releases_port_when_cancelled(
    hass: HomeAssistant, mock_govee_api: AsyncMock
) -> None:
    """Test the controller releases the port when the scan is cancelled."""

    started = asyncio.Event()

    async def _start(**kwargs: bool) -> None:
        started.set()

    mock_govee_api.start.side_effect = _start

    with patch(
        "homeassistant.components.govee_light_local.coordinator.DISCOVERY_TIMEOUT", 5
    ):
        task = hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN, context={"source": config_entries.SOURCE_USER}
            )
        )
        await started.wait()
        # Yield once more so the flow parks in the discovery wait before we cancel it.
        await asyncio.sleep(0)
        task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    mock_govee_api.cleanup.assert_called_once_with(timeout=CLEANUP_TIMEOUT)


@pytest.mark.usefixtures("mock_setup_entry")
async def test_import(hass: HomeAssistant) -> None:
    """Test a lamp of the entry for every lamp gets its entry without a prompt."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_IMPORT}, data=IMPORT_DATA
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "H615A"
    assert result["data"] == {CONF_IP_ADDRESS: "192.168.1.100"}
    assert result["result"].unique_id == "asdawdqwdqwd"


@pytest.mark.parametrize(
    ("ip_address", "stored_ip_address"),
    [
        pytest.param("192.168.1.150", "192.168.1.150", id="new_address"),
        pytest.param(None, "192.168.1.100", id="without_address"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_import_already_configured(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    ip_address: str | None,
    stored_ip_address: str,
) -> None:
    """Test importing a configured lamp only stores an address it answered from."""

    entry: MockConfigEntry = create_entry(hass, create_device(mock_govee_api))

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IMPORT},
        data={**IMPORT_DATA, CONF_IP_ADDRESS: ip_address},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data == {CONF_IP_ADDRESS: stored_ip_address}
