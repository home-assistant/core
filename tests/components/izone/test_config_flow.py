"""Tests for iZone config flow."""

import asyncio
from collections.abc import Generator
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, _Call, call, patch

import pizone
from pizone import ControllerEndpoint, DiscoveredEndpoints, DiscoveryService
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.izone import config_flow, discovery as izone_discovery
from homeassistant.components.izone.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component

from .conftest import (
    async_choose_manual_host,
    async_finish_user_discover,
    async_follow_user_handoff,
    async_load_yaml_exclude,
    async_start_user_discover,
    create_mock_controller,
    endpoint_from_controller,
    patch_discovered_controllers,
)


def _make_homekit_info(md: str, host: str | None = None) -> SimpleNamespace:
    """Return a minimal HomeKit discovery info object with attributes."""
    return SimpleNamespace(properties={"md": md}, host=host)


async def _async_submit_reachable_host(
    hass: HomeAssistant, result: config_entries.ConfigFlowResult, controller: Mock
) -> None:
    """Submit the host of a reachable controller and assert the entry is created."""
    with patch_discovered_controllers(controller):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: controller.device_ip}
        )
        result = await async_follow_user_handoff(hass, result)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == controller.device_uid
    assert result["data"] == {CONF_HOST: controller.device_ip}


@pytest.fixture(autouse=True)
def mock_izone_timeouts() -> Generator[None]:
    """Shorten the discovery idle stop so tests do not wait for it."""
    with patch(
        "homeassistant.components.izone.discovery.DISCOVERY_IDLE_SECONDS",
        0.04,
    ):
        yield


@pytest.mark.usefixtures("mock_entry_setup")
async def test_user_discovery_success(
    hass: HomeAssistant,
) -> None:
    """Test user Search hands off to the shelf confirm and creates an entry."""
    controller = create_mock_controller("000000001", "192.0.2.55")
    with patch_discovered_controllers(controller):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)
        result = await async_follow_user_handoff(hass, result)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "iZone 000000001"
    assert result["data"] == {CONF_HOST: "192.0.2.55"}
    assert result["result"].unique_id == "000000001"


@pytest.mark.usefixtures("mock_entry_setup")
async def test_user_discovery_default_selects_first_and_leaves_other(
    hass: HomeAssistant,
) -> None:
    """Default dropdown selection hands off to first UID; other stays on shelf."""
    first = create_mock_controller("000000001", "192.0.2.1")
    second = create_mock_controller("000000002", "192.0.2.2")
    with patch_discovered_controllers([first, second]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "select_controller"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        result = await async_follow_user_handoff(hass, result)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "iZone 000000001"
    assert result["data"] == {CONF_HOST: "192.0.2.1"}
    assert result["result"].unique_id == "000000001"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1

    progress = [
        p
        for p in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if p["context"]["source"] == config_entries.SOURCE_INTEGRATION_DISCOVERY
    ]
    assert len(progress) == 1
    assert progress[0]["step_id"] == "confirm"
    assert progress[0]["context"]["unique_id"] == "000000002"


@pytest.mark.usefixtures("mock_entry_setup")
async def test_broadcast_skips_already_configured_controller(
    hass: HomeAssistant,
) -> None:
    """Search shelf omits configured controllers and hands off the unconfigured one."""
    configured_controller = create_mock_controller("000000001", "192.0.2.1")
    unconfigured_controller = create_mock_controller("000000002", "192.0.2.2")
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=configured_controller.device_uid,
        data={CONF_HOST: configured_controller.device_ip},
        version=2,
        minor_version=2,
    ).add_to_hass(hass)

    with patch_discovered_controllers([configured_controller, unconfigured_controller]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)
        result = await async_follow_user_handoff(hass, result)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "iZone 000000002"
    assert result["data"] == {CONF_HOST: "192.0.2.2"}
    assert result["result"].unique_id == "000000002"


@pytest.mark.usefixtures("mock_entry_setup")
async def test_broadcast_multiple_unconfigured_shows_choice(
    hass: HomeAssistant,
) -> None:
    """Search shows a controller choice when multiple shelf flows are present."""
    first_controller = create_mock_controller("000000002", "192.0.2.1")
    second_controller = create_mock_controller("000000001", "192.0.2.2")

    with patch_discovered_controllers([first_controller, second_controller]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "select_controller"
        schema_keys = list(result["data_schema"].schema.keys())
        assert len(schema_keys) == 1
        assert str(schema_keys[0].schema) == config_flow.SELECTED_CONTROLLER_UID

        # GET re-show (user_input is None) must not submit the default.
        rerender = await hass.config_entries.flow.async_configure(result["flow_id"])
        assert rerender["type"] is FlowResultType.FORM
        assert rerender["step_id"] == "select_controller"

        # Default is lowest UID; hand off and leave the other on the shelf.
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        result = await async_follow_user_handoff(hass, result)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "iZone 000000001"
    assert result["data"] == {CONF_HOST: "192.0.2.2"}
    assert result["result"].unique_id == "000000001"

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].unique_id == "000000001"

    progress = [
        p
        for p in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if p["context"]["source"] == config_entries.SOURCE_INTEGRATION_DISCOVERY
    ]
    assert len(progress) == 1
    assert progress[0]["step_id"] == "confirm"
    assert progress[0]["context"]["unique_id"] == "000000002"


