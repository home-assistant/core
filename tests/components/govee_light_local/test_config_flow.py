"""Test Govee light local config flow."""

import asyncio
from errno import EADDRINUSE, ENETUNREACH
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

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

from . import (
    DISABLED_NETWORK_ADAPTERS,
    EXPECTED_LISTENING_ADDRESSES,
    NETWORK_ADAPTERS,
    answer_probes,
    answer_scans,
    create_device,
    create_entry,
    scan_reply,
    setup_light,
    start_user_flow,
    start_user_manual,
    start_user_scan,
    wait_for_scan,
)

ADDRESS_ERRORS = [
    pytest.param("not an address", None, "invalid_host", id="invalid_address"),
    pytest.param("192.168.1.150", None, "cannot_connect", id="no_reply"),
    pytest.param(
        "192.168.1.150",
        OSError(EADDRINUSE, "Address already in use"),
        "cannot_connect",
        id="bind_error",
    ),
]

IMPORT_DATA = {CONF_FINGERPRINT: "asdawdqwdqwd", CONF_MODEL: "H615A"}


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
        result = await start_user_scan(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pick_device"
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
        result = await start_user_scan(hass)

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

    result = await start_user_scan(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"
    mock_govee_api.cleanup.assert_called_once()


async def test_user_flow_with_devices_set_up(
    hass: HomeAssistant, mock_govee_api: AsyncMock
) -> None:
    """Test set up lamps are not listed, and their controller does the scan."""

    await setup_light(hass, mock_govee_api)

    result = await start_user_scan(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"

    answer_scans(
        mock_govee_api,
        create_device(
            mock_govee_api, ip="192.168.1.101", fingerprint="other", sku="H615B"
        ),
    )
    result = await start_user_scan(hass)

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
    result = await start_user_scan(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_lamp_configured_before_selection(
    hass: HomeAssistant, mock_govee_api: AsyncMock
) -> None:
    """Test picking a lamp that got its entry while the form was open aborts."""

    device = create_device(mock_govee_api)
    answer_scans(mock_govee_api, device)
    result = await start_user_scan(hass)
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
    """Test the controller releases the port when the flow is closed mid-scan."""

    with patch(
        "homeassistant.components.govee_light_local.coordinator.DISCOVERY_TIMEOUT", 5
    ):
        result = await start_user_flow(hass, "scan")
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        mock_govee_api.send_discovery_message.assert_called_once()

        hass.config_entries.flow.async_abort(result["flow_id"])
        await hass.async_block_till_done()

    mock_govee_api.cleanup.assert_called_once_with(timeout=CLEANUP_TIMEOUT)


@pytest.mark.parametrize(
    ("answering_lamps", "late_lamps", "still_scanning_after", "listed"),
    [
        pytest.param([{}], [], 0, ["asdawdqwdqwd"], id="ends_once_replies_settle"),
        pytest.param(
            [{}],
            [{"ip": "192.168.1.101", "fingerprint": "other", "sku": "H615B"}],
            1,
            ["asdawdqwdqwd", "other"],
            id="extends_for_a_late_reply",
        ),
    ],
)
async def test_user_flow_scan_duration(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
    answering_lamps: list[dict[str, str]],
    late_lamps: list[dict[str, str]],
    still_scanning_after: int,
    listed: list[str],
) -> None:
    """Test the scan ends a second after the last reply."""

    for lamp in answering_lamps:
        answer_scans(mock_govee_api, create_device(mock_govee_api, **lamp))
    scan_sent = asyncio.Event()
    deliver_replies = mock_govee_api.send_discovery_message.side_effect

    def send_discovery_message() -> None:
        deliver_replies()
        scan_sent.set()

    mock_govee_api.send_discovery_message.side_effect = send_discovery_message

    with patch(
        "homeassistant.components.govee_light_local.coordinator.DISCOVERY_TIMEOUT", 60
    ):
        result = await start_user_flow(hass, "scan")
        await scan_sent.wait()
        for lamp in late_lamps:
            scan_reply(mock_govee_api, create_device(mock_govee_api, **lamp))

        freezer.tick(still_scanning_after)
        async_fire_time_changed(hass)
        # Enough loop passes for a scan to end; async_block_till_done would
        # wait for the scan itself.
        for _ in range(20):
            await asyncio.sleep(0)
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        assert result["type"] is FlowResultType.SHOW_PROGRESS

        freezer.tick(1)
        async_fire_time_changed(hass)
        result = await wait_for_scan(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert list(_device_options(result)) == listed


async def test_user_flow_scan_waits_for_a_first_reply(
    hass: HomeAssistant, mock_govee_api: AsyncMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test the scan runs until its timeout while no lamp answers."""

    with patch(
        "homeassistant.components.govee_light_local.coordinator.DISCOVERY_TIMEOUT", 60
    ):
        result = await start_user_flow(hass, "scan")

        freezer.tick(59)
        async_fire_time_changed(hass)
        # Enough loop passes for a scan to end; async_block_till_done would
        # wait for the scan itself.
        for _ in range(20):
            await asyncio.sleep(0)
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        assert result["type"] is FlowResultType.SHOW_PROGRESS

        freezer.tick(1)
        async_fire_time_changed(hass)
        result = await wait_for_scan(hass, result)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


@pytest.mark.parametrize(
    ("loaded_lamps", "cleanup_calls"),
    [
        pytest.param([], 1, id="first_lamp"),
        pytest.param([{}], 0, id="next_to_loaded_lamp"),
    ],
)
async def test_user_flow_by_address(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    loaded_lamps: list[dict[str, str]],
    cleanup_calls: int,
) -> None:
    """Test adding a lamp that only answers a scan sent to its own address."""

    for lamp in loaded_lamps:
        await setup_light(hass, mock_govee_api, **lamp)
    answer_probes(
        mock_govee_api,
        create_device(
            mock_govee_api, ip="192.168.1.101", fingerprint="other", sku="H615B"
        ),
    )

    result = await start_user_manual(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_IP_ADDRESS: "192.168.1.101"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "H615B"
    assert result["data"] == {CONF_IP_ADDRESS: "192.168.1.101"}
    assert result["result"].unique_id == "other"
    assert result["result"].state is config_entries.ConfigEntryState.LOADED
    # The controller the probe started is released when no lamp is set up yet.
    assert mock_govee_api.cleanup.call_count == cleanup_calls


@pytest.mark.parametrize(("ip_address", "start_side_effect", "error"), ADDRESS_ERRORS)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_by_address_errors(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    ip_address: str,
    start_side_effect: OSError | None,
    error: str,
) -> None:
    """Test the address can be corrected after it could not be used."""

    mock_govee_api.start.side_effect = start_side_effect

    result = await start_user_manual(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_IP_ADDRESS: ip_address}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_IP_ADDRESS: error}

    mock_govee_api.start.side_effect = None
    answer_probes(mock_govee_api, create_device(mock_govee_api))
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_IP_ADDRESS: "192.168.1.100"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "asdawdqwdqwd"


async def _submit_address_twice(
    hass: HomeAssistant, mock_govee_api: AsyncMock
) -> list[asyncio.Task[config_entries.ConfigFlowResult]]:
    """Submit the same address in two user flows and wait until both probe it."""
    scan_sent = asyncio.Event()
    mock_govee_api.send_discovery_message.side_effect = scan_sent.set
    tasks = []
    for _ in range(2):
        result = await start_user_manual(hass)
        tasks.append(
            hass.async_create_background_task(
                hass.config_entries.flow.async_configure(
                    result["flow_id"], {CONF_IP_ADDRESS: "192.168.1.100"}
                ),
                "user flow",
            )
        )
    await scan_sent.wait()
    await hass.async_block_till_done()
    return tasks


@pytest.mark.parametrize(
    ("replying_lamps", "elapsed", "result_types", "errors"),
    [
        pytest.param(
            [{}],
            0,
            [FlowResultType.ABORT, FlowResultType.CREATE_ENTRY],
            [None, None],
            id="reply",
        ),
        pytest.param(
            [],
            5,
            [FlowResultType.FORM, FlowResultType.FORM],
            [{CONF_IP_ADDRESS: "cannot_connect"}] * 2,
            id="no_reply",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_by_address_concurrent(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
    replying_lamps: list[dict[str, str]],
    elapsed: int,
    result_types: list[FlowResultType],
    errors: list[dict[str, str] | None],
) -> None:
    """Test two flows probing the same address share the probe and its outcome."""

    with patch(
        "homeassistant.components.govee_light_local.coordinator.DISCOVERY_TIMEOUT", 5
    ):
        tasks = await _submit_address_twice(hass, mock_govee_api)
        assert not any(task.done() for task in tasks)
        for lamp in replying_lamps:
            scan_reply(mock_govee_api, create_device(mock_govee_api, **lamp))
        freezer.tick(elapsed)
        async_fire_time_changed(hass)
        results = await asyncio.gather(*tasks)
        await hass.async_block_till_done()

    assert sorted(result["type"] for result in results) == result_types
    assert [result.get("errors") for result in results] == errors
    mock_govee_api.send_discovery_message.assert_called_once()
    assert not mock_govee_api.discovery_queue


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_by_address_reply_at_timeout(
    hass: HomeAssistant, mock_govee_api: AsyncMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test a reply arriving as the probe times out is still used by every flow."""

    with patch(
        "homeassistant.components.govee_light_local.coordinator.DISCOVERY_TIMEOUT", 5
    ):
        tasks = await _submit_address_twice(hass, mock_govee_api)
        freezer.tick(5)
        async_fire_time_changed(hass)
        # The timeout has fired, but the probing flow has not run again yet.
        scan_reply(mock_govee_api, create_device(mock_govee_api))
        results = await asyncio.gather(*tasks)
        await hass.async_block_till_done()

    assert sorted(result["type"] for result in results) == [
        FlowResultType.ABORT,
        FlowResultType.CREATE_ENTRY,
    ]


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_by_address_second_reply(
    hass: HomeAssistant, mock_govee_api: AsyncMock
) -> None:
    """Test a lamp answering the probe twice is left to the probing flow."""

    device = create_device(mock_govee_api)
    scan_sent = asyncio.Event()
    mock_govee_api.send_discovery_message.side_effect = scan_sent.set

    result = await start_user_manual(hass)
    with patch(
        "homeassistant.components.govee_light_local.coordinator.DISCOVERY_TIMEOUT", 5
    ):
        task = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_IP_ADDRESS: "192.168.1.100"}
            )
        )
        await scan_sent.wait()
        # A lamp answers the multicast scan and the one sent to its address.
        replies = [scan_reply(mock_govee_api, device) for _ in range(2)]
        result = await task
    await hass.async_block_till_done()

    # Left untracked both times, so its address is dequeued after the probe.
    assert replies == [False, False]
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "asdawdqwdqwd"
    assert not mock_govee_api.discovery_queue


async def test_user_flow_by_address_of_loaded_lamp(
    hass: HomeAssistant, mock_govee_api: AsyncMock
) -> None:
    """Test probing the address of a set up lamp does not leave it queued."""

    await setup_light(hass, mock_govee_api)

    result = await start_user_manual(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_IP_ADDRESS: "192.168.1.100"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert not mock_govee_api.discovery_queue


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_by_address_already_configured(
    hass: HomeAssistant, mock_govee_api: AsyncMock
) -> None:
    """Test a configured lamp found at another address gets that address."""

    device = create_device(mock_govee_api)
    entry = create_entry(hass, device)
    device.update_ip("192.168.1.150")
    answer_probes(mock_govee_api, device)

    result = await start_user_manual(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_IP_ADDRESS: "192.168.1.150"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data == {CONF_IP_ADDRESS: "192.168.1.150"}


async def test_reconfigure(hass: HomeAssistant, mock_govee_api: AsyncMock) -> None:
    """Test changing the address of a lamp."""

    entry, device = await setup_light(hass, mock_govee_api)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    device.update_ip("192.168.1.150")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_IP_ADDRESS: "192.168.1.150"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {CONF_IP_ADDRESS: "192.168.1.150"}
    assert entry.state is config_entries.ConfigEntryState.LOADED


@pytest.mark.parametrize(("ip_address", "start_side_effect", "error"), ADDRESS_ERRORS)
async def test_reconfigure_errors(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    ip_address: str,
    start_side_effect: OSError | None,
    error: str,
) -> None:
    """Test the address can be corrected after it could not be used."""

    device = create_device(mock_govee_api)
    # Not set up, so the flow is the one to start the controller.
    entry = create_entry(hass, device)
    mock_govee_api.start.side_effect = start_side_effect

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_IP_ADDRESS: ip_address}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_IP_ADDRESS: error}

    mock_govee_api.start.side_effect = None
    device.update_ip("192.168.1.150")
    answer_probes(mock_govee_api, device)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_IP_ADDRESS: "192.168.1.150"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {CONF_IP_ADDRESS: "192.168.1.150"}
    assert entry.state is config_entries.ConfigEntryState.LOADED


async def test_reconfigure_wrong_device(
    hass: HomeAssistant, mock_govee_api: AsyncMock
) -> None:
    """Test the address of another lamp is not accepted."""

    entry, _ = await setup_light(hass, mock_govee_api)
    other_device = create_device(
        mock_govee_api, ip="192.168.1.101", fingerprint="other", sku="H615B"
    )
    answer_probes(mock_govee_api, other_device)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_IP_ADDRESS: "192.168.1.101"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"
    assert entry.data == {CONF_IP_ADDRESS: "192.168.1.100"}
    # The other lamp was only identified, so it is not tracked or queued.
    assert other_device not in mock_govee_api.devices
    assert not mock_govee_api.discovery_queue


@pytest.mark.usefixtures("mock_setup_entry")
async def test_import(hass: HomeAssistant) -> None:
    """Test a lamp of the entry for every lamp gets its entry without a prompt."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_IMPORT}, data=IMPORT_DATA
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "H615A"
    assert result["data"] == {CONF_IP_ADDRESS: None}
    assert result["result"].unique_id == "asdawdqwdqwd"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_import_already_configured(
    hass: HomeAssistant, mock_govee_api: AsyncMock
) -> None:
    """Test importing a configured lamp keeps the address of its entry."""

    entry: MockConfigEntry = create_entry(hass, create_device(mock_govee_api))

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_IMPORT}, data=IMPORT_DATA
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data == {CONF_IP_ADDRESS: "192.168.1.100"}