async def test_select_controller_rerender_hands_off_when_one_left(
    hass: HomeAssistant,
) -> None:
    """Re-show after the shelf shrinks to one candidate hands off that flow."""
    first_controller = create_mock_controller("000000001", "192.0.2.1")
    second_controller = create_mock_controller("000000002", "192.0.2.2")

    with patch_discovered_controllers([first_controller, second_controller]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "select_controller"

    for progress in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
        if progress["context"].get("unique_id") == "000000002":
            hass.config_entries.flow.async_abort(progress["flow_id"])

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "continue_setup"
    assert result["next_flow"] is not None


@pytest.mark.usefixtures("mock_entry_setup")
async def test_select_controller_rerender_nudges_manual_host_when_shelf_empty(
    hass: HomeAssistant,
) -> None:
    """Re-show after every shelf flow is gone opens Enter host with an error."""
    first_controller = create_mock_controller("000000001", "192.0.2.1")
    second_controller = create_mock_controller("000000002", "192.0.2.2")

    with patch_discovered_controllers([first_controller, second_controller]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "select_controller"

    user_flow_id = result["flow_id"]
    for progress in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
        if progress["flow_id"] != user_flow_id:
            hass.config_entries.flow.async_abort(progress["flow_id"])

    result = await hass.config_entries.flow.async_configure(user_flow_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_host"
    assert result["errors"] == {"base": "no_devices_found"}

    await _async_submit_reachable_host(
        hass, result, create_mock_controller("000000001", "192.0.2.1")
    )


@pytest.mark.usefixtures("mock_entry_setup")
async def test_select_controller_hands_off_selected_flow_and_leaves_others(
    hass: HomeAssistant,
) -> None:
    """A selected shelf flow hands off; non-selected shelf flows remain."""
    first_controller = create_mock_controller("000000002", "192.0.2.1")
    second_controller = create_mock_controller("000000001", "192.0.2.2")

    with patch_discovered_controllers([first_controller, second_controller]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {config_flow.SELECTED_CONTROLLER_UID: "000000002"},
        )
        result = await async_follow_user_handoff(hass, result)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "iZone 000000002"
    assert result["data"] == {CONF_HOST: "192.0.2.1"}
    assert result["result"].unique_id == "000000002"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1

    skipped_flows = [
        p
        for p in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if p["context"]["source"] == config_entries.SOURCE_INTEGRATION_DISCOVERY
    ]
    assert len(skipped_flows) == 1
    assert skipped_flows[0]["step_id"] == "confirm"
    assert skipped_flows[0]["context"]["unique_id"] == "000000001"


async def test_select_controller_aborts_when_uid_not_on_shelf(
    hass: HomeAssistant,
) -> None:
    """Abort no_devices_found when the submitted UID is unknown to the shelf."""
    first_controller = create_mock_controller("000000001", "192.0.2.1")
    second_controller = create_mock_controller("000000002", "192.0.2.2")

    with patch_discovered_controllers([first_controller, second_controller]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "select_controller"

    flow = hass.config_entries.flow._progress[result["flow_id"]]
    result = await flow.async_step_select_controller(
        {config_flow.SELECTED_CONTROLLER_UID: "000000099"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


@pytest.mark.parametrize(
    ("entry_source", "entry_data"),
    [
        pytest.param(
            config_entries.SOURCE_USER,
            {CONF_HOST: "192.0.2.1"},
            id="configured",
        ),
        pytest.param(
            config_entries.SOURCE_IGNORE,
            {},
            id="ignored",
        ),
    ],
)
async def test_select_controller_aborts_already_configured_when_uid_left_shelf(
    hass: HomeAssistant,
    entry_source: str,
    entry_data: dict[str, str],
) -> None:
    """Abort already_configured when the chosen UID was claimed off the shelf."""
    first_controller = create_mock_controller("000000001", "192.0.2.1")
    second_controller = create_mock_controller("000000002", "192.0.2.2")

    with patch_discovered_controllers([first_controller, second_controller]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "select_controller"

    claimed_uid = "000000001"
    for progress in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
        if progress["context"].get("unique_id") == claimed_uid:
            hass.config_entries.flow.async_abort(progress["flow_id"])
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=claimed_uid,
        source=entry_source,
        data=entry_data,
        version=2,
    ).add_to_hass(hass)

    flow = hass.config_entries.flow._progress[result["flow_id"]]
    result = await flow.async_step_select_controller(
        {config_flow.SELECTED_CONTROLLER_UID: claimed_uid}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_entry_setup")
async def test_broadcast_nudges_manual_host_when_all_discovered_are_configured(
    hass: HomeAssistant,
) -> None:
    """Search opens Enter host when every noted controller is already configured."""
    configured_controller = create_mock_controller("000000001", "192.0.2.1")
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=configured_controller.device_uid,
        data={CONF_HOST: configured_controller.device_ip},
        version=2,
        minor_version=2,
    ).add_to_hass(hass)

    with patch_discovered_controllers(configured_controller):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_host"
    assert result["errors"] == {"base": "no_devices_found"}

    await _async_submit_reachable_host(
        hass, result, create_mock_controller("000000002", "192.0.2.2")
    )


@pytest.mark.usefixtures("mock_entry_setup")
async def test_user_flow_nudges_manual_host_when_all_discovered_are_ignored(
    hass: HomeAssistant,
) -> None:
    """Search opens Enter host when every noted controller is ignored (no shelf)."""
    ignored_controller = create_mock_controller("000000001", "192.0.2.1")
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=ignored_controller.device_uid,
        source=config_entries.SOURCE_IGNORE,
        data={},
    ).add_to_hass(hass)

    with patch_discovered_controllers(ignored_controller):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_host"
    assert result["errors"] == {"base": "no_devices_found"}

    await _async_submit_reachable_host(
        hass, result, create_mock_controller("000000002", "192.0.2.2")
    )


async def test_import_aborts_when_another_izone_flow_in_progress(
    hass: HomeAssistant,
) -> None:
    """Test YAML import does not overlap discovery with an active user flow."""
    controller = create_mock_controller("000000001", "192.0.2.1")
    with patch_discovered_controllers(controller):
        user_flow = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        assert user_flow["type"] is FlowResultType.MENU

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IMPORT},
        data={},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_in_progress"


async def test_import_starts_discovery_and_aborts_discovery_started(
    hass: HomeAssistant,
) -> None:
    """YAML import starts shared discovery then aborts so runtime flows take over."""
    with patch(
        "homeassistant.components.izone.discovery.async_ensure_discovery",
        new=AsyncMock(),
    ) as mock_ensure:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_IMPORT},
            data={},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "discovery_started"
    mock_ensure.assert_awaited_once()


async def test_import_aborts_when_discovery_bind_fails(hass: HomeAssistant) -> None:
    """YAML import aborts when discovery cannot bind the UDP socket."""
    with patch(
        "homeassistant.components.izone.discovery.async_ensure_discovery",
        new=AsyncMock(side_effect=OSError("bind failed")),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_IMPORT},
            data={},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "discovery_failed"


async def test_user_flow_aborts_when_discovery_bind_fails(hass: HomeAssistant) -> None:
    """User flow aborts when discovery cannot bind the UDP socket."""
    with patch(
        "homeassistant.components.izone.discovery.async_search",
        new=AsyncMock(side_effect=OSError("bind failed")),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "discovery_failed"


@pytest.mark.usefixtures("mock_entry_setup")
async def test_user_discover_reshows_progress_while_scan_running(
    hass: HomeAssistant,
) -> None:
    """Re-entering discover while the scan task is pending keeps SHOW_PROGRESS."""
    release = asyncio.Event()

    async def _blocked_search(_hass: HomeAssistant) -> None:
        await release.wait()

    with patch(
        "homeassistant.components.izone.discovery.async_search",
        new=AsyncMock(side_effect=_blocked_search),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_start_user_discover(hass, result)
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        assert result["progress_action"] == "discover"

        still_progress = await hass.config_entries.flow.async_configure(
            result["flow_id"]
        )
        assert still_progress["type"] is FlowResultType.SHOW_PROGRESS
        assert still_progress["progress_action"] == "discover"

        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)
        result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_host"
    assert result["errors"] == {"base": "no_devices_found"}

    await _async_submit_reachable_host(
        hass, result, create_mock_controller("000000001", "192.0.2.1")
    )


@pytest.mark.usefixtures("mock_entry_setup")
async def test_user_search_offers_controller_discovery_already_knows(
    hass: HomeAssistant,
) -> None:
    """Search finds a controller that only discover_all offers again.

    pizone ignores later replies from a controller it knows, so after its entry
    or Ignore is removed, a broadcast alone doesn't offer it.
    """
    service = Mock(spec=DiscoveryService)

    async def _discover_all() -> DiscoveredEndpoints:
        endpoint = ControllerEndpoint("000000001", "192.0.2.1")
        mock_create.await_args.kwargs["on_endpoint_discovered"](endpoint)
        return DiscoveredEndpoints([endpoint])

    service.discover_all.side_effect = _discover_all
    service.discover_by_uid.return_value = ControllerEndpoint("000000001", "192.0.2.1")
    with patch(
        "homeassistant.components.izone.discovery.pizone.create_discovery",
        new=AsyncMock(return_value=service),
    ) as mock_create:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)
        result = await async_follow_user_handoff(hass, result)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "000000001"


async def test_user_search_skips_peer_user_flow_when_building_candidates(
    hass: HomeAssistant,
) -> None:
    """Concurrent SOURCE_USER flows are not treated as shelf candidates."""
    controller = create_mock_controller("000000001", "192.0.2.1")
    with patch_discovered_controllers(controller):
        first = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        second = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        assert first["type"] is FlowResultType.MENU
        assert second["type"] is FlowResultType.MENU

        first = await async_finish_user_discover(hass, first)

    assert first["type"] is FlowResultType.ABORT
    assert first["reason"] == "continue_setup"
    assert first["next_flow"] is not None
    assert second["flow_id"] in {
        progress["flow_id"]
        for progress in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    }


async def test_user_candidates_skips_discovery_without_host_placeholder(
    hass: HomeAssistant,
) -> None:
    """Discovery flows missing a string host placeholder are not offered."""
    first = create_mock_controller("000000001", "192.0.2.1")
    second = create_mock_controller("000000002", "192.0.2.2")
    with patch_discovered_controllers([first, second]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "select_controller"

    flow = hass.config_entries.flow._progress[result["flow_id"]]
    incomplete = {
        "flow_id": "incomplete-discovery",
        "handler": DOMAIN,
        "context": {
            "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
            "unique_id": "000000099",
        },
        "step_id": "confirm",
    }
    progress = list(hass.config_entries.flow.async_progress_by_handler(DOMAIN))
    with patch.object(
        hass.config_entries.flow,
        "async_progress_by_handler",
        return_value=[incomplete, *progress],
    ):
        candidates = flow._async_user_candidates()

    assert {candidate.uid for candidate in candidates} == {"000000001", "000000002"}


@pytest.mark.usefixtures("mock_entry_setup")
async def test_homekit_confirm_uses_discovered_host(
    hass: HomeAssistant,
) -> None:
    """Test HomeKit flow confirms and uses the discovered controller IP, not the HomeKit host."""
    controller = create_mock_controller(device_ip="192.0.2.3")

    with patch_discovered_controllers(controller):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_HOMEKIT},
            data=_make_homekit_info("iZone 000000001", "203.0.113.1"),
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "confirm"
        flow = next(
            flow
            for flow in hass.config_entries.flow.async_progress()
            if flow["flow_id"] == result["flow_id"]
        )
        assert flow["context"]["title_placeholders"] == {
            "name": "iZone 000000001",
            "host": "192.0.2.3",
        }
        assert result["description_placeholders"] == {
            "controller_uid": "000000001",
            "host": "192.0.2.3",
        }

        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "iZone 000000001"
    assert result["data"] == {CONF_HOST: "192.0.2.3"}
    assert result["result"].unique_id == "000000001"


async def test_homekit_fans_out_other_discovered_controllers(
    hass: HomeAssistant,
) -> None:
    """Test HomeKit flow fans out additional discovered controllers."""
    matched_controller = create_mock_controller("000000001", "192.0.2.3")
    other_controller = create_mock_controller("000000002", "192.0.2.4")

    with patch_discovered_controllers([matched_controller, other_controller]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_HOMEKIT},
            data=_make_homekit_info("iZone 000000001", "203.0.113.1"),
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "confirm"

        await hass.async_block_till_done()

    progress = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(progress) == 2

    current_flow = next(
        flow for flow in progress if flow["flow_id"] == result["flow_id"]
    )
    assert current_flow["context"]["source"] == config_entries.SOURCE_HOMEKIT

    fanout_flow = next(
        flow for flow in progress if flow["flow_id"] != result["flow_id"]
    )
    assert fanout_flow["step_id"] == "confirm"
    assert (
        fanout_flow["context"]["source"] == config_entries.SOURCE_INTEGRATION_DISCOVERY
    )
    assert fanout_flow["context"]["unique_id"] == "000000002"


async def test_homekit_flow_sets_device_uid_once(
    hass: HomeAssistant,
) -> None:
    """HomeKit flow sets unique_id to the device UID exactly once (no lock-ID swap)."""
    controller = create_mock_controller("000000001", "192.0.2.3")
    set_unique_id_calls: list[str] = []
    original_set_unique_id = config_flow.IZoneConfigFlow.async_set_unique_id

    async def _recording_set_unique_id(
        self: config_flow.IZoneConfigFlow, uid: str
    ) -> None:
        set_unique_id_calls.append(uid)
        await original_set_unique_id(self, uid)

    with (
        patch_discovered_controllers(controller),
        patch.object(
            config_flow.IZoneConfigFlow,
            "async_set_unique_id",
            _recording_set_unique_id,
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_HOMEKIT},
            data=_make_homekit_info("iZone 000000001", "203.0.113.1"),
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"
    assert set_unique_id_calls == ["000000001"]


@pytest.mark.usefixtures("mock_entry_setup")
async def test_homekit_aborts_while_user_select_is_open(
    hass: HomeAssistant,
) -> None:
    """HomeKit onboarding for same UID is blocked while user Search select is open."""
    first = create_mock_controller("000000001", "192.0.2.3")
    second = create_mock_controller("000000002", "192.0.2.4")
    with patch_discovered_controllers([first, second]):
        user_flow = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        user_flow = await async_finish_user_discover(hass, user_flow)
        assert user_flow["type"] is FlowResultType.FORM
        assert user_flow["step_id"] == "select_controller"

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_HOMEKIT},
            data=_make_homekit_info("iZone 000000001", "203.0.113.1"),
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_in_progress"


async def test_user_search_allowed_while_homekit_flow_in_progress(
    hass: HomeAssistant,
) -> None:
    """User Search may start while a HomeKit confirm flow is already open."""
    homekit_controller = create_mock_controller("000000001", "192.0.2.3")
    other_controller = create_mock_controller("000000002", "192.0.2.4")
    with patch_discovered_controllers([homekit_controller, other_controller]):
        homekit_flow = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_HOMEKIT},
            data=_make_homekit_info("iZone 000000001", "203.0.113.1"),
        )

        assert homekit_flow["type"] is FlowResultType.FORM
        assert homekit_flow["step_id"] == "confirm"

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_USER},
        )
        assert result["type"] is FlowResultType.MENU
        result = await async_finish_user_discover(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "select_controller"


async def test_homekit_aborts_when_uid_already_configured(
    hass: HomeAssistant,
) -> None:
    """Test HomeKit aborts immediately when the discovered UID is already configured."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000001",
        data={CONF_HOST: "192.0.2.1"},
        version=2,
        minor_version=2,
    ).add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.izone.discovery.async_discover_all_endpoints",
        ) as mock_discover_all,
        patch(
            "homeassistant.components.izone.discovery.async_discover_endpoint",
        ) as mock_discover_one,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_HOMEKIT},
            data=_make_homekit_info("iZone 000000001", "203.0.113.1"),
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_discover_all.assert_not_called()
    mock_discover_one.assert_not_called()


async def test_homekit_aborts_when_uid_configured_during_discovery(
    hass: HomeAssistant,
) -> None:
    """Test HomeKit aborts if the discovered UID gets configured mid-resolution."""
    controller = create_mock_controller("000000001", "192.0.2.3")

    async def _discover_with_midflight_config(
        hass: HomeAssistant,
    ) -> dict[str, object]:
        MockConfigEntry(
            domain=DOMAIN,
            unique_id="000000001",
            data={CONF_HOST: "192.0.2.1"},
            version=2,
            minor_version=2,
        ).add_to_hass(hass)
        return {controller.device_uid: endpoint_from_controller(controller)}

    with patch(
        "homeassistant.components.izone.discovery.async_discover_all_endpoints",
        new=AsyncMock(side_effect=_discover_with_midflight_config),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_HOMEKIT},
            data=_make_homekit_info("iZone 000000001", "203.0.113.1"),
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("controllers", "homekit_md", "homekit_host"),
    [
        pytest.param([], "iZone 000000001", "192.0.2.3", id="empty_discovery"),
        pytest.param(
            [create_mock_controller("000000003", "192.0.2.33")],
            "iZone 000000001",
            None,
            id="uid_missing_from_discovery",
        ),
        pytest.param(
            [create_mock_controller("000000002", "192.0.2.44")],
            "iZone 000000001",
            "203.0.113.1",
            id="different_uid_discovered",
        ),
    ],
)
async def test_homekit_aborts_when_target_uid_not_discovered(
    hass: HomeAssistant,
    controllers: list[Mock],
    homekit_md: str,
    homekit_host: str | None,
) -> None:
    """HomeKit aborts when iZone discovery does not yield the advertised UID."""
    with patch_discovered_controllers(controllers):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_HOMEKIT},
            data=_make_homekit_info(homekit_md, homekit_host),
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


@pytest.mark.usefixtures("mock_entry_setup")
async def test_homekit_resolves_uid_via_discover_endpoint(
    hass: HomeAssistant,
) -> None:
    """HomeKit falls back to discover_by_uid when the UID is missing from discover_all."""
    target = create_mock_controller("000000001", "192.0.2.1")
    other = create_mock_controller("000000002", "192.0.2.2")
    target_endpoint = endpoint_from_controller(target)

    with (
        patch(
            "homeassistant.components.izone.discovery.async_discover_all_endpoints",
            new=AsyncMock(
                return_value={other.device_uid: endpoint_from_controller(other)}
            ),
        ),
        patch(
            "homeassistant.components.izone.discovery.async_discover_endpoint",
            new=AsyncMock(return_value=target_endpoint),
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_HOMEKIT},
            data=_make_homekit_info("iZone 000000001", "203.0.113.1"),
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "confirm"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: "192.0.2.1"}
    assert result["result"].unique_id == "000000001"


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        pytest.param(pizone.VerifyFailure.NO_REPLY, "cannot_connect", id="no-reply"),
        pytest.param(
            pizone.VerifyFailure.UNREADABLE, "unreadable_reply", id="unreadable"
        ),
        pytest.param(
            pizone.VerifyFailure.OTHER_UID, "other_controller", id="other-uid"
        ),
    ],
)
async def test_homekit_aborts_when_controller_does_not_verify(
    hass: HomeAssistant, failure: pizone.VerifyFailure, reason: str
) -> None:
    """HomeKit aborts with the reason the UID's address failed the HTTP check."""
    with (
        patch(
            "homeassistant.components.izone.discovery.async_discover_all_endpoints",
            new=AsyncMock(return_value={}),
        ),
        patch(
            "homeassistant.components.izone.discovery.async_discover_endpoint",
            new=AsyncMock(
                side_effect=pizone.EndpointVerifyError(
                    "192.0.2.1", failure, uid="000000001"
                )
            ),
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_HOMEKIT},
            data=_make_homekit_info("iZone 000000001", "203.0.113.1"),
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


async def test_homekit_aborts_when_discovery_bind_fails(hass: HomeAssistant) -> None:
    """HomeKit aborts when discovery cannot bind the UDP socket."""
    with patch(
        "homeassistant.components.izone.discovery.async_discover_all_endpoints",
        new=AsyncMock(side_effect=OSError("bind failed")),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_HOMEKIT},
            data=_make_homekit_info("iZone 000000001", "203.0.113.1"),
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "discovery_failed"


@pytest.mark.usefixtures("mock_entry_setup")
async def test_user_search_empty_nudges_manual_host(hass: HomeAssistant) -> None:
    """Empty Search shows Enter host with no_devices_found instead of aborting."""
    with patch_discovered_controllers([]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_host"
    assert result["errors"] == {"base": "no_devices_found"}

    await _async_submit_reachable_host(
        hass, result, create_mock_controller("000000001", "192.0.2.1")
    )


async def test_homekit_without_model_aborts(
    hass: HomeAssistant,
) -> None:
    """Test HomeKit flow with a non-iZone model string aborts immediately."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HOMEKIT},
        data=_make_homekit_info("Other Device", "192.0.2.3"),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


async def test_integration_discovery_ignores_yaml_exclude(
    hass: HomeAssistant,
) -> None:
    """Integration discovery offers controllers listed in YAML exclude."""
    await async_load_yaml_exclude(hass, "000000002")

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
            "unique_id": "000000002",
        },
        data={CONF_HOST: "192.0.2.2"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"


async def test_integration_discovery_aborts_for_ignored_uid(
    hass: HomeAssistant,
) -> None:
    """Integration discovery should abort for UIDs that have been ignored."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000002",
        source=config_entries.SOURCE_IGNORE,
        data={},
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
            "unique_id": "000000002",
        },
        data={CONF_HOST: "192.0.2.2"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_entry_setup")
async def test_runtime_integration_discovery_starts_confirm_flow(
    hass: HomeAssistant,
) -> None:
    """When the discovery service sees an unconfigured UID, offer setup."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000001",
        data={CONF_HOST: "192.0.2.1"},
        version=2,
        minor_version=2,
    ).add_to_hass(hass)
    new_ctrl = create_mock_controller("000000002", "192.0.2.2")

    izone_discovery.async_note_integration_discovery(
        hass, endpoint_from_controller(new_ctrl)
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    progress = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(progress) == 1
    assert (
        progress[0]["context"]["source"] == config_entries.SOURCE_INTEGRATION_DISCOVERY
    )
    assert progress[0]["step_id"] == "confirm"


@pytest.mark.usefixtures("mock_entry_setup")
async def test_integration_discovery_confirm_creates_entry(
    hass: HomeAssistant,
) -> None:
    """Full path: integration-discovery flow confirmed by the user creates an entry."""
    controller = create_mock_controller("000000002", "192.0.2.2")

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
            "unique_id": controller.device_uid,
        },
        data={CONF_HOST: controller.device_ip},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "iZone 000000002"
    assert result["data"] == {CONF_HOST: "192.0.2.2"}
    assert result["result"].unique_id == "000000002"


async def test_runtime_integration_discovery_skips_when_uid_already_configured(
    hass: HomeAssistant,
) -> None:
    """No active flow remains when a config entry already exists for the UID."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000002",
        data={CONF_HOST: "192.0.2.2"},
        version=2,
        minor_version=2,
    ).add_to_hass(hass)
    ctrl = create_mock_controller("000000002", "192.0.2.2")

    izone_discovery.async_note_integration_discovery(
        hass, endpoint_from_controller(ctrl)
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_runtime_integration_discovery_skips_for_ignored_unique_id(
    hass: HomeAssistant,
) -> None:
    """No active flow remains when the UID matches an ignored entry."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000002",
        source=config_entries.SOURCE_IGNORE,
        data={},
    ).add_to_hass(hass)
    ctrl = create_mock_controller("000000002", "192.0.2.2")

    izone_discovery.async_note_integration_discovery(
        hass, endpoint_from_controller(ctrl)
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_runtime_integration_discovery_allows_during_user_select_controller_step(
    hass: HomeAssistant,
) -> None:
    """Runtime discovery may add shelf flows while the user is choosing controllers."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000001",
        data={CONF_HOST: "192.0.2.1"},
        version=2,
        minor_version=2,
    ).add_to_hass(hass)
    first = create_mock_controller("000000002", "192.0.2.2")
    second = create_mock_controller("000000003", "192.0.2.3")
    with patch_discovered_controllers([first, second]):
        user_flow = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        user_flow = await async_finish_user_discover(hass, user_flow)
    assert user_flow["type"] is FlowResultType.FORM
    assert user_flow["step_id"] == "select_controller"

    discovery_flows = [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == config_entries.SOURCE_INTEGRATION_DISCOVERY
    ]
    assert len(discovery_flows) == 2

    # Re-noting an existing shelf UID must not stack another flow.
    izone_discovery.async_note_integration_discovery(
        hass, endpoint_from_controller(first)
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    discovery_flows = [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == config_entries.SOURCE_INTEGRATION_DISCOVERY
    ]
    assert len(discovery_flows) == 2
    assert {flow["context"]["unique_id"] for flow in discovery_flows} == {
        first.device_uid,
        second.device_uid,
    }


@pytest.mark.usefixtures("mock_entry_setup")
async def test_runtime_integration_discovery_allows_during_user_confirm(
    hass: HomeAssistant,
) -> None:
    """Runtime discovery may add shelf flows while a shelf confirm step is open."""
    first = create_mock_controller("000000001", "192.0.2.1")
    second = create_mock_controller("000000002", "192.0.2.2")
    with patch_discovered_controllers(first):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)
        result = await async_follow_user_handoff(hass, result)
        assert result["step_id"] == "confirm"

    izone_discovery.async_note_integration_discovery(
        hass, endpoint_from_controller(second)
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    progress = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(progress) == 2
    sources = {flow["context"]["source"] for flow in progress}
    assert sources == {
        config_entries.SOURCE_INTEGRATION_DISCOVERY,
    }


async def test_async_setup_starts_import_flow(hass: HomeAssistant) -> None:
    """Test YAML config triggers an import flow."""
    with (
        patch.object(hass.config_entries.flow, "async_init") as mock_async_init,
        patch.object(
            hass,
            "async_create_task",
            side_effect=lambda target: target.close(),
        ) as mock_create_task,
    ):
        assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"exclude": []}})

    mock_async_init.assert_called_once_with(
        DOMAIN, context={"source": config_entries.SOURCE_IMPORT}
    )
    mock_create_task.assert_called_once()


def test_is_matching_returns_false_when_either_flow_has_no_uid() -> None:
    """Flow matching should fail when a stable UID cannot be derived."""
    first = SimpleNamespace(context={}, init_data=None)
    second = SimpleNamespace(context={"unique_id": "000000222"}, init_data=None)

    assert config_flow.IZoneConfigFlow.is_matching(first, second) is False


def test_is_matching_returns_true_for_same_flow_uid() -> None:
    """Flow matching should succeed when both flows resolve to the same UID."""
    first = SimpleNamespace(context={"unique_id": "000000111"}, init_data=None)
    second = SimpleNamespace(context={"unique_id": "000000111"}, init_data=None)

    assert config_flow.IZoneConfigFlow.is_matching(first, second) is True


async def test_confirm_asserts_when_controller_data_is_missing(
    hass: HomeAssistant,
) -> None:
    """Confirm asserts when required controller data is unexpectedly missing."""
    controller = create_mock_controller("000000001", "192.0.2.1")

    with patch_discovered_controllers(controller):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)
        result = await async_follow_user_handoff(hass, result)

    # Corrupt flow-local state that the public path always sets before confirm.
    flow = hass.config_entries.flow._progress[result["flow_id"]]
    flow._discovered_controller_host = None
    with pytest.raises(AssertionError):
        await flow.async_step_confirm()


async def test_confirm_asserts_when_unique_id_is_not_string(
    hass: HomeAssistant,
) -> None:
    """Confirm asserts when flow unique_id is unexpectedly not a string."""
    controller = create_mock_controller("000000001", "192.0.2.1")

    with patch_discovered_controllers(controller):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)
        result = await async_follow_user_handoff(hass, result)

    flow = hass.config_entries.flow._progress[result["flow_id"]]
    flow.context["unique_id"] = None

    with pytest.raises(AssertionError):
        await flow.async_step_confirm({})


def test_async_fan_out_skips_uids_already_in_progress() -> None:
    """Fan-out skips noting discovery for UIDs already in progress."""
    candidate = endpoint_from_controller(
        create_mock_controller("000000002", "192.0.2.2")
    )
    # Drive the helper with a stub flow: happy-path fan-out tests only cover the
    # "note missing UIDs" branch, not the already-in-progress skip.
    fake_flow = SimpleNamespace(
        hass=object(),
        _async_current_ids=Mock(return_value=set()),
        _async_in_progress=Mock(return_value=[{"context": {"unique_id": "000000002"}}]),
    )

    with patch.object(izone_discovery, "async_note_integration_discovery") as mock_note:
        config_flow.IZoneConfigFlow._async_fan_out_discovered_endpoints(
            fake_flow,
            [candidate],
            selected_uid="000000001",
        )

    mock_note.assert_not_called()


async def test_homekit_aborts_for_ignored_uid(
    hass: HomeAssistant,
) -> None:
    """HomeKit setup aborts for UIDs that have been ignored."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000001",
        source=config_entries.SOURCE_IGNORE,
        data={},
    ).add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.izone.discovery.async_discover_all_endpoints",
        ) as mock_discover_all,
        patch(
            "homeassistant.components.izone.discovery.async_discover_endpoint",
        ) as mock_discover_one,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_HOMEKIT},
            data=_make_homekit_info("iZone 000000001", "192.0.2.3"),
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_discover_all.assert_not_called()
    mock_discover_one.assert_not_called()


@pytest.mark.usefixtures("mock_entry_setup")
async def test_user_menu_always_offers_search_and_host(
    hass: HomeAssistant,
) -> None:
    """User start is always a menu, including when an entry is already loaded."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000001",
        data={CONF_HOST: "192.0.2.1"},
        version=2,
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "user"
    assert result["menu_options"] == ["discover", "manual_host"]


@pytest.mark.usefixtures("mock_entry_setup")
async def test_user_manual_host_success_shelves_and_handoff(
    hass: HomeAssistant,
) -> None:
    """Probe of an unknown host schedules a shelf flow and hands off."""
    controller = create_mock_controller("000000001", "192.0.2.55")
    with patch_discovered_controllers(controller):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_choose_manual_host(hass, result)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.55"}
        )
        result = await async_follow_user_handoff(hass, result)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "iZone 000000001"
    assert result["data"] == {CONF_HOST: "192.0.2.55"}
    assert result["result"].unique_id == "000000001"


@pytest.mark.usefixtures("mock_entry_setup")
async def test_user_manual_host_matching_shelf_skips_probe(
    hass: HomeAssistant,
) -> None:
    """Typing a host already on the Discovered shelf hands off without probing."""
    controller = create_mock_controller("000000001", "192.0.2.55")
    with (
        patch_discovered_controllers(controller),
        patch(
            "homeassistant.components.izone.discovery.async_discover_by_host",
            new=AsyncMock(),
        ) as mock_probe,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)
        result = await async_follow_user_handoff(hass, result)
        shelf_flow_id = result["flow_id"]

        menu = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        host_form = await async_choose_manual_host(hass, menu)
        result = await hass.config_entries.flow.async_configure(
            host_form["flow_id"], {CONF_HOST: "192.0.2.55"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "continue_setup"
    assert result["next_flow"] == (config_entries.FlowType.CONFIG_FLOW, shelf_flow_id)
    mock_probe.assert_not_called()


@pytest.mark.usefixtures("mock_entry_setup")
async def test_user_manual_host_handoff_by_uid_when_shelf_host_stale(
    hass: HomeAssistant,
) -> None:
    """Stale shelf host is replaced; handoff confirm/create use the probed host."""
    stale = create_mock_controller("000000001", "10.0.0.1")
    current = create_mock_controller("000000001", "192.0.2.55")
    with patch_discovered_controllers(stale):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)
        result = await async_follow_user_handoff(hass, result)
        stale_shelf_flow_id = result["flow_id"]

    with patch_discovered_controllers(current):
        menu = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        host_form = await async_choose_manual_host(hass, menu)
        result = await hass.config_entries.flow.async_configure(
            host_form["flow_id"], {CONF_HOST: "192.0.2.55"}
        )

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "continue_setup"
        next_flow = result["next_flow"]
        assert next_flow is not None
        _flow_type, shelf_flow_id = next_flow
        assert shelf_flow_id != stale_shelf_flow_id

        result = await async_follow_user_handoff(hass, result)
        assert result["description_placeholders"]["host"] == "192.0.2.55"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: "192.0.2.55"}
    assert result["result"].unique_id == "000000001"
    assert stale_shelf_flow_id not in hass.config_entries.flow._progress


@pytest.mark.usefixtures("mock_entry_setup")
async def test_user_manual_host_ignores_yaml_exclude(
    hass: HomeAssistant,
) -> None:
    """Enter host sets up a controller listed in YAML exclude."""
    await async_load_yaml_exclude(hass, "000000001")
    controller = create_mock_controller("000000001", "192.0.2.55")

    with patch_discovered_controllers(controller):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_choose_manual_host(hass, result)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.55"}
        )
        result = await async_follow_user_handoff(hass, result)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "000000001"


@pytest.mark.usefixtures("mock_entry_setup")
async def test_user_manual_host_ignored_uid_confirms_without_unique_id(
    hass: HomeAssistant,
) -> None:
    """Typed host of an ignored UID confirms in-flow and replaces Ignore on create."""
    ignored = MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000001",
        source=config_entries.SOURCE_IGNORE,
        data={},
    )
    ignored.add_to_hass(hass)
    controller = create_mock_controller("000000001", "192.0.2.55")

    with patch_discovered_controllers(controller):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_choose_manual_host(hass, result)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.55"}
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "confirm"
        user_progress = hass.config_entries.flow.async_get(result["flow_id"])
        assert user_progress["context"].get("unique_id") is None

        retry = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        retry = await async_choose_manual_host(hass, retry)
        retry = await hass.config_entries.flow.async_configure(
            retry["flow_id"], {CONF_HOST: "192.0.2.55"}
        )
        assert retry["type"] is FlowResultType.FORM
        assert retry["step_id"] == "confirm"

        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "000000001"
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].source != config_entries.SOURCE_IGNORE


INVALID_HOST_CASES = [
    pytest.param("   ", {CONF_HOST: "required"}, id="empty"),
    pytest.param("http://192.0.2.1", {CONF_HOST: "invalid_host"}, id="url"),
    pytest.param("192.0.2.1:80", {CONF_HOST: "invalid_host"}, id="port"),
    pytest.param("2001:db8::1", {CONF_HOST: "ipv6_not_supported"}, id="ipv6"),
    pytest.param(
        "[2001:db8::1]", {CONF_HOST: "ipv6_not_supported"}, id="ipv6-brackets"
    ),
]


@pytest.mark.usefixtures("mock_entry_setup")
@pytest.mark.parametrize(("typed_host", "errors"), INVALID_HOST_CASES)
async def test_user_manual_host_invalid_rejected(
    hass: HomeAssistant, typed_host: str, errors: dict[str, str]
) -> None:
    """A host that can't be probed is a field error, without a probe."""
    with patch(
        "homeassistant.components.izone.discovery.async_discover_by_host",
        new=AsyncMock(),
    ) as mock_probe:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_choose_manual_host(hass, result)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: typed_host}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_host"
    assert result["errors"] == errors
    mock_probe.assert_not_awaited()

    await _async_submit_reachable_host(
        hass, result, create_mock_controller("000000001", "192.0.2.55")
    )


@pytest.mark.usefixtures("mock_entry_setup")
@pytest.mark.parametrize(
    ("failure", "error"),
    [
        pytest.param(pizone.VerifyFailure.NO_REPLY, "cannot_connect", id="no-reply"),
        pytest.param(
            pizone.VerifyFailure.UNRESOLVED, "host_unresolved", id="unresolved"
        ),
        pytest.param(
            pizone.VerifyFailure.UNREADABLE, "unreadable_reply", id="unreadable"
        ),
    ],
)
async def test_user_manual_host_unreachable(
    hass: HomeAssistant, failure: pizone.VerifyFailure, error: str
) -> None:
    """A host that fails the HTTP check redisplays the form with the reason."""
    with patch(
        "homeassistant.components.izone.discovery.async_discover_by_host",
        new=AsyncMock(side_effect=pizone.EndpointVerifyError("192.0.2.99", failure)),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_choose_manual_host(hass, result)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.99"}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_host"
    assert result["errors"] == {"base": error}

    await _async_submit_reachable_host(
        hass, result, create_mock_controller("000000001", "192.0.2.99")
    )


async def _async_manual_host_for_configured(
    hass: HomeAssistant, typed_host: str
) -> config_entries.ConfigFlowResult:
    """Submit Enter host with a host that reaches controller 000000001."""
    endpoint = ControllerEndpoint(uid="000000001", host="192.0.2.1")
    with patch(
        "homeassistant.components.izone.discovery.async_discover_by_host",
        new=AsyncMock(return_value=endpoint),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_choose_manual_host(hass, result)
        return await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: typed_host}
        )


@pytest.mark.usefixtures("mock_entry_setup")
async def test_user_manual_host_configured_same_host_aborts(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Enter host with a configured controller's stored host aborts unchanged."""
    mock_config_entry.add_to_hass(hass)

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        result = await _async_manual_host_for_configured(hass, "192.0.2.1")

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data == {CONF_HOST: "192.0.2.1"}
    mock_reload.assert_not_called()


@pytest.mark.usefixtures("mock_entry_setup")
@pytest.mark.parametrize(
    ("state", "host_name_calls", "reloaded"),
    [
        pytest.param(
            ConfigEntryState.LOADED,
            [call("000000001", "izone.example")],
            False,
            id="loaded",
        ),
        pytest.param(ConfigEntryState.SETUP_RETRY, [], True, id="setup-retry"),
    ],
)
async def test_user_manual_host_configured_new_host_updates_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    state: ConfigEntryState,
    host_name_calls: list[_Call],
    reloaded: bool,
) -> None:
    """Enter host with a new host for a configured controller offers to save it."""
    mock_config_entry.add_to_hass(hass)
    mock_config_entry.mock_state(hass, state)

    result = await _async_manual_host_for_configured(hass, "izone.example")

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm_update_host"
    assert result["description_placeholders"] == {
        "controller_uid": "000000001",
        "title": "iZone 000000001",
        "old_host": "192.0.2.1",
        "new_host": "izone.example",
    }

    service = Mock()
    with (
        patch(
            "homeassistant.components.izone.discovery.async_ensure_discovery",
            new=AsyncMock(return_value=service),
        ),
        patch.object(hass.config_entries, "async_schedule_reload") as mock_reload,
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "host_updated"
    assert result["description_placeholders"] == {"title": "iZone 000000001"}
    assert mock_config_entry.data == {CONF_HOST: "izone.example"}
    assert service.set_host_name.call_args_list == host_name_calls
    assert mock_reload.called is reloaded


@pytest.mark.usefixtures("mock_entry_setup")
async def test_user_manual_host_configured_without_host_saves_it(
    hass: HomeAssistant,
) -> None:
    """Enter host saves the host of an upgraded entry that has none, unasked."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="iZone 000000001",
        unique_id="000000001",
        data={},
        version=2,
    )
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.SETUP_RETRY)

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        result = await _async_manual_host_for_configured(hass, "izone.example")

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "host_updated"
    assert result["description_placeholders"] == {"title": "iZone 000000001"}
    assert entry.data == {CONF_HOST: "izone.example"}
    mock_reload.assert_called_once_with(entry.entry_id)


@pytest.mark.usefixtures("mock_create_discovery")
async def test_user_manual_host_fixes_entry_in_setup_retry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_controller: Mock,
    mock_discovery_service: Mock,
) -> None:
    """Saving a working host for an entry that can't connect loads it at once."""
    mock_discovery_service.create_controller.side_effect = [
        pizone.EndpointVerifyError("192.0.2.1", pizone.VerifyFailure.NO_REPLY),
        mock_controller,
    ]
    mock_config_entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    mock_discovery_service.discover_by_host = AsyncMock(
        return_value=ControllerEndpoint(uid="000000001", host="192.0.2.77")
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await async_choose_manual_host(hass, result)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "izone.example"}
    )
    assert result["step_id"] == "confirm_update_host"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "host_updated"
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.data == {CONF_HOST: "izone.example"}
    assert mock_discovery_service.create_controller.await_args.args == (
        "000000001",
        "izone.example",
    )


@pytest.mark.usefixtures("mock_entry_setup")
async def test_user_manual_host_unpaired_stays_on_form(hass: HomeAssistant) -> None:
    """Unpaired placeholder UID redisplays Enter host with an error."""
    with patch(
        "homeassistant.components.izone.discovery.async_discover_by_host",
        new=AsyncMock(side_effect=pizone.UnpairedBridgeError("unpaired")),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_choose_manual_host(hass, result)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.111"}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_host"
    assert result["errors"] == {"base": "unpaired_bridge"}

    await _async_submit_reachable_host(
        hass, result, create_mock_controller("000000001", "192.0.2.111")
    )


async def test_user_manual_host_discovery_bind_fails(hass: HomeAssistant) -> None:
    """UDP bind failure during Enter host probe aborts discovery_failed."""
    with patch(
        "homeassistant.components.izone.discovery.async_discover_by_host",
        new=AsyncMock(side_effect=OSError("bind failed")),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_choose_manual_host(hass, result)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.55"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "discovery_failed"


@pytest.mark.usefixtures("mock_entry_setup")
async def test_user_manual_host_typed_name_replaces_shelf_card(
    hass: HomeAssistant,
) -> None:
    """A typed name for a controller on the shelf replaces its card, keeping the name."""
    controller = create_mock_controller("000000001", "192.0.2.55")
    endpoint = endpoint_from_controller(controller)
    with (
        patch_discovered_controllers(controller),
        patch(
            "homeassistant.components.izone.discovery.async_discover_by_host",
            new=AsyncMock(return_value=endpoint),
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)
        result = await async_follow_user_handoff(hass, result)
        shelf_flow_id = result["flow_id"]

        menu = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        host_form = await async_choose_manual_host(hass, menu)
        result = await hass.config_entries.flow.async_configure(
            host_form["flow_id"], {CONF_HOST: "izone.example"}
        )

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "continue_setup"
        assert shelf_flow_id not in hass.config_entries.flow._progress
        result = await hass.config_entries.flow.async_configure(
            result["next_flow"][1], {}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "000000001"
    assert result["data"] == {CONF_HOST: "izone.example"}


@pytest.mark.usefixtures("mock_entry_setup")
async def test_user_manual_host_typed_ip_replaces_name_shelf_card(
    hass: HomeAssistant,
) -> None:
    """A typed IP replaces a card an earlier Enter host shelved with a name."""
    shelf = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
            "unique_id": "000000001",
        },
        data={CONF_HOST: "izone.example"},
    )
    endpoint = ControllerEndpoint(uid="000000001", host="192.0.2.55")
    with patch(
        "homeassistant.components.izone.discovery.async_discover_by_host",
        new=AsyncMock(return_value=endpoint),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_choose_manual_host(hass, result)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.55"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "continue_setup"
    assert shelf["flow_id"] not in hass.config_entries.flow._progress
    result = await hass.config_entries.flow.async_configure(result["next_flow"][1], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "000000001"
    assert result["data"] == {CONF_HOST: "192.0.2.55"}


@pytest.mark.usefixtures("mock_entry_setup")
async def test_user_manual_host_probe_shelved_same_host(hass: HomeAssistant) -> None:
    """A card the probe itself shelved at the typed host is kept and handed off."""
    endpoint = ControllerEndpoint(uid="000000001", host="192.0.2.55")
    shelf_flow_ids: list[str] = []

    async def _probe_and_discover(hass: HomeAssistant, host: str) -> ControllerEndpoint:
        shelf = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
                "unique_id": endpoint.uid,
            },
            data={CONF_HOST: host},
        )
        shelf_flow_ids.append(shelf["flow_id"])
        return endpoint

    with patch(
        "homeassistant.components.izone.discovery.async_discover_by_host",
        new=AsyncMock(side_effect=_probe_and_discover),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_choose_manual_host(hass, result)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.55"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "continue_setup"
    assert result["next_flow"] == (
        config_entries.FlowType.CONFIG_FLOW,
        shelf_flow_ids[0],
    )
    assert [
        flow["flow_id"]
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    ] == shelf_flow_ids


@pytest.mark.usefixtures("mock_entry_setup")
async def test_user_manual_host_shelve_miss_stays_on_form(
    hass: HomeAssistant,
) -> None:
    """If shelving does not produce a shelf card, stay on Enter host."""
    endpoint = endpoint_from_controller(
        create_mock_controller("000000001", "192.0.2.55")
    )
    with (
        patch(
            "homeassistant.components.izone.discovery.async_discover_by_host",
            new=AsyncMock(return_value=endpoint),
        ),
        patch(
            "homeassistant.components.izone.config_flow.IZoneConfigFlow."
            "_async_shelve_integration_discovery_flow",
            new=AsyncMock(),
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_choose_manual_host(hass, result)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.55"}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_host"
    assert result["errors"] == {"base": "no_devices_found"}

    await _async_submit_reachable_host(
        hass, result, create_mock_controller("000000001", "192.0.2.55")
    )


@pytest.mark.usefixtures("mock_entry_setup")
@pytest.mark.parametrize(
    "typed_host",
    [
        pytest.param("192.0.2.77", id="ip"),
        pytest.param("izone.example", id="hostname"),
    ],
)
@pytest.mark.parametrize(
    ("state", "host_name_called", "reloaded"),
    [
        pytest.param(ConfigEntryState.LOADED, True, False, id="loaded"),
        pytest.param(ConfigEntryState.SETUP_RETRY, False, True, id="setup-retry"),
    ],
)
async def test_reconfigure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    typed_host: str,
    state: ConfigEntryState,
    host_name_called: bool,
    reloaded: bool,
) -> None:
    """Reconfigure stores the typed host when it reaches the same controller."""
    mock_config_entry.add_to_hass(hass)
    mock_config_entry.mock_state(hass, state)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["description_placeholders"] == {"controller_uid": "000000001"}

    endpoint = ControllerEndpoint(uid="000000001", host="192.0.2.77")
    service = Mock()
    with (
        patch(
            "homeassistant.components.izone.discovery.async_discover_by_host",
            new=AsyncMock(return_value=endpoint),
        ) as mock_probe,
        patch(
            "homeassistant.components.izone.discovery.async_ensure_discovery",
            new=AsyncMock(return_value=service),
        ),
        patch.object(hass.config_entries, "async_schedule_reload") as mock_reload,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: f" {typed_host} "}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == {CONF_HOST: typed_host}
    mock_probe.assert_awaited_once_with(hass, typed_host)
    assert service.set_host_name.call_args_list == (
        [call("000000001", typed_host)] if host_name_called else []
    )
    assert mock_reload.called is reloaded


async def _async_reconfigure_to_original_controller(
    hass: HomeAssistant,
    result: config_entries.ConfigFlowResult,
    entry: MockConfigEntry,
) -> None:
    """Submit an address that reaches the entry's controller and assert success."""
    endpoint = ControllerEndpoint(uid="000000001", host="192.0.2.77")
    with patch(
        "homeassistant.components.izone.discovery.async_discover_by_host",
        new=AsyncMock(return_value=endpoint),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.77"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {CONF_HOST: "192.0.2.77"}


@pytest.mark.usefixtures("mock_entry_setup")
@pytest.mark.parametrize(
    ("lookup", "errors"),
    [
        pytest.param(
            AsyncMock(
                side_effect=pizone.EndpointVerifyError(
                    "192.0.2.99", pizone.VerifyFailure.NO_REPLY
                )
            ),
            {"base": "cannot_connect"},
            id="no-reply",
        ),
        pytest.param(
            AsyncMock(
                side_effect=pizone.EndpointVerifyError(
                    "192.0.2.99", pizone.VerifyFailure.UNRESOLVED
                )
            ),
            {"base": "host_unresolved"},
            id="unresolved",
        ),
        pytest.param(
            AsyncMock(
                side_effect=pizone.EndpointVerifyError(
                    "192.0.2.99", pizone.VerifyFailure.UNREADABLE
                )
            ),
            {"base": "unreadable_reply"},
            id="unreadable",
        ),
        pytest.param(
            AsyncMock(side_effect=pizone.UnpairedBridgeError("unpaired")),
            {"base": "unpaired_bridge"},
            id="unpaired",
        ),
    ],
)
async def test_reconfigure_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    lookup: AsyncMock,
    errors: dict[str, str],
) -> None:
    """Probe failures stay on the reconfigure form and leave the entry unchanged."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)

    with patch(
        "homeassistant.components.izone.discovery.async_discover_by_host",
        new=lookup,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.99"}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == errors
    assert mock_config_entry.data == {CONF_HOST: "192.0.2.1"}

    await _async_reconfigure_to_original_controller(hass, result, mock_config_entry)


@pytest.mark.usefixtures("mock_entry_setup")
@pytest.mark.parametrize(("typed_host", "errors"), INVALID_HOST_CASES)
async def test_reconfigure_invalid_host(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    typed_host: str,
    errors: dict[str, str],
) -> None:
    """A host that can't be probed is a field error, without a probe."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)

    with patch(
        "homeassistant.components.izone.discovery.async_discover_by_host",
        new=AsyncMock(),
    ) as mock_probe:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: typed_host}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors
    mock_probe.assert_not_awaited()

    await _async_reconfigure_to_original_controller(hass, result, mock_config_entry)


@pytest.mark.usefixtures("mock_entry_setup")
@pytest.mark.parametrize(
    ("source", "data", "error"),
    [
        pytest.param(
            config_entries.SOURCE_USER,
            {CONF_HOST: "192.0.2.88"},
            "wrong_controller_configured",
            id="configured-same-host",
        ),
        pytest.param(
            config_entries.SOURCE_IGNORE,
            {},
            "wrong_controller_ignored",
            id="ignored",
        ),
    ],
)
async def test_reconfigure_other_known_controller(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    source: str,
    data: dict[str, str],
    error: str,
) -> None:
    """A known controller already at the typed host is reported and left unchanged."""
    mock_config_entry.add_to_hass(hass)
    other = MockConfigEntry(
        domain=DOMAIN, unique_id="000000002", source=source, data=data, version=2
    )
    other.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)

    endpoint = ControllerEndpoint(uid="000000002", host="192.0.2.88")
    with patch(
        "homeassistant.components.izone.discovery.async_discover_by_host",
        new=AsyncMock(return_value=endpoint),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.88"}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert result["description_placeholders"] == {
        "controller_uid": "000000001",
        "host": "192.0.2.88",
        "found_uid": "000000002",
    }
    assert other.data == data
    assert mock_config_entry.data == {CONF_HOST: "192.0.2.1"}

    await _async_reconfigure_to_original_controller(hass, result, mock_config_entry)


@pytest.mark.usefixtures("mock_entry_setup")
@pytest.mark.parametrize(
    ("other_data", "state", "host_name_calls", "reloaded"),
    [
        pytest.param(
            {CONF_HOST: "192.0.2.88"},
            ConfigEntryState.LOADED,
            [call("000000002", "izone2.example")],
            False,
            id="loaded",
        ),
        pytest.param(
            {CONF_HOST: "192.0.2.88"},
            ConfigEntryState.SETUP_RETRY,
            [],
            True,
            id="setup-retry",
        ),
        pytest.param({}, ConfigEntryState.SETUP_RETRY, [], True, id="no-host"),
    ],
)
async def test_reconfigure_other_configured_new_host_updates_it(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    other_data: dict[str, str],
    state: ConfigEntryState,
    host_name_calls: list[_Call],
    reloaded: bool,
) -> None:
    """A new host for another configured controller is saved to that controller."""
    mock_config_entry.add_to_hass(hass)
    other = MockConfigEntry(
        domain=DOMAIN,
        title="iZone 000000002",
        unique_id="000000002",
        data=other_data,
        version=2,
    )
    other.add_to_hass(hass)
    other.mock_state(hass, state)
    result = await mock_config_entry.start_reconfigure_flow(hass)

    endpoint = ControllerEndpoint(uid="000000002", host="192.0.2.88")
    service = Mock()
    with (
        patch(
            "homeassistant.components.izone.discovery.async_discover_by_host",
            new=AsyncMock(return_value=endpoint),
        ),
        patch(
            "homeassistant.components.izone.discovery.async_ensure_discovery",
            new=AsyncMock(return_value=service),
        ),
        patch.object(hass.config_entries, "async_schedule_reload") as mock_reload,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "izone2.example"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "host_updated"
    assert result["description_placeholders"] == {"title": "iZone 000000002"}
    assert other.data == {CONF_HOST: "izone2.example"}
    assert mock_config_entry.data == {CONF_HOST: "192.0.2.1"}
    assert service.set_host_name.call_args_list == host_name_calls
    assert mock_reload.called is reloaded


@pytest.mark.usefixtures("mock_entry_setup")
async def test_reconfigure_new_controller(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """A new controller at the typed host is reported and shelved with that host."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)

    endpoint = ControllerEndpoint(uid="000000002", host="192.0.2.88")
    with patch(
        "homeassistant.components.izone.discovery.async_discover_by_host",
        new=AsyncMock(return_value=endpoint),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "izone2.example"}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "wrong_controller_new"}
    shelf = [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == config_entries.SOURCE_INTEGRATION_DISCOVERY
    ]
    assert [
        (flow["context"]["unique_id"], flow["context"]["title_placeholders"]["host"])
        for flow in shelf
    ] == [("000000002", "izone2.example")]

    await _async_reconfigure_to_original_controller(hass, result, mock_config_entry)


@pytest.mark.usefixtures("mock_entry_setup")
async def test_reconfigure_new_controller_already_shelved(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """A shelf card that already has the typed host is kept, not replaced."""
    mock_config_entry.add_to_hass(hass)
    shelf = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
            "unique_id": "000000002",
        },
        data={CONF_HOST: "192.0.2.88"},
    )
    result = await mock_config_entry.start_reconfigure_flow(hass)

    endpoint = ControllerEndpoint(uid="000000002", host="192.0.2.88")
    with patch(
        "homeassistant.components.izone.discovery.async_discover_by_host",
        new=AsyncMock(return_value=endpoint),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.88"}
        )

    assert result["errors"] == {"base": "wrong_controller_new"}
    assert [
        flow["flow_id"]
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == config_entries.SOURCE_INTEGRATION_DISCOVERY
    ] == [shelf["flow_id"]]

    await _async_reconfigure_to_original_controller(hass, result, mock_config_entry)


async def test_reconfigure_discovery_bind_fails(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """UDP bind failure during the reconfigure probe aborts discovery_failed."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)

    with patch(
        "homeassistant.components.izone.discovery.async_discover_by_host",
        new=AsyncMock(side_effect=OSError("bind failed")),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.77"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "discovery_failed"
    assert mock_config_entry.data == {CONF_HOST: "192.0.2.1"}
