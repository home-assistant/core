"""Tests for iZone config flow."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, _Call, call, patch

import pizone
from pizone import ControllerEndpoint
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.izone import config_flow, discovery as izone_discovery
from homeassistant.components.izone.const import DOMAIN
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.discovery_flow import DiscoveryKey
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.translation import async_get_translations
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


DISCOVERY_SOURCES = pytest.mark.parametrize(
    ("context", "discovery_data"),
    [
        pytest.param(
            {
                "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
                "unique_id": "000000001",
            },
            {CONF_HOST: "192.0.2.1"},
            id="integration_discovery",
        ),
        pytest.param(
            {"source": config_entries.SOURCE_HOMEKIT},
            _make_homekit_info("iZone 000000001"),
            id="homekit",
        ),
    ],
)


async def _async_assert_legacy_conflict_description(
    hass: HomeAssistant,
    result: config_entries.ConfigFlowResult,
    legacy: MockConfigEntry,
) -> None:
    """Render the actionable conflict message using actual config translations."""
    translations = await async_get_translations(hass, "en", "config", {DOMAIN})
    assert result["description_placeholders"] == {
        "entry_title": legacy.title,
        "controller_uid": "000000001",
    }
    description = translations[
        "component.izone.config.abort.legacy_entry_conflict"
    ].format(**result["description_placeholders"])
    assert description == (
        f'The saved iZone entry "{legacy.title}" has unresolved controller history '
        "for 000000001. Review its controller ownership and matching ignored "
        "discoveries in Settings > Devices & services, or contact the integration "
        "maintainer before retrying. This setup flow has kept the entry and its settings."
    )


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
    """Mock iZone discovery waits so tests do not sleep for real scan timeouts."""
    with (
        patch(
            "homeassistant.components.izone.discovery.DISCOVERY_IDLE_SECONDS",
            0.04,
        ),
        patch(
            "homeassistant.components.izone.config_flow.USER_SCAN_WAIT_SECONDS",
            0,
        ),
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
        "homeassistant.components.izone.discovery.async_scan",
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

    async def _blocked_scan(_hass: HomeAssistant) -> None:
        await release.wait()

    with patch(
        "homeassistant.components.izone.discovery.async_scan",
        new=AsyncMock(side_effect=_blocked_scan),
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


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
@pytest.mark.parametrize(
    ("disabled_by", "expected_state", "reload_calls", "component_loaded"),
    [
        pytest.param(
            None,
            ConfigEntryState.LOADED,
            [call("hostless_entry")],
            True,
            id="enabled",
        ),
        pytest.param(
            ConfigEntryDisabler.USER,
            ConfigEntryState.NOT_LOADED,
            [],
            False,
            id="disabled",
        ),
    ],
)
async def test_manual_host_missing_saved_host_retains_entry_identity(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    disabled_by: ConfigEntryDisabler | None,
    expected_state: ConfigEntryState,
    reload_calls: list[_Call],
    component_loaded: bool,
) -> None:
    """A bound entry without a saved host saves its verified host immediately without replacement."""
    uid = "000000001"
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="hostless_entry",
        unique_id=uid,
        title="Living Room AC",
        data={},
        options={"preserved_option": True},
        version=2,
        minor_version=2,
        disabled_by=disabled_by,
    )
    entry.add_to_hass(hass)
    controller = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, uid)}
    )
    device_registry.async_update_device(controller.id, name_by_user="Main AC")
    zone = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, uid, 0)},  # type: ignore[arg-type]
        via_device_id=controller.id,
    )
    climate = entity_registry.async_get_or_create(
        "climate",
        DOMAIN,
        f"{uid}_z1",
        config_entry=entry,
        device_id=zone.id,
        suggested_object_id="preserved_zone",
    )
    entity_registry.async_update_entity(climate.entity_id, name="My Zone")
    assert DOMAIN not in hass.config.components

    with patch.object(
        hass.config_entries,
        "async_schedule_reload",
        wraps=hass.config_entries.async_schedule_reload,
    ) as reload:
        result = await _async_manual_host_for_configured(hass, "izone.example")
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "host_updated"
    assert reload.call_args_list == reload_calls
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.unique_id == uid
    assert entry.title == "Living Room AC"
    assert entry.data == {CONF_HOST: "izone.example"}
    assert entry.options == {"preserved_option": True}
    assert entry.disabled_by is disabled_by
    assert entry.state is expected_state
    assert (DOMAIN in hass.config.components) is component_loaded
    assert device_registry.async_get(controller.id).name_by_user == "Main AC"
    assert device_registry.async_get(zone.id) is not None
    restored = entity_registry.async_get(climate.entity_id)
    assert restored is not None
    assert restored.config_entry_id == entry.entry_id
    assert restored.device_id == zone.id
    assert restored.name == "My Zone"


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_manual_host_update_keeps_disabled_entry_unloaded(
    hass: HomeAssistant,
) -> None:
    """Saving a new host for a disabled configured entry does not start setup."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000001",
        title="Living Room AC",
        data={CONF_HOST: "192.0.2.2"},
        options={"preserved_option": True},
        version=2,
        minor_version=2,
        disabled_by=ConfigEntryDisabler.USER,
    )
    entry.add_to_hass(hass)
    result = await _async_manual_host_for_configured(hass, "izone.example")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm_update_host"
    assert result["description_placeholders"]["old_host"] == "192.0.2.2"
    assert entry.data == {CONF_HOST: "192.0.2.2"}

    with patch.object(
        hass.config_entries,
        "async_schedule_reload",
        wraps=hass.config_entries.async_schedule_reload,
    ) as reload:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()

    reload.assert_not_called()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "host_updated"
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.unique_id == "000000001"
    assert entry.title == "Living Room AC"
    assert entry.data == {CONF_HOST: "izone.example"}
    assert entry.options == {"preserved_option": True}
    assert entry.disabled_by is ConfigEntryDisabler.USER
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert DOMAIN not in hass.config.components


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


@pytest.fixture(params=["controller_device", "zone_device", "climate_entity"])
def disabled_legacy_registry(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    request: pytest.FixtureRequest,
) -> tuple[MockConfigEntry, dr.DeviceEntry | None, er.RegistryEntry]:
    """Register one independent source of a disabled legacy controller's identity."""
    uid = "000000001"
    legacy = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        title="Living Room AC",
        data={"preserved_data": True, CONF_HOST: "192.0.2.99"},
        options={"preserved_option": True},
        version=1,
        minor_version=0,
        disabled_by=ConfigEntryDisabler.USER,
    )
    legacy.add_to_hass(hass)
    device = None
    if request.param != "climate_entity":
        identifier = (
            (DOMAIN, uid, 0) if request.param == "zone_device" else (DOMAIN, uid)
        )
        device = device_registry.async_get_or_create(
            config_entry_id=legacy.entry_id, identifiers={identifier}
        )
        device_registry.async_update_device(device.id, name_by_user="Main AC")
    climate_uid = uid if request.param == "climate_entity" else f"{uid}_z1"
    climate = entity_registry.async_get_or_create(
        "climate",
        DOMAIN,
        climate_uid,
        config_entry=legacy,
        device_id=device.id if device else None,
        suggested_object_id="my_aircon",
    )
    entity_registry.async_update_entity(climate.entity_id, name="My AC")
    return legacy, device, climate


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
@DISCOVERY_SOURCES
async def test_discovery_preserves_disabled_legacy_registry_identity(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    disabled_legacy_registry: tuple[
        MockConfigEntry, dr.DeviceEntry | None, er.RegistryEntry
    ],
    context: dict,
    discovery_data: dict | SimpleNamespace,
    mock_discovery_service: Mock,
) -> None:
    """Passive discovery binds one registry identity without setting up or replacing it."""
    legacy, _, climate = disabled_legacy_registry
    devices_before = {
        device.id: device.name_by_user
        for device in dr.async_entries_for_config_entry(
            device_registry, legacy.entry_id
        )
    }
    with patch.object(hass.config_entries, "async_remove") as remove:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context=context.copy(), data=deepcopy(discovery_data)
        )
    remove.assert_not_called()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_entries(DOMAIN) == [legacy]
    assert legacy.unique_id == "000000001"
    assert legacy.title == "Living Room AC"
    assert legacy.options == {"preserved_option": True}
    assert legacy.data == {"preserved_data": True}
    assert legacy.disabled_by is ConfigEntryDisabler.USER
    assert legacy.state is ConfigEntryState.NOT_LOADED
    assert DOMAIN not in hass.config.components
    restored = entity_registry.async_get(climate.entity_id)
    assert restored is not None
    assert restored.config_entry_id == legacy.entry_id
    assert restored.name == "My AC"
    assert restored.device_id == climate.device_id
    assert {
        device.id: device.name_by_user
        for device in dr.async_entries_for_config_entry(
            device_registry, legacy.entry_id
        )
    } == devices_before
    mock_discovery_service.create_controller.assert_not_called()


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_manual_host_preserves_disabled_legacy_registry_identity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    disabled_legacy_registry: tuple[
        MockConfigEntry, dr.DeviceEntry | None, er.RegistryEntry
    ],
    mock_discovery_service: Mock,
) -> None:
    """An explicit host update retains the disabled legacy entry and its identities."""
    legacy, _, climate = disabled_legacy_registry
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await async_choose_manual_host(hass, result)
    with (
        patch_discovered_controllers(create_mock_controller("000000001", "192.0.2.1")),
        patch.object(hass.config_entries, "async_remove") as remove,
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.1"}
        )
        await hass.async_block_till_done()
    remove.assert_not_called()
    reload.assert_not_called()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "host_updated"
    assert hass.config_entries.async_entries(DOMAIN) == [legacy]
    assert legacy.unique_id == "000000001"
    assert legacy.title == "Living Room AC"
    assert legacy.options == {"preserved_option": True}
    assert legacy.data == {"preserved_data": True, CONF_HOST: "192.0.2.1"}
    assert legacy.disabled_by is ConfigEntryDisabler.USER
    assert legacy.state is ConfigEntryState.NOT_LOADED
    assert DOMAIN not in hass.config.components
    restored = entity_registry.async_get(climate.entity_id)
    assert restored is not None
    assert restored.config_entry_id == legacy.entry_id
    assert restored.name == "My AC"
    assert restored.device_id == climate.device_id
    mock_discovery_service.create_controller.assert_not_called()


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
@DISCOVERY_SOURCES
async def test_discovery_preserves_ambiguous_disabled_legacy_entry(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    context: dict,
    discovery_data: dict | SimpleNamespace,
) -> None:
    """A matching advertisement must leave ambiguous legacy history for setup."""
    legacy = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        data={},
        options={"preserved_option": True},
        version=2,
        minor_version=1,
        disabled_by=ConfigEntryDisabler.USER,
    )
    legacy.add_to_hass(hass)
    devices = [
        device_registry.async_get_or_create(
            config_entry_id=legacy.entry_id, identifiers={(DOMAIN, uid)}
        )
        for uid in ("000000001", "000000002")
    ]
    with patch.object(hass.config_entries, "async_remove") as remove:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context=context.copy(), data=deepcopy(discovery_data)
        )
    remove.assert_not_called()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "legacy_entry_conflict"
    await _async_assert_legacy_conflict_description(hass, result, legacy)
    assert hass.config_entries.async_entries(DOMAIN) == [legacy]
    assert legacy.unique_id == DOMAIN
    assert legacy.options == {"preserved_option": True}
    assert legacy.disabled_by is ConfigEntryDisabler.USER
    assert all(device_registry.async_get(device.id) for device in devices)
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_manual_host_preserves_ambiguous_disabled_legacy_entry(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A successful probe must not replace an ambiguous disabled legacy entry."""
    legacy = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        data={},
        options={"preserved_option": True},
        version=2,
        minor_version=1,
        disabled_by=ConfigEntryDisabler.USER,
    )
    legacy.add_to_hass(hass)
    for uid in ("000000001", "000000002"):
        device_registry.async_get_or_create(
            config_entry_id=legacy.entry_id, identifiers={(DOMAIN, uid)}
        )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await async_choose_manual_host(hass, result)
    with (
        patch_discovered_controllers(create_mock_controller("000000001", "192.0.2.1")),
        patch.object(hass.config_entries, "async_remove") as remove,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.1"}
        )
    remove.assert_not_called()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "legacy_entry_conflict"
    await _async_assert_legacy_conflict_description(hass, result, legacy)
    assert hass.config_entries.async_entries(DOMAIN) == [legacy]
    assert legacy.unique_id == DOMAIN
    assert legacy.options == {"preserved_option": True}
    assert legacy.disabled_by is ConfigEntryDisabler.USER
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
@pytest.mark.parametrize("uid", ["000000001", "000000002"])
async def test_homekit_leaves_unmatched_legacy_entry_untouched(
    hass: HomeAssistant,
    uid: str,
) -> None:
    """Empty legacy history survives a passive advertisement for either controller."""
    legacy = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        data={},
        options={"preserved_option": True},
        version=2,
        minor_version=1,
        disabled_by=ConfigEntryDisabler.USER,
    )
    legacy.add_to_hass(hass)
    with (
        patch_discovered_controllers(create_mock_controller(uid, "192.0.2.1")),
        patch.object(hass.config_entries, "async_remove") as remove,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_HOMEKIT},
            data=_make_homekit_info(f"iZone {uid}"),
        )
    remove.assert_not_called()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"
    assert hass.config_entries.async_get_entry(legacy.entry_id) is legacy
    assert legacy.unique_id == DOMAIN
    assert legacy.disabled_by is ConfigEntryDisabler.USER
    assert legacy.options == {"preserved_option": True}
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
@DISCOVERY_SOURCES
async def test_discovery_aborts_in_recovery_without_changing_legacy_entry(
    hass: HomeAssistant,
    context: dict,
    discovery_data: dict | SimpleNamespace,
    mock_discovery_service: Mock,
) -> None:
    """Recovery's empty registries must not permit matching or entry replacement."""
    legacy = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        data={},
        options={"preserved_option": True},
        version=2,
        minor_version=1,
        disabled_by=ConfigEntryDisabler.USER,
    )
    legacy.add_to_hass(hass)
    with (
        patch.object(hass.config, "recovery_mode", True),
        patch.object(hass.config_entries, "async_remove") as remove,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context=context.copy(), data=deepcopy(discovery_data)
        )
    remove.assert_not_called()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "recovery_mode"
    assert hass.config_entries.async_entries(DOMAIN) == [legacy]
    assert legacy.unique_id == DOMAIN
    assert legacy.options == {"preserved_option": True}
    assert legacy.disabled_by is ConfigEntryDisabler.USER
    assert DOMAIN not in hass.config.components
    mock_discovery_service.create_controller.assert_not_called()


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_manual_host_aborts_in_recovery_without_probe_or_mutation(
    hass: HomeAssistant,
    mock_discovery_service: Mock,
) -> None:
    """A manual flow must wait for normal-mode registries before probing."""
    legacy = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        data={},
        options={"preserved_option": True},
        version=2,
        minor_version=1,
        disabled_by=ConfigEntryDisabler.USER,
    )
    legacy.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await async_choose_manual_host(hass, result)
    with (
        patch.object(hass.config, "recovery_mode", True),
        patch.object(izone_discovery, "async_discover_by_host") as probe,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.1"}
        )
    probe.assert_not_called()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "recovery_mode"
    assert hass.config_entries.async_entries(DOMAIN) == [legacy]
    assert legacy.unique_id == DOMAIN
    assert legacy.options == {"preserved_option": True}
    assert legacy.disabled_by is ConfigEntryDisabler.USER
    mock_discovery_service.create_controller.assert_not_called()


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_confirmation_aborts_if_recovery_starts_while_pending(
    hass: HomeAssistant,
) -> None:
    """A pending confirmation must not create an entry in recovery mode."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
            "unique_id": "000000001",
        },
        data={CONF_HOST: "192.0.2.1"},
    )
    assert result["type"] is FlowResultType.FORM
    with patch.object(hass.config, "recovery_mode", True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "recovery_mode"
    assert not hass.config_entries.async_entries(DOMAIN)
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_concurrent_homekit_flows_preserve_legacy_and_ignore_without_removal(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Actual concurrent flows must not delete legacy history or its later ignore."""
    uid = "000000001"
    legacy = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        data={},
        options={"preserved_option": True},
        version=2,
        minor_version=1,
        disabled_by=ConfigEntryDisabler.USER,
    )
    legacy.add_to_hass(hass)
    ignored = MockConfigEntry(
        domain=DOMAIN, source=config_entries.SOURCE_IGNORE, unique_id=uid, data={}
    )
    ignored.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=legacy.entry_id, identifiers={(DOMAIN, uid)}
    )

    async def forbid_removal(entry_id: str) -> None:
        await asyncio.sleep(0)
        pytest.fail(f"Passive discovery tried to remove {entry_id}")

    with patch.object(
        hass.config_entries, "async_remove", side_effect=forbid_removal
    ) as remove:
        results = await asyncio.gather(
            hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": config_entries.SOURCE_HOMEKIT},
                data=_make_homekit_info(f"iZone {uid}"),
            ),
            hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": config_entries.SOURCE_HOMEKIT},
                data=_make_homekit_info(f"iZone {uid}"),
            ),
        )
    remove.assert_not_called()
    assert [result["type"] for result in results] == [
        FlowResultType.ABORT,
        FlowResultType.ABORT,
    ]
    assert [result["reason"] for result in results] == [
        "legacy_entry_conflict",
        "legacy_entry_conflict",
    ]
    assert hass.config_entries.async_get_entry(legacy.entry_id) is legacy
    assert hass.config_entries.async_get_entry(ignored.entry_id) is ignored
    assert legacy.unique_id == DOMAIN
    assert legacy.options == {"preserved_option": True}
    assert legacy.disabled_by is ConfigEntryDisabler.USER
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_homekit_preserves_multiple_legacy_claims_without_binding(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Do not choose an arbitrary owner when several legacy entries claim a UID."""
    uid = "000000001"
    entries = [
        MockConfigEntry(
            domain=DOMAIN,
            unique_id=DOMAIN,
            data={},
            options={"owner": owner},
            version=2,
            minor_version=1,
            disabled_by=ConfigEntryDisabler.USER,
        )
        for owner in ("first", "second")
    ]
    for entry in entries:
        entry.add_to_hass(hass)
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(DOMAIN, uid)}
        )
    with patch.object(hass.config_entries, "async_remove") as remove:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_HOMEKIT},
            data=_make_homekit_info(f"iZone {uid}"),
        )
    remove.assert_not_called()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "legacy_entry_conflict"
    assert hass.config_entries.async_entries(DOMAIN) == entries
    assert [entry.unique_id for entry in entries] == [DOMAIN, DOMAIN]
    assert [entry.options for entry in entries] == [
        {"owner": "first"},
        {"owner": "second"},
    ]
    assert all(entry.disabled_by is ConfigEntryDisabler.USER for entry in entries)
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_legacy_added_during_confirmation_is_bound_without_removal(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A pending confirmation cannot replace newly restored disabled registry history."""
    uid = "000000001"
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
            "unique_id": uid,
        },
        data={CONF_HOST: "192.0.2.1"},
    )
    assert result["type"] is FlowResultType.FORM
    legacy = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        data={},
        options={"preserved_option": True},
        version=2,
        minor_version=1,
        disabled_by=ConfigEntryDisabler.USER,
    )
    legacy.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=legacy.entry_id, identifiers={(DOMAIN, uid)}
    )
    with patch.object(hass.config_entries, "async_remove") as remove:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    remove.assert_not_called()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_entries(DOMAIN) == [legacy]
    assert legacy.unique_id == uid
    assert legacy.options == {"preserved_option": True}
    assert legacy.disabled_by is ConfigEntryDisabler.USER
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_legacy_added_during_manual_host_probe_is_bound_without_removal(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Bind registry history restored while a manual-host probe is in flight."""
    uid = "000000001"
    legacy = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        data={},
        options={"preserved_option": True},
        version=2,
        minor_version=1,
        disabled_by=ConfigEntryDisabler.USER,
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await async_choose_manual_host(hass, result)

    async def probe_host(probe_hass: HomeAssistant, host: str) -> ControllerEndpoint:
        assert probe_hass is hass
        await asyncio.sleep(0)
        legacy.add_to_hass(hass)
        device_registry.async_get_or_create(
            config_entry_id=legacy.entry_id, identifiers={(DOMAIN, uid)}
        )
        return ControllerEndpoint(uid=uid, host=host)

    with (
        patch.object(izone_discovery, "async_discover_by_host", side_effect=probe_host),
        patch.object(hass.config_entries, "async_remove") as remove,
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.1"}
        )
        await hass.async_block_till_done()
    remove.assert_not_called()
    reload.assert_not_called()
    assert legacy.unique_id == uid
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "host_updated"
    assert hass.config_entries.async_entries(DOMAIN) == [legacy]
    assert legacy.data == {CONF_HOST: "192.0.2.1"}
    assert legacy.options == {"preserved_option": True}
    assert legacy.disabled_by is ConfigEntryDisabler.USER
    assert legacy.state is ConfigEntryState.NOT_LOADED
    assert DOMAIN not in hass.config.components


@pytest.fixture(
    params=[(None, 1), (ConfigEntryDisabler.USER, 0)], ids=["enabled", "disabled"]
)
def legacy_with_modern_owner(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    request: pytest.FixtureRequest,
) -> tuple[MockConfigEntry, MockConfigEntry, er.RegistryEntry, int]:
    """Register legacy A/B history alongside a modern owner of B."""
    disabled_by, expected_reload = request.param
    legacy = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        title="Legacy AC",
        data={"retained": True},
        options={"legacy_option": True},
        version=2,
        minor_version=1,
        disabled_by=ConfigEntryDisabler.USER,
    )
    modern = MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000002",
        title="Modern B",
        data={CONF_HOST: "192.0.2.2", "retained": True},
        options={"modern_option": True},
        version=2,
        minor_version=2,
        disabled_by=disabled_by,
    )
    legacy.add_to_hass(hass)
    modern.add_to_hass(hass)
    controller = device_registry.async_get_or_create(
        config_entry_id=legacy.entry_id,
        identifiers={(DOMAIN, "000000001")},
    )
    device_registry.async_get_or_create(
        config_entry_id=legacy.entry_id,
        identifiers={(DOMAIN, "000000002")},
    )
    climate = entity_registry.async_get_or_create(
        "climate",
        DOMAIN,
        "000000001_z1",
        config_entry=legacy,
        device_id=controller.id,
        suggested_object_id="legacy_a_zone",
    )
    entity_registry.async_update_entity(climate.entity_id, name="Legacy A zone")
    return legacy, modern, climate, expected_reload


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_homekit_filters_modern_uid_owners_before_binding_legacy_history(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    legacy_with_modern_owner: tuple[
        MockConfigEntry, MockConfigEntry, er.RegistryEntry, int
    ],
) -> None:
    """A modern B owner leaves A as the sole controller for its legacy entry."""
    legacy, modern, climate, _ = legacy_with_modern_owner
    modern_data = dict(modern.data)
    with patch.object(hass.config_entries, "async_remove") as remove:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_HOMEKIT},
            data=_make_homekit_info("iZone 000000001"),
        )
    remove.assert_not_called()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_get_entry(legacy.entry_id) is legacy
    assert hass.config_entries.async_get_entry(modern.entry_id) is modern
    assert legacy.unique_id == "000000001"
    assert legacy.data == {"retained": True}
    assert legacy.options == {"legacy_option": True}
    assert legacy.disabled_by is ConfigEntryDisabler.USER
    assert modern.unique_id == "000000002"
    assert modern.data == modern_data
    assert modern.options == {"modern_option": True}
    restored = entity_registry.async_get(climate.entity_id)
    assert restored is not None
    assert restored.config_entry_id == legacy.entry_id
    assert restored.device_id == climate.device_id
    assert restored.name == "Legacy A zone"
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_manual_host_update_uses_modern_owner_before_legacy_history(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    legacy_with_modern_owner: tuple[
        MockConfigEntry, MockConfigEntry, er.RegistryEntry, int
    ],
) -> None:
    """Overlapping legacy history must not block a known controller's host update."""
    legacy, modern, climate, expected_reload = legacy_with_modern_owner
    disabled_by = modern.disabled_by
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await async_choose_manual_host(hass, result)
    with patch_discovered_controllers(create_mock_controller("000000002", "192.0.2.3")):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.3"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm_update_host"
    assert result["description_placeholders"]["old_host"] == "192.0.2.2"
    assert legacy.unique_id == DOMAIN
    with (
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
        patch.object(hass.config_entries, "async_remove") as remove,
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()
    remove.assert_not_called()
    assert reload.call_count == expected_reload
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "host_updated"
    assert hass.config_entries.async_get_entry(modern.entry_id) is modern
    assert modern.unique_id == "000000002"
    assert modern.disabled_by is disabled_by
    assert modern.data == {CONF_HOST: "192.0.2.3", "retained": True}
    assert modern.options == {"modern_option": True}
    assert hass.config_entries.async_get_entry(legacy.entry_id) is legacy
    assert legacy.unique_id == DOMAIN
    assert legacy.data == {"retained": True}
    assert legacy.options == {"legacy_option": True}
    assert (
        entity_registry.async_get(climate.entity_id).config_entry_id == legacy.entry_id
    )
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_bound_v1_legacy_entry_discovers_host_when_enabled(
    hass: HomeAssistant,
    disabled_legacy_registry: tuple[
        MockConfigEntry, dr.DeviceEntry | None, er.RegistryEntry
    ],
    mock_discovery_service: Mock,
) -> None:
    """A stale v1 host must not bypass UID discovery after the bound entry is enabled."""
    legacy, _, _ = disabled_legacy_registry
    assert legacy.data[CONF_HOST] == "192.0.2.99"
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
            "unique_id": "000000001",
        },
        data={CONF_HOST: "192.0.2.1"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert legacy.data == {"preserved_data": True}
    assert await hass.config_entries.async_set_disabled_by(legacy.entry_id, None)
    await hass.async_block_till_done()
    assert legacy.state is ConfigEntryState.LOADED
    assert legacy.unique_id == "000000001"
    assert legacy.options == {"preserved_option": True}
    assert legacy.data == {"preserved_data": True, CONF_HOST: "192.0.2.1"}
    mock_discovery_service.discover_by_uid.assert_awaited_once_with("000000001")
    assert mock_discovery_service.create_controller.call_args.args == (
        "000000001",
        "192.0.2.1",
    )


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_homekit_rechecks_legacy_history_after_controller_lookup(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Registry history restored during the awaited lookup must abort a duplicate card."""
    uid = "000000001"
    legacy = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        data={"retained": True},
        options={"legacy_option": True},
        version=2,
        minor_version=1,
        disabled_by=ConfigEntryDisabler.USER,
    )
    saved_entities: list[er.RegistryEntry] = []

    async def lookup(lookup_hass: HomeAssistant) -> dict[str, ControllerEndpoint]:
        assert lookup_hass is hass
        await asyncio.sleep(0)
        legacy.add_to_hass(hass)
        device = device_registry.async_get_or_create(
            config_entry_id=legacy.entry_id,
            identifiers={(DOMAIN, uid)},
        )
        climate = entity_registry.async_get_or_create(
            "climate",
            DOMAIN,
            f"{uid}_z1",
            config_entry=legacy,
            device_id=device.id,
            suggested_object_id="restored_zone",
        )
        entity_registry.async_update_entity(climate.entity_id, name="Restored zone")
        saved_entities.append(climate)
        return {uid: ControllerEndpoint(uid=uid, host="192.0.2.1")}

    with (
        patch.object(
            izone_discovery, "async_discover_all_endpoints", side_effect=lookup
        ),
        patch.object(hass.config_entries, "async_remove") as remove,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_HOMEKIT},
            data=_make_homekit_info(f"iZone {uid}"),
        )
    remove.assert_not_called()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_entries(DOMAIN) == [legacy]
    assert legacy.unique_id == uid
    assert legacy.data == {"retained": True}
    assert legacy.options == {"legacy_option": True}
    assert legacy.disabled_by is ConfigEntryDisabler.USER
    assert (
        entity_registry.async_get(saved_entities[0].entity_id).name == "Restored zone"
    )
    assert (
        entity_registry.async_get(saved_entities[0].entity_id).config_entry_id
        == legacy.entry_id
    )
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
@pytest.mark.parametrize(
    ("restored_uid", "extra_uids", "expected_uid", "expected_reason"),
    [
        pytest.param(DOMAIN, [], "000000001", "already_configured", id="legacy"),
        pytest.param("000000001", [], "000000001", "already_configured", id="bound"),
        pytest.param(
            DOMAIN, ["000000002"], DOMAIN, "legacy_entry_conflict", id="ambiguous"
        ),
    ],
)
@DISCOVERY_SOURCES
async def test_ignore_stale_discovery_card_preserves_restored_entry(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    restored_uid: str,
    extra_uids: list[str],
    expected_uid: str,
    expected_reason: str,
    context: dict,
    discovery_data: dict | SimpleNamespace,
) -> None:
    """Dismiss old cards while preserving restored, bound or ambiguous entry history."""
    uid = "000000001"
    with patch_discovered_controllers(create_mock_controller(uid, "192.0.2.1")):
        card = await hass.config_entries.flow.async_init(
            DOMAIN, context=context.copy(), data=deepcopy(discovery_data)
        )
    assert card["type"] is FlowResultType.FORM
    restored = MockConfigEntry(
        domain=DOMAIN,
        unique_id=restored_uid,
        title="Restored AC",
        data={"retained": True},
        options={"restored_option": True},
        version=2,
        minor_version=2,
        disabled_by=ConfigEntryDisabler.USER,
    )
    restored.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=restored.entry_id,
        identifiers={(DOMAIN, uid)},
    )
    for extra_uid in extra_uids:
        device_registry.async_get_or_create(
            config_entry_id=restored.entry_id,
            identifiers={(DOMAIN, extra_uid)},
        )
    climate = entity_registry.async_get_or_create(
        "climate",
        DOMAIN,
        f"{uid}_z1",
        config_entry=restored,
        device_id=device.id,
        suggested_object_id="restored_zone",
    )
    entity_registry.async_update_entity(climate.entity_id, name="Restored zone")
    with patch.object(hass.config_entries, "async_remove") as remove:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_IGNORE},
            data={"unique_id": uid, "title": "Ignore old card"},
        )
        await hass.async_block_till_done()
    remove.assert_not_called()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == expected_reason
    assert card["flow_id"] not in {
        flow["flow_id"]
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    }
    assert hass.config_entries.async_entries(DOMAIN) == [restored]
    assert restored.unique_id == expected_uid
    assert restored.title == "Restored AC"
    assert restored.data == {"retained": True}
    assert restored.options == {"restored_option": True}
    assert restored.disabled_by is ConfigEntryDisabler.USER
    assert device_registry.async_get(device.id) is not None
    entity = entity_registry.async_get(climate.entity_id)
    assert entity is not None
    assert entity.config_entry_id == restored.entry_id
    assert entity.device_id == device.id
    assert entity.name == "Restored zone"
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_manual_host_preserves_matching_ignore_and_legacy_without_removal(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """An explicit probe does not imply permission to reconcile an Ignore conflict."""
    uid = "000000001"
    legacy = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        title="Legacy AC",
        data={"retained": True},
        options={"legacy_option": True},
        version=2,
        minor_version=1,
        disabled_by=ConfigEntryDisabler.USER,
    )
    ignored = MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_IGNORE,
        unique_id=uid,
        title="Ignored AC",
        data={},
    )
    legacy.add_to_hass(hass)
    ignored.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=legacy.entry_id,
        identifiers={(DOMAIN, uid)},
    )
    climate = entity_registry.async_get_or_create(
        "climate",
        DOMAIN,
        f"{uid}_z1",
        config_entry=legacy,
        device_id=device.id,
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await async_choose_manual_host(hass, result)
    with (
        patch_discovered_controllers(create_mock_controller(uid, "192.0.2.1")),
        patch.object(hass.config_entries, "async_remove") as remove,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.1"}
        )
    remove.assert_not_called()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "legacy_entry_conflict"
    assert hass.config_entries.async_get_entry(legacy.entry_id) is legacy
    assert hass.config_entries.async_get_entry(ignored.entry_id) is ignored
    assert legacy.unique_id == DOMAIN
    assert legacy.title == "Legacy AC"
    assert legacy.data == {"retained": True}
    assert legacy.options == {"legacy_option": True}
    assert legacy.disabled_by is ConfigEntryDisabler.USER
    assert ignored.unique_id == uid
    assert ignored.title == "Ignored AC"
    assert (
        entity_registry.async_get(climate.entity_id).config_entry_id == legacy.entry_id
    )
    assert device_registry.async_get(device.id) is not None
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_search_aborts_in_recovery_before_starting_scan(
    hass: HomeAssistant,
) -> None:
    """Search must explain recovery mode before spawning a scan task."""
    legacy = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        data={"retained": True},
        options={"preserved_option": True},
        version=2,
        minor_version=1,
        disabled_by=ConfigEntryDisabler.USER,
    )
    legacy.add_to_hass(hass)
    before = legacy.as_dict()
    menu = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with (
        patch.object(hass.config, "recovery_mode", True),
        patch.object(izone_discovery, "async_scan") as scan,
    ):
        result = await hass.config_entries.flow.async_configure(
            menu["flow_id"], {"next_step_id": "discover"}
        )
    scan.assert_not_called()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "recovery_mode"
    assert hass.config_entries.async_entries(DOMAIN) == [legacy]
    assert legacy.as_dict() == before
    assert DOMAIN not in hass.config.components


@pytest.fixture(params=[False, True], ids=["new_ignore", "reignore"])
def previous_ignore(request: pytest.FixtureRequest) -> list[MockConfigEntry]:
    """Prepare a prior Ignore that can be restored after its discovery card opens."""
    if request.param:
        return [
            MockConfigEntry(
                domain=DOMAIN,
                source=config_entries.SOURCE_IGNORE,
                unique_id="000000001",
                title="Old ignore",
                data={},
            )
        ]
    return []


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
@DISCOVERY_SOURCES
async def test_ignore_creation_and_reignore_use_core_entry_contract(
    hass: HomeAssistant,
    previous_ignore: list[MockConfigEntry],
    context: dict,
    discovery_data: dict | SimpleNamespace,
) -> None:
    """Ignore creates the requested record and dismisses only matching cards."""
    with patch_discovered_controllers(create_mock_controller("000000001", "192.0.2.1")):
        card = await hass.config_entries.flow.async_init(
            DOMAIN, context=context.copy(), data=deepcopy(discovery_data)
        )
    unrelated = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
            "unique_id": "000000002",
        },
        data={CONF_HOST: "192.0.2.2"},
    )
    assert card["type"] is FlowResultType.FORM
    assert unrelated["type"] is FlowResultType.FORM
    for entry in previous_ignore:
        entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IGNORE},
        data={"unique_id": "000000001", "title": "Ignored living room AC"},
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    ignored = result["result"]
    assert ignored.source == config_entries.SOURCE_IGNORE
    assert ignored.unique_id == "000000001"
    assert ignored.title == "Ignored living room AC"
    assert ignored.data == {}
    assert hass.config_entries.async_entries(DOMAIN) == [ignored]
    remaining = {
        flow["flow_id"]
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    }
    assert card["flow_id"] not in remaining
    assert unrelated["flow_id"] in remaining
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_ignore_in_recovery_preserves_entries_and_discovery_card(
    hass: HomeAssistant,
) -> None:
    """The recovery guard must run before dismissing cards or changing entries."""
    card = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
            "unique_id": "000000001",
        },
        data={CONF_HOST: "192.0.2.1"},
    )
    assert card["type"] is FlowResultType.FORM
    legacy = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        title="Legacy AC",
        data={"retained": True},
        options={"preserved_option": True},
        version=2,
        minor_version=1,
        disabled_by=ConfigEntryDisabler.USER,
    )
    ignored = MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_IGNORE,
        unique_id="000000002",
        title="Other ignored AC",
        data={},
    )
    legacy.add_to_hass(hass)
    ignored.add_to_hass(hass)
    before = {entry.entry_id: entry.as_dict() for entry in (legacy, ignored)}
    with (
        patch.object(hass.config, "recovery_mode", True),
        patch.object(hass.config_entries, "async_remove") as remove,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_IGNORE},
            data={"unique_id": "000000001", "title": "Ignore old card"},
        )
    remove.assert_not_called()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "recovery_mode"
    assert {
        entry.entry_id: entry.as_dict()
        for entry in hass.config_entries.async_entries(DOMAIN)
    } == before
    assert card["flow_id"] in {
        flow["flow_id"]
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    }
    assert DOMAIN not in hass.config.components


async def test_manual_host_confirmation_description_with_saved_host(
    hass: HomeAssistant,
) -> None:
    """Render the translated prompt when upstream still requires confirmation."""
    original_data = {"preserved_data": "keep", CONF_HOST: "192.0.2.2"}
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000001",
        title="Living Room AC",
        data=original_data,
        options={"preserved_option": True},
        version=2,
        minor_version=2,
        disabled_by=ConfigEntryDisabler.USER,
    )
    entry.add_to_hass(hass)

    result = await _async_manual_host_for_configured(hass, "izone.example")

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm_update_host"
    assert result["description_placeholders"]["old_host"] == original_data[CONF_HOST]
    translations = await async_get_translations(hass, "en", "config", {DOMAIN})
    description = translations[
        "component.izone.config.step.confirm_update_host.description"
    ].format(**result["description_placeholders"])
    assert description == (
        "Controller 000000001 (Living Room AC) is already set up. "
        "Save izone.example as its address?"
    )
    assert "at ." not in description
    assert entry.data == original_data
    assert entry.options == {"preserved_option": True}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "host_updated"
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.unique_id == "000000001"
    assert entry.title == "Living Room AC"
    assert entry.data == {**original_data, CONF_HOST: "izone.example"}
    assert entry.options == {"preserved_option": True}
    assert entry.disabled_by is ConfigEntryDisabler.USER
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_homekit_legacy_conflict_records_ignore_rediscovery_key(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Core retains the incoming key and hands it back on explicit unignore."""
    uid = "000000001"
    legacy = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        title="Retained AC",
        data={"retained": True},
        options={"retained_option": True},
        version=2,
        minor_version=1,
        disabled_by=ConfigEntryDisabler.USER,
    )
    legacy.add_to_hass(hass)
    ignored = MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_IGNORE,
        unique_id=uid,
        data={},
    )
    ignored.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=legacy.entry_id, identifiers={(DOMAIN, uid)}
    )
    key = DiscoveryKey(
        domain="zeroconf",
        key=("_hap._tcp.local.", "iZone._hap._tcp.local."),
        version=1,
    )
    with patch.object(hass.config_entries, "async_remove") as remove:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_HOMEKIT, "discovery_key": key},
            data=_make_homekit_info(f"iZone {uid}"),
        )
    remove.assert_not_called()
    assert result["type"] is FlowResultType.ABORT
    assert ignored.discovery_keys == {"zeroconf": (key,)}
    assert result["reason"] == "legacy_entry_conflict"
    await _async_assert_legacy_conflict_description(hass, result, legacy)
    assert hass.config_entries.async_get_entry(legacy.entry_id) is legacy
    assert legacy.unique_id == DOMAIN
    assert legacy.data == {"retained": True}
    assert legacy.options == {"retained_option": True}
    assert legacy.disabled_by is ConfigEntryDisabler.USER
    assert device_registry.async_get(device.id) is device
    removed = []
    unsubscribe = async_dispatcher_connect(
        hass,
        config_entries.signal_discovered_config_entry_removed("zeroconf"),
        removed.append,
    )
    try:
        await hass.config_entries.async_remove(ignored.entry_id)
        await hass.async_block_till_done()
    finally:
        unsubscribe()
    assert removed == [ignored]
    assert removed[0].discovery_keys == {"zeroconf": (key,)}
    assert hass.config_entries.async_get_entry(legacy.entry_id) is legacy
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
@DISCOVERY_SOURCES
async def test_discovery_updates_default_legacy_title_without_replacing_identity(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    disabled_legacy_registry: tuple[
        MockConfigEntry, dr.DeviceEntry | None, er.RegistryEntry
    ],
    context: dict,
    discovery_data: dict | SimpleNamespace,
    mock_discovery_service: Mock,
) -> None:
    """Discovery renames the default legacy title while retaining its registry identity."""
    legacy, _, climate = disabled_legacy_registry
    original_entry_id = legacy.entry_id
    hass.config_entries.async_update_entry(legacy, title="iZone Aircon")
    devices_before = {
        device.id: device.name_by_user
        for device in dr.async_entries_for_config_entry(
            device_registry, legacy.entry_id
        )
    }
    with patch.object(hass.config_entries, "async_remove") as remove:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context=context.copy(), data=deepcopy(discovery_data)
        )
    remove.assert_not_called()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_entries(DOMAIN) == [legacy]
    assert legacy.unique_id == "000000001"
    assert legacy.entry_id == original_entry_id
    assert legacy.title == "iZone 000000001"
    assert legacy.options == {"preserved_option": True}
    assert legacy.data == {"preserved_data": True}
    assert legacy.disabled_by is ConfigEntryDisabler.USER
    assert legacy.state is ConfigEntryState.NOT_LOADED
    assert DOMAIN not in hass.config.components
    restored = entity_registry.async_get(climate.entity_id)
    assert restored is not None
    assert restored.config_entry_id == legacy.entry_id
    assert restored.name == "My AC"
    assert restored.device_id == climate.device_id
    assert {
        device.id: device.name_by_user
        for device in dr.async_entries_for_config_entry(
            device_registry, legacy.entry_id
        )
    } == devices_before
    mock_discovery_service.create_controller.assert_not_called()


@pytest.fixture
def search_conflict_registry(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> tuple[list[MockConfigEntry], MockConfigEntry, dict[str, dr.DeviceEntry]]:
    """Register ambiguous disabled histories and an explicit ignored controller."""
    entries = []
    for title, uids in (
        ("Legacy 1", ("000000001", "000000002")),
        ("Legacy 3", ("000000003", "000000004")),
    ):
        entry = MockConfigEntry(
            domain=DOMAIN,
            unique_id=DOMAIN,
            title=title,
            data={"retained": True},
            options={"retained_option": True},
            version=2,
            minor_version=1,
            disabled_by=ConfigEntryDisabler.USER,
        )
        entry.add_to_hass(hass)
        entries.append(entry)
        for uid in uids:
            device_registry.async_get_or_create(
                config_entry_id=entry.entry_id, identifiers={(DOMAIN, uid)}
            )
    ignored = MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_IGNORE,
        unique_id="000000007",
        data={},
    )
    ignored.add_to_hass(hass)
    devices_before = {device.id: device for device in device_registry.devices}
    return entries, ignored, devices_before


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
@pytest.mark.parametrize(
    (
        "reported_uids",
        "expected_reason",
        "expected_placeholders",
        "expected_card_uids",
    ),
    [
        pytest.param(
            ["000000001"],
            "legacy_entry_conflict",
            {"entry_title": "Legacy 1", "controller_uid": "000000001"},
            [],
            id="fresh-conflict-offline-history",
        ),
        pytest.param(
            ["000000003", "000000001"],
            "legacy_discovery_conflicts",
            {"controllers": "- 000000001 (Legacy 1)\n- 000000003 (Legacy 3)"},
            [],
            id="multiple-conflicts-sorted",
        ),
        pytest.param(
            ["000000001", "000000005"],
            "continue_setup",
            None,
            ["000000005"],
            id="healthy-handoff-priority",
        ),
    ],
)
async def test_user_search_reports_only_fresh_discovery_conflicts(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    search_conflict_registry: tuple[
        list[MockConfigEntry], MockConfigEntry, dict[str, dr.DeviceEntry]
    ],
    reported_uids: list[str],
    expected_reason: str | None,
    expected_placeholders: dict | None,
    expected_card_uids: list[str],
) -> None:
    """Search surfaces actual scan conflicts without inferring offline discoveries."""
    entries, ignored, devices_before = search_conflict_registry
    controllers = [
        create_mock_controller(uid, f"192.0.2.{index + 1}")
        for index, uid in enumerate(reported_uids)
    ]
    with (
        patch_discovered_controllers(controllers),
        patch.object(hass.config_entries, "async_remove") as remove,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)
    remove.assert_not_called()
    assert result["type"] is FlowResultType.ABORT
    assert result.get("reason") == expected_reason
    assert result.get("description_placeholders") == expected_placeholders
    assert (
        sorted(
            flow["context"].get("unique_id")
            for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
            if flow["context"].get("source")
            == config_entries.SOURCE_INTEGRATION_DISCOVERY
        )
        == expected_card_uids
    )
    assert hass.config_entries.async_entries(DOMAIN) == [*entries, ignored]
    assert [entry.unique_id for entry in entries] == [DOMAIN, DOMAIN]
    assert [entry.data for entry in entries] == [{"retained": True}, {"retained": True}]
    assert [entry.options for entry in entries] == [
        {"retained_option": True},
        {"retained_option": True},
    ]
    assert all(entry.disabled_by is ConfigEntryDisabler.USER for entry in entries)
    assert {device.id: device for device in device_registry.devices} == devices_before
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller", "mock_entry_setup")
@pytest.mark.parametrize(
    "reported_uids",
    [
        pytest.param([], id="offline-history-not-discovered"),
        pytest.param(["000000007"], id="ignore-only-kept"),
    ],
)
async def test_user_search_empty_result_can_finish_manual_setup(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
    search_conflict_registry: tuple[
        list[MockConfigEntry], MockConfigEntry, dict[str, dr.DeviceEntry]
    ],
    reported_uids: list[str],
) -> None:
    """Search retains histories until actual startup performs its normal repair."""
    entries, ignored, devices_before = search_conflict_registry
    controllers = [
        create_mock_controller(uid, f"192.0.2.{index + 1}")
        for index, uid in enumerate(reported_uids)
    ]
    with (
        patch_discovered_controllers(controllers),
        patch.object(
            hass.config_entries, "async_remove", wraps=hass.config_entries.async_remove
        ) as remove,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "manual_host"
        assert result["errors"] == {"base": "no_devices_found"}
        assert DOMAIN not in hass.config.components
        remove.assert_not_called()
        assert hass.config_entries.async_entries(DOMAIN) == [*entries, ignored]
        assert [entry.unique_id for entry in entries] == [DOMAIN, DOMAIN]
        assert [entry.data for entry in entries] == [
            {"retained": True},
            {"retained": True},
        ]
        assert [entry.options for entry in entries] == [
            {"retained_option": True},
            {"retained_option": True},
        ]
        assert all(entry.disabled_by is ConfigEntryDisabler.USER for entry in entries)
        assert {
            device.id: device for device in device_registry.devices
        } == devices_before
        await _async_submit_reachable_host(
            hass, result, create_mock_controller("000000005", "192.0.2.55")
        )
        await hass.async_block_till_done()
    remove.assert_has_awaits([call(entry.entry_id) for entry in entries])
    assert remove.await_count == 2
    assert [
        hass.config_entries.async_get_entry(entry.entry_id) for entry in entries
    ] == [None, None]
    created = hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, "000000005")
    assert created is not None
    assert created.data == {CONF_HOST: "192.0.2.55"}
    assert hass.config_entries.async_entries(DOMAIN) == [ignored, created]
    assert DOMAIN in hass.config.components
    issue = issue_registry.async_get_issue(DOMAIN, "legacy_entry_removed")
    assert issue is not None
    assert issue.is_persistent
    # The startup loop visits entries in the insertion order asserted above.
    assert issue.translation_placeholders == {"uids": "000000003, 000000004"}


@pytest.mark.usefixtures("mock_controller")
async def test_user_search_conflict_listener_is_scoped_to_each_scan(
    hass: HomeAssistant,
    mock_create_discovery: AsyncMock,
    mock_discovery_service: Mock,
    search_conflict_registry: tuple[
        list[MockConfigEntry], MockConfigEntry, dict[str, dr.DeviceEntry]
    ],
) -> None:
    """Real discovery responses stay isolated across cancelled and subsequent scans."""
    entries, ignored, _ = search_conflict_registry
    await izone_discovery.async_ensure_discovery(hass)
    report_endpoint = mock_create_discovery.call_args.kwargs["on_endpoint_discovered"]
    scan_started = asyncio.Event()
    scan_stopped = asyncio.Event()
    release_scan = asyncio.Event()

    async def pending_scan() -> None:
        scan_started.set()
        try:
            await release_scan.wait()
        finally:
            scan_stopped.set()

    mock_discovery_service.scan.side_effect = pending_scan
    try:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_start_user_discover(hass, result)
        await asyncio.wait_for(scan_started.wait(), 1)
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        report_endpoint(
            endpoint_from_controller(create_mock_controller("000000001", "192.0.2.1"))
        )
        await asyncio.sleep(0)
        hass.config_entries.flow.async_abort(result["flow_id"])
        await asyncio.wait_for(scan_stopped.wait(), 1)
        await hass.async_block_till_done()
        assert result["flow_id"] not in {
            flow["flow_id"]
            for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        }
        report_endpoint(
            endpoint_from_controller(create_mock_controller("000000001", "192.0.2.1"))
        )
        await hass.async_block_till_done()
    finally:
        release_scan.set()
        await hass.async_block_till_done()

    scan_started = asyncio.Event()
    scan_stopped = asyncio.Event()
    release_scan = asyncio.Event()
    try:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_start_user_discover(hass, result)
        await asyncio.wait_for(scan_started.wait(), 1)
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        report_endpoint(
            endpoint_from_controller(create_mock_controller("000000003", "192.0.2.3"))
        )
        await asyncio.sleep(0)
        release_scan.set()
        await hass.async_block_till_done(wait_background_tasks=True)
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "legacy_entry_conflict"
        assert result["description_placeholders"] == {
            "entry_title": "Legacy 3",
            "controller_uid": "000000003",
        }
        assert hass.config_entries.async_entries(DOMAIN) == [*entries, ignored]
        assert [entry.unique_id for entry in entries] == [DOMAIN, DOMAIN]
    finally:
        release_scan.set()
        await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("reason", "placeholders", "expected_description"),
    [
        (
            "legacy_entry_conflict",
            {"entry_title": "Legacy 1", "controller_uid": "000000001"},
            'The saved iZone entry "Legacy 1" has unresolved controller history for 000000001. Review its controller ownership and matching ignored discoveries in Settings > Devices & services, or contact the integration maintainer before retrying. This setup flow has kept the entry and its settings.',
        ),
        (
            "legacy_discovery_conflicts",
            {"controllers": "- 000000001 (Legacy 1)\n- 000000003 (Legacy 3)"},
            "Discovered controllers have unresolved history in these saved iZone entries:\n- 000000001 (Legacy 1)\n- 000000003 (Legacy 3)\nReview their controller ownership and matching ignored discoveries in Settings > Devices & services, or contact the integration maintainer before retrying. This setup flow has kept the entries and their settings.",
        ),
    ],
)
async def test_user_search_conflict_guidance_translations(
    hass: HomeAssistant,
    reason: str,
    placeholders: dict[str, str],
    expected_description: str,
) -> None:
    """Single and plural scan guidance renders actionable ownership instructions."""
    translations = await async_get_translations(hass, "en", "config", {DOMAIN})
    assert (
        translations[f"component.izone.config.abort.{reason}"].format(**placeholders)
        == expected_description
    )


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
@pytest.mark.parametrize(
    (
        "owner_uid",
        "owner_source",
        "registered_uids",
        "reported_uids",
        "expected_type",
        "expected_reason",
        "expected_placeholders",
        "expected_handoff",
    ),
    [
        pytest.param(
            DOMAIN,
            config_entries.SOURCE_USER,
            ["000000001"],
            ["000000001"],
            FlowResultType.FORM,
            None,
            None,
            False,
            id="restored-single-legacy-owner-excludes-stale-card",
        ),
        pytest.param(
            DOMAIN,
            config_entries.SOURCE_USER,
            ["000000001", "000000002"],
            ["000000001"],
            FlowResultType.ABORT,
            "legacy_entry_conflict",
            {"entry_title": "Restored AC", "controller_uid": "000000001"},
            False,
            id="fresh-conflict-excludes-stale-card",
        ),
        pytest.param(
            DOMAIN,
            config_entries.SOURCE_USER,
            ["000000001", "000000002"],
            ["000000001", "000000005"],
            FlowResultType.ABORT,
            "continue_setup",
            None,
            True,
            id="different-healthy-card-remains-actionable",
        ),
        pytest.param(
            "000000001",
            config_entries.SOURCE_USER,
            ["000000001"],
            ["000000001"],
            FlowResultType.FORM,
            None,
            None,
            False,
            id="restored-modern-owner-excludes-stale-card",
        ),
        pytest.param(
            "000000001",
            config_entries.SOURCE_IGNORE,
            [],
            ["000000001"],
            FlowResultType.FORM,
            None,
            None,
            False,
            id="saved-ignore-excludes-stale-card",
        ),
    ],
)
async def test_user_search_excludes_stale_cards_after_ownership_restored(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    owner_uid: str,
    owner_source: str,
    registered_uids: list[str],
    reported_uids: list[str],
    expected_type: FlowResultType,
    expected_reason: str | None,
    expected_placeholders: dict | None,
    expected_handoff: bool,
) -> None:
    """A prior card cannot hide fresh conflict guidance or bypass current ownership."""
    card = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
            "unique_id": "000000001",
        },
        data={CONF_HOST: "192.0.2.1"},
    )
    assert card["type"] is FlowResultType.FORM
    owner = MockConfigEntry(
        domain=DOMAIN,
        unique_id=owner_uid,
        source=owner_source,
        title="Restored AC",
        data={"retained": True},
        options={"retained_option": True},
        version=2,
        minor_version=2,
        disabled_by=ConfigEntryDisabler.USER,
    )
    owner.add_to_hass(hass)
    for uid in registered_uids:
        device_registry.async_get_or_create(
            config_entry_id=owner.entry_id, identifiers={(DOMAIN, uid)}
        )
    devices_before = {device.id: device for device in device_registry.devices}
    controllers = [
        create_mock_controller(uid, f"192.0.2.{index + 1}")
        for index, uid in enumerate(reported_uids)
    ]
    with (
        patch_discovered_controllers(controllers),
        patch.object(hass.config_entries, "async_remove") as remove,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)
    remove.assert_not_called()
    assert result["type"] is expected_type
    assert result.get("reason") == expected_reason
    assert result.get("description_placeholders") == expected_placeholders
    assert bool(result.get("next_flow")) is expected_handoff
    healthy_handoffs = {
        (config_entries.FlowType.CONFIG_FLOW, flow["flow_id"])
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"].get("unique_id") == "000000005"
    }
    assert result.get("next_flow") in {None, *healthy_handoffs}
    assert hass.config_entries.async_entries(DOMAIN) == [owner]
    assert owner.unique_id == owner_uid
    assert owner.source == owner_source
    assert owner.title == "Restored AC"
    assert owner.data == {"retained": True}
    assert owner.options == {"retained_option": True}
    assert owner.disabled_by is ConfigEntryDisabler.USER
    assert {device.id: device for device in device_registry.devices} == devices_before
    assert DOMAIN not in hass.config.components
    for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
        hass.config_entries.flow.async_abort(flow["flow_id"])
    await hass.async_block_till_done()


async def _async_remove_search_ownership(
    hass: HomeAssistant,
    _device_registry: dr.DeviceRegistry,
    entries: list[MockConfigEntry],
    ignored: MockConfigEntry,
) -> tuple[list[MockConfigEntry], list[str]]:
    """Remove the conflicting entry through the real config-entry API."""
    await hass.config_entries.async_remove(entries[0].entry_id)
    return [*entries[1:], ignored], [entries[0].entry_id]


async def _async_ignore_search_controller(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entries: list[MockConfigEntry],
    ignored: MockConfigEntry,
) -> tuple[list[MockConfigEntry], list[str]]:
    """Remove its old claim, then save the user's explicit Ignore normally."""
    remaining, removed_ids = await _async_remove_search_ownership(
        hass, device_registry, entries, ignored
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IGNORE},
        data={"unique_id": "000000001", "title": "Explicit Ignore"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    return [*remaining, result["result"]], removed_ids


async def _async_release_search_uid(
    _hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entries: list[MockConfigEntry],
    ignored: MockConfigEntry,
) -> tuple[list[MockConfigEntry], list[str]]:
    """Release the observed UID while retaining the entry's other controller."""
    device = next(
        device
        for device in dr.async_entries_for_config_entry(
            device_registry, entries[0].entry_id
        )
        if (DOMAIN, "000000001") in device.identifiers
    )
    device_registry.async_remove_device(device.id)
    return [*entries, ignored], []


async def _async_make_search_ownership_unambiguous(
    _hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entries: list[MockConfigEntry],
    ignored: MockConfigEntry,
) -> tuple[list[MockConfigEntry], list[str]]:
    """Keep only the observed controller in the existing legacy history."""
    device = next(
        device
        for device in dr.async_entries_for_config_entry(
            device_registry, entries[0].entry_id
        )
        if (DOMAIN, "000000002") in device.identifiers
    )
    device_registry.async_remove_device(device.id)
    return [*entries, ignored], []


async def _async_bind_search_owner(
    hass: HomeAssistant,
    _device_registry: dr.DeviceRegistry,
    entries: list[MockConfigEntry],
    ignored: MockConfigEntry,
) -> tuple[list[MockConfigEntry], list[str]]:
    """Update the retained entry to the observed modern unique ID."""
    hass.config_entries.async_update_entry(entries[0], unique_id="000000001")
    return [*entries, ignored], []


async def _async_rename_search_owner(
    hass: HomeAssistant,
    _device_registry: dr.DeviceRegistry,
    entries: list[MockConfigEntry],
    ignored: MockConfigEntry,
) -> tuple[list[MockConfigEntry], list[str]]:
    """Rename the still-conflicting entry through the config-entry API."""
    hass.config_entries.async_update_entry(entries[0], title="Renamed AC")
    return [*entries, ignored], []


@pytest.mark.usefixtures("mock_controller")
@pytest.mark.parametrize(
    (
        "update_search_ownership",
        "initial_uids",
        "later_uids",
        "expected_type",
        "expected_reason",
        "expected_placeholders",
        "expected_handoff",
    ),
    [
        pytest.param(
            _async_remove_search_ownership,
            ["000000001"],
            ["000000001"],
            FlowResultType.ABORT,
            "continue_setup",
            None,
            True,
            id="removed-claim-later-reply-is-actionable",
        ),
        pytest.param(
            _async_release_search_uid,
            ["000000001"],
            ["000000001"],
            FlowResultType.ABORT,
            "continue_setup",
            None,
            True,
            id="released-uid-later-reply-is-actionable",
        ),
        pytest.param(
            _async_remove_search_ownership,
            ["000000001"],
            [],
            FlowResultType.FORM,
            None,
            None,
            False,
            id="removed-claim-without-later-reply-does-not-invent-card",
        ),
        pytest.param(
            _async_bind_search_owner,
            ["000000001"],
            [],
            FlowResultType.FORM,
            None,
            None,
            False,
            id="current-modern-owner-has-no-stale-conflict",
        ),
        pytest.param(
            _async_ignore_search_controller,
            ["000000001"],
            ["000000001"],
            FlowResultType.FORM,
            None,
            None,
            False,
            id="explicit-ignore-remains-saved",
        ),
        pytest.param(
            _async_make_search_ownership_unambiguous,
            ["000000001"],
            [],
            FlowResultType.FORM,
            None,
            None,
            False,
            id="now-unambiguous-history-is-not-a-conflict",
        ),
        pytest.param(
            _async_rename_search_owner,
            ["000000001"],
            [],
            FlowResultType.ABORT,
            "legacy_entry_conflict",
            {"entry_title": "Renamed AC", "controller_uid": "000000001"},
            False,
            id="current-title-in-guidance",
        ),
        pytest.param(
            _async_remove_search_ownership,
            ["000000001", "000000003"],
            [],
            FlowResultType.ABORT,
            "legacy_entry_conflict",
            {"entry_title": "Legacy 3", "controller_uid": "000000003"},
            False,
            id="only-current-conflict-survives",
        ),
    ],
)
async def test_user_search_refreshes_observed_conflicts_after_ownership_changes(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_create_discovery: AsyncMock,
    mock_discovery_service: Mock,
    search_conflict_registry: tuple[
        list[MockConfigEntry], MockConfigEntry, dict[str, dr.DeviceEntry]
    ],
    update_search_ownership: Callable[
        ..., Awaitable[tuple[list[MockConfigEntry], list[str]]]
    ],
    initial_uids: list[str],
    later_uids: list[str],
    expected_type: FlowResultType,
    expected_reason: str | None,
    expected_placeholders: dict | None,
    expected_handoff: bool,
) -> None:
    """Current ownership and titles control only previously observed conflict UIDs."""
    entries, ignored, _ = search_conflict_registry
    await izone_discovery.async_ensure_discovery(hass)
    report_endpoint = mock_create_discovery.call_args.kwargs["on_endpoint_discovered"]
    scan_started = asyncio.Event()
    release_scan = asyncio.Event()

    async def pending_scan() -> None:
        scan_started.set()
        await release_scan.wait()

    mock_discovery_service.scan.side_effect = pending_scan
    try:
        with patch.object(
            hass.config_entries, "async_remove", wraps=hass.config_entries.async_remove
        ) as remove:
            result = await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": config_entries.SOURCE_USER}
            )
            result = await async_start_user_discover(hass, result)
            await asyncio.wait_for(scan_started.wait(), 1)
            assert result["type"] is FlowResultType.SHOW_PROGRESS
            for uid in initial_uids:
                report_endpoint(
                    endpoint_from_controller(create_mock_controller(uid, "192.0.2.1"))
                )
            await asyncio.sleep(0)
            expected_entries, removed_ids = await update_search_ownership(
                hass, device_registry, entries, ignored
            )
            for uid in later_uids:
                report_endpoint(
                    endpoint_from_controller(create_mock_controller(uid, "192.0.2.1"))
                )
            release_scan.set()
            await hass.async_block_till_done(wait_background_tasks=True)
            result = await hass.config_entries.flow.async_configure(result["flow_id"])
        assert result["type"] is expected_type
        assert result.get("reason") == expected_reason
        assert result.get("description_placeholders") == expected_placeholders
        assert bool(result.get("next_flow")) is expected_handoff
        handoffs = {
            (config_entries.FlowType.CONFIG_FLOW, flow["flow_id"])
            for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
            if flow["context"].get("unique_id") == "000000001"
        }
        assert result.get("next_flow") in {None, *handoffs}
        assert {
            entry.entry_id: entry for entry in hass.config_entries.async_entries(DOMAIN)
        } == {entry.entry_id: entry for entry in expected_entries}
        assert all(
            hass.config_entries.async_get_entry(entry.entry_id) is entry
            for entry in expected_entries
        )
        assert all(
            entry.data == {"retained": True}
            and entry.options == {"retained_option": True}
            and entry.disabled_by is ConfigEntryDisabler.USER
            for entry in expected_entries
            if entry.source != config_entries.SOURCE_IGNORE
        )
        assert remove.await_args_list == [call(entry_id) for entry_id in removed_ids]
        assert hass.config_entries.async_get_entry(ignored.entry_id) is ignored
        assert ignored.source == config_entries.SOURCE_IGNORE
        assert entries[1].unique_id == DOMAIN
        assert entries[1].data == {"retained": True}
        assert entries[1].options == {"retained_option": True}
        assert entries[1].disabled_by is ConfigEntryDisabler.USER
        assert DOMAIN not in hass.config.components
    finally:
        release_scan.set()
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
            hass.config_entries.flow.async_abort(flow["flow_id"])
        await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_controller")
async def test_user_search_recovery_transition_ignores_discovery_ownership(
    hass: HomeAssistant,
    mock_create_discovery: AsyncMock,
    mock_discovery_service: Mock,
    search_conflict_registry: tuple[
        list[MockConfigEntry], MockConfigEntry, dict[str, dr.DeviceEntry]
    ],
) -> None:
    """A recovery transition rejects an actual response and cancels its scan safely."""
    entries, ignored, _ = search_conflict_registry
    await izone_discovery.async_ensure_discovery(hass)
    report_endpoint = mock_create_discovery.call_args.kwargs["on_endpoint_discovered"]
    scan_started = asyncio.Event()
    scan_stopped = asyncio.Event()
    release_scan = asyncio.Event()

    async def pending_scan() -> None:
        scan_started.set()
        try:
            await release_scan.wait()
        finally:
            scan_stopped.set()

    mock_discovery_service.scan.side_effect = pending_scan
    try:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_start_user_discover(hass, result)
        await asyncio.wait_for(scan_started.wait(), 1)
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        with (
            patch.object(hass.config, "recovery_mode", True),
            patch.object(hass.config_entries, "async_remove") as remove,
        ):
            report_endpoint(
                endpoint_from_controller(
                    create_mock_controller("000000001", "192.0.2.1")
                )
            )
            await asyncio.sleep(0)
            assert [
                flow["flow_id"]
                for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
            ] == [result["flow_id"]]
        release_scan.set()
        await asyncio.wait_for(scan_stopped.wait(), 1)
        await hass.async_block_till_done(wait_background_tasks=True)
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "manual_host"
        assert result.get("reason") is None
        assert result.get("description_placeholders") is None
        assert result.get("next_flow") is None
        remove.assert_not_called()
        assert hass.config_entries.async_entries(DOMAIN) == [*entries, ignored]
        assert [entry.unique_id for entry in entries] == [DOMAIN, DOMAIN]
        assert all(entry.disabled_by is ConfigEntryDisabler.USER for entry in entries)
        assert DOMAIN not in hass.config.components
    finally:
        release_scan.set()
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
            hass.config_entries.flow.async_abort(flow["flow_id"])
        await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_manual_host_stale_card_verifies_current_owner_before_host_update(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """A cached card cannot bypass verified host update for a restored owner."""
    new_host = "izone.example"
    original_data = {CONF_HOST: "192.0.2.2", "retained": True}
    stale_card = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
            "unique_id": "000000001",
        },
        data={CONF_HOST: new_host},
    )
    other_card = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
            "unique_id": "000000009",
        },
        data={CONF_HOST: "192.0.2.9"},
    )
    assert stale_card["type"] is FlowResultType.FORM
    assert other_card["type"] is FlowResultType.FORM
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000001",
        title="Restored AC",
        data=original_data,
        options={"retained_option": True},
        version=2,
        minor_version=2,
        disabled_by=ConfigEntryDisabler.USER,
    )
    entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "000000001")}
    )
    device_registry.async_update_device(device.id, name_by_user="My AC")
    climate = entity_registry.async_get_or_create(
        "climate",
        DOMAIN,
        "000000001_z1",
        config_entry=entry,
        device_id=device.id,
        suggested_object_id="my_zone",
    )
    entity_registry.async_update_entity(climate.entity_id, name="My Zone")
    devices_before = {device.id: device for device in device_registry.devices}
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await async_choose_manual_host(hass, result)
    with (
        patch_discovered_controllers(create_mock_controller("000000001", new_host)),
        patch.object(
            izone_discovery,
            "async_discover_by_host",
            wraps=izone_discovery.async_discover_by_host,
        ) as probe,
        patch.object(hass.config_entries, "async_remove") as remove,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: new_host}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm_update_host"
    probe.assert_awaited_once_with(hass, new_host)
    remove.assert_not_called()
    assert result["description_placeholders"] == {
        "controller_uid": "000000001",
        "title": "Restored AC",
        "old_host": original_data[CONF_HOST],
        "new_host": new_host,
    }
    assert entry.data == original_data
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "host_updated"
    reload.assert_not_called()
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.unique_id == "000000001"
    assert entry.title == "Restored AC"
    assert entry.data == {"retained": True, CONF_HOST: new_host}
    assert entry.options == {"retained_option": True}
    assert entry.disabled_by is ConfigEntryDisabler.USER
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert {device.id: device for device in device_registry.devices} == devices_before
    restored = entity_registry.async_get(climate.entity_id)
    assert restored is not None
    assert restored.config_entry_id == entry.entry_id
    assert restored.device_id == device.id
    assert restored.name == "My Zone"
    assert other_card["flow_id"] in {
        flow["flow_id"]
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    }
    assert DOMAIN not in hass.config.components
    for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
        hass.config_entries.flow.async_abort(flow["flow_id"])


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
@pytest.mark.parametrize(
    ("extra_uids", "ignored_uids"),
    [
        pytest.param(["000000002"], [], id="ambiguous-history"),
        pytest.param([], ["000000001"], id="matching-ignore-and-legacy"),
    ],
)
async def test_manual_host_stale_card_retains_unresolved_legacy_policy(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    extra_uids: list[str],
    ignored_uids: list[str],
) -> None:
    """A stale card cannot bypass the current unresolved-ownership safety gate."""
    host = "izone.example"
    card = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
            "unique_id": "000000001",
        },
        data={CONF_HOST: host},
    )
    assert card["type"] is FlowResultType.FORM
    legacy = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        title="Restored AC",
        data={"retained": True},
        options={"retained_option": True},
        version=2,
        minor_version=2,
        disabled_by=ConfigEntryDisabler.USER,
    )
    legacy.add_to_hass(hass)
    for uid in ("000000001", *extra_uids):
        device_registry.async_get_or_create(
            config_entry_id=legacy.entry_id, identifiers={(DOMAIN, uid)}
        )
    for uid in ignored_uids:
        MockConfigEntry(
            domain=DOMAIN, source=config_entries.SOURCE_IGNORE, unique_id=uid, data={}
        ).add_to_hass(hass)
    entries_before = hass.config_entries.async_entries(DOMAIN)
    devices_before = {device.id: device for device in device_registry.devices}
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await async_choose_manual_host(hass, result)
    with (
        patch_discovered_controllers(create_mock_controller("000000001", host)),
        patch.object(hass.config_entries, "async_remove") as remove,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: host}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "legacy_entry_conflict"
    remove.assert_not_called()
    assert hass.config_entries.async_entries(DOMAIN) == entries_before
    assert legacy.unique_id == DOMAIN
    assert legacy.data == {"retained": True}
    assert legacy.options == {"retained_option": True}
    assert legacy.disabled_by is ConfigEntryDisabler.USER
    assert {device.id: device for device in device_registry.devices} == devices_before
    for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
        hass.config_entries.flow.async_abort(flow["flow_id"])


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_manual_host_stale_owned_card_does_not_replace_verified_uid(
    hass: HomeAssistant,
) -> None:
    """A verified different controller at the typed host cannot update the old owner."""
    host = "izone.example"
    card = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
            "unique_id": "000000001",
        },
        data={CONF_HOST: host},
    )
    assert card["type"] is FlowResultType.FORM
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000001",
        title="Restored AC",
        data={CONF_HOST: "192.0.2.2", "retained": True},
        options={"retained_option": True},
        version=2,
        minor_version=2,
        disabled_by=ConfigEntryDisabler.USER,
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await async_choose_manual_host(hass, result)
    with (
        patch_discovered_controllers(create_mock_controller("000000002", host)),
        patch.object(hass.config_entries, "async_remove") as remove,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: host}
        )
        result = await async_follow_user_handoff(hass, result)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"] == {
        "controller_uid": "000000002",
        "host": host,
    }
    remove.assert_not_called()
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.unique_id == "000000001"
    assert entry.data == {CONF_HOST: "192.0.2.2", "retained": True}
    assert entry.options == {"retained_option": True}
    assert entry.disabled_by is ConfigEntryDisabler.USER
    for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
        hass.config_entries.flow.async_abort(flow["flow_id"])
    await hass.async_block_till_done()


def _restore_owner_after_search_observation(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    uid: str,
    source: str,
    registered_uids: list[str],
) -> MockConfigEntry:
    """Restore ownership only after the test has observed a real offered controller."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=uid,
        source=source,
        title="Restored AC",
        data={"retained": True},
        options={"retained_option": True},
        version=2,
        minor_version=2,
        disabled_by=ConfigEntryDisabler.USER,
    )
    entry.add_to_hass(hass)
    for registered_uid in registered_uids:
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(DOMAIN, registered_uid)}
        )
    return entry


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
@pytest.mark.parametrize(
    (
        "owner_uid",
        "owner_source",
        "registered_uids",
        "selected_uid",
        "expected_reason",
        "expected_placeholders",
        "expected_handoff",
    ),
    [
        pytest.param(
            DOMAIN,
            config_entries.SOURCE_USER,
            ["000000001", "000000002"],
            "000000001",
            "legacy_entry_conflict",
            {"entry_title": "Restored AC", "controller_uid": "000000001"},
            False,
            id="selected-uid-became-ambiguous",
        ),
        pytest.param(
            DOMAIN,
            config_entries.SOURCE_USER,
            ["000000001", "000000002"],
            "000000005",
            "continue_setup",
            None,
            True,
            id="other-healthy-selection-stays-actionable",
        ),
        pytest.param(
            "000000001",
            config_entries.SOURCE_USER,
            ["000000001"],
            "000000001",
            "already_configured",
            None,
            False,
            id="current-modern-owner-preserved",
        ),
        pytest.param(
            "000000001",
            config_entries.SOURCE_IGNORE,
            [],
            "000000001",
            "already_configured",
            None,
            False,
            id="current-ignore-preserved",
        ),
    ],
)
async def test_user_search_selection_reports_current_offered_uid_ownership(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    owner_uid: str,
    owner_source: str,
    registered_uids: list[str],
    selected_uid: str,
    expected_reason: str,
    expected_placeholders: dict | None,
    expected_handoff: bool,
) -> None:
    """Changing ownership after the actual selection form cannot claim no discovery."""
    controllers = [
        create_mock_controller("000000001", "192.0.2.1"),
        create_mock_controller("000000005", "192.0.2.5"),
    ]
    with patch_discovered_controllers(controllers):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "select_controller"
    owner = _restore_owner_after_search_observation(
        hass, device_registry, owner_uid, owner_source, registered_uids
    )
    devices_before = {device.id: device for device in device_registry.devices}
    with patch.object(hass.config_entries, "async_remove") as remove:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {config_flow.SELECTED_CONTROLLER_UID: selected_uid}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == expected_reason
    assert result.get("description_placeholders") == expected_placeholders
    assert bool(result.get("next_flow")) is expected_handoff
    healthy_handoffs = {
        (config_entries.FlowType.CONFIG_FLOW, flow["flow_id"])
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"].get("unique_id") == "000000005"
    }
    assert result.get("next_flow") in {None, *healthy_handoffs}
    remove.assert_not_called()
    assert hass.config_entries.async_entries(DOMAIN) == [owner]
    assert owner.unique_id == owner_uid
    assert owner.source == owner_source
    assert owner.data == {"retained": True}
    assert owner.options == {"retained_option": True}
    assert owner.disabled_by is ConfigEntryDisabler.USER
    assert {device.id: device for device in device_registry.devices} == devices_before
    assert DOMAIN not in hass.config.components
    for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
        hass.config_entries.flow.async_abort(flow["flow_id"])
    await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_controller")
@pytest.mark.parametrize(
    ("reported_uids", "expected_reason", "expected_placeholders", "expected_handoff"),
    [
        pytest.param(
            ["000000001"],
            "legacy_entry_conflict",
            {"entry_title": "Restored AC", "controller_uid": "000000001"},
            False,
            id="unclaimed-observation-became-ambiguous",
        ),
        pytest.param(
            ["000000001", "000000005"],
            "continue_setup",
            None,
            True,
            id="other-healthy-observation-stays-actionable",
        ),
    ],
)
async def test_user_search_reports_ownership_restored_after_unclaimed_response(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_create_discovery: AsyncMock,
    mock_discovery_service: Mock,
    reported_uids: list[str],
    expected_reason: str,
    expected_placeholders: dict | None,
    expected_handoff: bool,
) -> None:
    """A real initially unclaimed response remains provenance after ownership changes."""
    await izone_discovery.async_ensure_discovery(hass)
    report_endpoint = mock_create_discovery.call_args.kwargs["on_endpoint_discovered"]
    scan_started = asyncio.Event()
    release_scan = asyncio.Event()

    async def pending_scan() -> None:
        scan_started.set()
        await release_scan.wait()

    mock_discovery_service.scan.side_effect = pending_scan
    try:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_start_user_discover(hass, result)
        await asyncio.wait_for(scan_started.wait(), 1)
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        for uid in reported_uids:
            report_endpoint(
                endpoint_from_controller(create_mock_controller(uid, "192.0.2.1"))
            )
        await asyncio.sleep(0)
        assert {
            flow["context"].get("unique_id")
            for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
            if flow["context"].get("source")
            == config_entries.SOURCE_INTEGRATION_DISCOVERY
        } == set(reported_uids)
        owner = _restore_owner_after_search_observation(
            hass,
            device_registry,
            DOMAIN,
            config_entries.SOURCE_USER,
            ["000000001", "000000002"],
        )
        devices_before = {device.id: device for device in device_registry.devices}
        with patch.object(hass.config_entries, "async_remove") as remove:
            release_scan.set()
            await hass.async_block_till_done(wait_background_tasks=True)
            result = await hass.config_entries.flow.async_configure(result["flow_id"])
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == expected_reason
        assert result.get("description_placeholders") == expected_placeholders
        assert bool(result.get("next_flow")) is expected_handoff
        healthy_handoffs = {
            (config_entries.FlowType.CONFIG_FLOW, flow["flow_id"])
            for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
            if flow["context"].get("unique_id") == "000000005"
        }
        assert result.get("next_flow") in {None, *healthy_handoffs}
        remove.assert_not_called()
        assert hass.config_entries.async_entries(DOMAIN) == [owner]
        assert owner.unique_id == DOMAIN
        assert owner.data == {"retained": True}
        assert owner.options == {"retained_option": True}
        assert owner.disabled_by is ConfigEntryDisabler.USER
        assert {
            device.id: device for device in device_registry.devices
        } == devices_before
        assert DOMAIN not in hass.config.components
    finally:
        release_scan.set()
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
            hass.config_entries.flow.async_abort(flow["flow_id"])
        await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
@pytest.mark.parametrize(
    (
        "legacy_histories",
        "modern_uids",
        "ignored_uids",
        "dismissed_uids",
        "expected_reason",
        "expected_placeholders",
    ),
    [
        pytest.param(
            [["000000001", "000000002"]],
            [],
            [],
            ["000000001"],
            "legacy_entry_conflict",
            {"entry_title": "Restored AC", "controller_uid": "000000001"},
            id="dismissed-offered-card-retains-guidance",
        ),
        pytest.param(
            [["000000001", "000000002"]],
            [],
            ["000000001"],
            [],
            "legacy_entry_conflict",
            {"entry_title": "Restored AC", "controller_uid": "000000001"},
            id="ignore-cannot-hide-ambiguous-history",
        ),
        pytest.param(
            [["000000001", "000000002"]],
            ["000000001"],
            [],
            [],
            "already_configured",
            None,
            id="modern-owner-precedes-legacy-history",
        ),
        pytest.param(
            [],
            [],
            ["000000001"],
            [],
            "already_configured",
            None,
            id="ignore-only-remains-configured",
        ),
        pytest.param(
            [["000000001"]],
            [],
            [],
            [],
            "no_devices_found",
            None,
            id="bindable-single-history-policy-unchanged",
        ),
    ],
)
async def test_user_search_validated_selection_keeps_current_conflict_guidance(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    legacy_histories: list[list[str]],
    modern_uids: list[str],
    ignored_uids: list[str],
    dismissed_uids: list[str],
    expected_reason: str,
    expected_placeholders: dict | None,
) -> None:
    """A validated offered choice survives card dismissal and later Ignore restoration."""
    cards = {}
    for uid, host in (("000000001", "192.0.2.1"), ("000000005", "192.0.2.5")):
        cards[uid] = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
                "unique_id": uid,
            },
            data={CONF_HOST: host},
        )
        assert cards[uid]["type"] is FlowResultType.FORM
    with patch_discovered_controllers([]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "select_controller"
    restored = [
        _restore_owner_after_search_observation(
            hass, device_registry, DOMAIN, config_entries.SOURCE_USER, history
        )
        for history in legacy_histories
    ]
    restored.extend(
        _restore_owner_after_search_observation(
            hass, device_registry, uid, config_entries.SOURCE_USER, [uid]
        )
        for uid in modern_uids
    )
    restored.extend(
        _restore_owner_after_search_observation(
            hass, device_registry, uid, config_entries.SOURCE_IGNORE, []
        )
        for uid in ignored_uids
    )
    for uid in dismissed_uids:
        hass.config_entries.flow.async_abort(cards[uid]["flow_id"])
    devices_before = {device.id: device for device in device_registry.devices}
    with patch.object(hass.config_entries, "async_remove") as remove:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {config_flow.SELECTED_CONTROLLER_UID: "000000001"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == expected_reason
    assert result.get("description_placeholders") == expected_placeholders
    assert result.get("next_flow") is None
    remove.assert_not_called()
    assert {
        entry.entry_id: entry for entry in hass.config_entries.async_entries(DOMAIN)
    } == {entry.entry_id: entry for entry in restored}
    assert all(
        hass.config_entries.async_get_entry(entry.entry_id) is entry
        for entry in restored
    )
    assert all(
        entry.data == {"retained": True}
        and entry.options == {"retained_option": True}
        and entry.disabled_by is ConfigEntryDisabler.USER
        for entry in restored
    )
    assert {device.id: device for device in device_registry.devices} == devices_before
    assert cards["000000005"]["flow_id"] in {
        flow["flow_id"]
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    }
    assert DOMAIN not in hass.config.components
    for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
        hass.config_entries.flow.async_abort(flow["flow_id"])
    await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_user_search_rejects_unoffered_uid_before_ownership_lookup(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A forged offline UID is schema-rejected, then an offered healthy choice works."""
    with patch_discovered_controllers(
        [
            create_mock_controller("000000001", "192.0.2.1"),
            create_mock_controller("000000005", "192.0.2.5"),
        ]
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "select_controller"
    offline_owner = _restore_owner_after_search_observation(
        hass,
        device_registry,
        DOMAIN,
        config_entries.SOURCE_USER,
        ["000000008", "000000009"],
    )
    with patch.object(hass.config_entries, "async_remove") as remove:
        with pytest.raises(InvalidData):
            await hass.config_entries.flow.async_configure(
                result["flow_id"], {config_flow.SELECTED_CONTROLLER_UID: "000000009"}
            )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {config_flow.SELECTED_CONTROLLER_UID: "000000005"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "continue_setup"
    assert result["next_flow"] in {
        (config_entries.FlowType.CONFIG_FLOW, flow["flow_id"])
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"].get("unique_id") == "000000005"
    }
    remove.assert_not_called()
    assert hass.config_entries.async_entries(DOMAIN) == [offline_owner]
    assert offline_owner.unique_id == DOMAIN
    assert offline_owner.data == {"retained": True}
    assert offline_owner.options == {"retained_option": True}
    assert offline_owner.disabled_by is ConfigEntryDisabler.USER
    for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
        hass.config_entries.flow.async_abort(flow["flow_id"])
    await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
@pytest.mark.parametrize(
    ("entry_uid", "original_data"),
    [
        pytest.param("000000001", {"retained": True}, id="modern-hostless"),
        pytest.param(
            DOMAIN,
            {CONF_HOST: "192.0.2.2", "retained": True},
            id="uniquely-claimed-legacy",
        ),
    ],
)
async def test_manual_host_stale_card_saves_hostless_owner_without_confirmation(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    entry_uid: str,
    original_data: dict,
) -> None:
    """A stale card cannot bypass immediate verified host saving for hostless ownership."""
    new_host = "izone.example"
    stale_card = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
            "unique_id": "000000001",
        },
        data={CONF_HOST: new_host},
    )
    other_card = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
            "unique_id": "000000009",
        },
        data={CONF_HOST: "192.0.2.9"},
    )
    assert stale_card["type"] is FlowResultType.FORM
    assert other_card["type"] is FlowResultType.FORM
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=entry_uid,
        title="Restored AC",
        data=original_data,
        options={"retained_option": True},
        version=2,
        minor_version=2,
        disabled_by=ConfigEntryDisabler.USER,
    )
    entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "000000001")}
    )
    device_registry.async_update_device(device.id, name_by_user="My AC")
    climate = entity_registry.async_get_or_create(
        "climate",
        DOMAIN,
        "000000001_z1",
        config_entry=entry,
        device_id=device.id,
        suggested_object_id="my_zone",
    )
    entity_registry.async_update_entity(climate.entity_id, name="My Zone")
    devices_before = {device.id: device for device in device_registry.devices}
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await async_choose_manual_host(hass, result)
    with (
        patch_discovered_controllers(create_mock_controller("000000001", new_host)),
        patch.object(
            izone_discovery,
            "async_discover_by_host",
            wraps=izone_discovery.async_discover_by_host,
        ) as probe,
        patch.object(hass.config_entries, "async_remove") as remove,
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: new_host}
        )
        await hass.async_block_till_done()
    probe.assert_awaited_once_with(hass, new_host)
    remove.assert_not_called()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "host_updated"
    reload.assert_not_called()
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.unique_id == "000000001"
    assert entry.title == "Restored AC"
    assert entry.data == {"retained": True, CONF_HOST: new_host}
    assert entry.options == {"retained_option": True}
    assert entry.disabled_by is ConfigEntryDisabler.USER
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert {device.id: device for device in device_registry.devices} == devices_before
    restored = entity_registry.async_get(climate.entity_id)
    assert restored is not None
    assert restored.config_entry_id == entry.entry_id
    assert restored.device_id == device.id
    assert restored.name == "My Zone"
    assert other_card["flow_id"] in {
        flow["flow_id"]
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    }
    assert DOMAIN not in hass.config.components
    for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
        hass.config_entries.flow.async_abort(flow["flow_id"])


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_reconfigure_recovery_transition_preserves_original_entry(
    hass: HomeAssistant,
) -> None:
    """A same-UID shortcut cannot update settings after recovery begins."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000001",
        title="Original AC",
        data={CONF_HOST: "192.0.2.1", "kept": True},
        options={"kept_option": True},
        version=2,
        minor_version=2,
        disabled_by=ConfigEntryDisabler.USER,
    )
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    with (
        patch.object(hass.config, "recovery_mode", True),
        patch.object(
            izone_discovery,
            "async_discover_by_host",
            new=AsyncMock(
                return_value=ControllerEndpoint(uid="000000001", host="192.0.2.77")
            ),
        ) as probe,
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
        patch.object(hass.config_entries, "async_remove") as remove,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "izone.example"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "recovery_mode"
    probe.assert_not_awaited()
    reload.assert_not_called()
    remove.assert_not_called()
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.data == {CONF_HOST: "192.0.2.1", "kept": True}
    assert entry.options == {"kept_option": True}
    assert entry.unique_id == "000000001"
    assert entry.disabled_by is ConfigEntryDisabler.USER
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
@pytest.mark.parametrize(
    (
        "additional_uids",
        "ignored_uids",
        "expected_reason",
        "expected_uid",
        "expected_data",
        "expected_placeholders",
    ),
    [
        pytest.param(
            [],
            [],
            "host_updated",
            "000000002",
            {"kept": True, CONF_HOST: "other-izone.example"},
            {"title": "Other AC"},
            id="disabled-single-legacy",
        ),
        pytest.param(
            ["000000003"],
            [],
            "legacy_entry_conflict",
            DOMAIN,
            {"kept": True, CONF_HOST: "192.0.2.88"},
            {"entry_title": "Other AC", "controller_uid": "000000002"},
            id="ambiguous-legacy",
        ),
        pytest.param(
            [],
            ["000000002"],
            "legacy_entry_conflict",
            DOMAIN,
            {"kept": True, CONF_HOST: "192.0.2.88"},
            {"entry_title": "Other AC", "controller_uid": "000000002"},
            id="matching-ignore-and-legacy",
        ),
    ],
)
async def test_reconfigure_other_uid_retains_disabled_legacy_ownership(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    additional_uids: list[str],
    ignored_uids: list[str],
    expected_reason: str,
    expected_uid: str,
    expected_data: dict,
    expected_placeholders: dict,
) -> None:
    """Wrong-UID reconfigure uses current nondestructive routing and keeps its target."""
    original = MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000001",
        title="Original AC",
        data={CONF_HOST: "192.0.2.1"},
        options={"original_option": True},
        version=2,
        minor_version=2,
        disabled_by=ConfigEntryDisabler.USER,
    )
    original.add_to_hass(hass)
    legacy = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        title="Other AC",
        data={"kept": True, CONF_HOST: "192.0.2.88"},
        options={"kept_option": True},
        version=2,
        minor_version=2,
        disabled_by=ConfigEntryDisabler.USER,
    )
    legacy.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=legacy.entry_id, identifiers={(DOMAIN, "000000002")}
    )
    device_registry.async_update_device(device.id, name_by_user="Other bridge")
    zone = entity_registry.async_get_or_create(
        "climate",
        DOMAIN,
        "000000002_z1",
        config_entry=legacy,
        device_id=device.id,
        suggested_object_id="other_zone",
    )
    entity_registry.async_update_entity(zone.entity_id, name="Other zone")
    for uid in additional_uids:
        device_registry.async_get_or_create(
            config_entry_id=legacy.entry_id, identifiers={(DOMAIN, uid)}
        )
    for uid in ignored_uids:
        MockConfigEntry(
            domain=DOMAIN, source=config_entries.SOURCE_IGNORE, unique_id=uid, data={}
        ).add_to_hass(hass)
    entries_before = {
        entry.entry_id: entry for entry in hass.config_entries.async_entries(DOMAIN)
    }
    devices_before = {entry.id: entry for entry in device_registry.devices}
    result = await original.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    with (
        patch.object(
            izone_discovery,
            "async_discover_by_host",
            new=AsyncMock(
                return_value=ControllerEndpoint(uid="000000002", host="192.0.2.88")
            ),
        ) as probe,
        patch.object(hass.config_entries, "async_remove") as remove,
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "other-izone.example"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == expected_reason
    assert result["description_placeholders"] == expected_placeholders
    probe.assert_awaited_once_with(hass, "other-izone.example")
    remove.assert_not_called()
    reload.assert_not_called()
    assert {
        entry.entry_id: entry for entry in hass.config_entries.async_entries(DOMAIN)
    } == entries_before
    assert original.unique_id == "000000001"
    assert original.data == {CONF_HOST: "192.0.2.1"}
    assert original.options == {"original_option": True}
    assert original.disabled_by is ConfigEntryDisabler.USER
    assert legacy.unique_id == expected_uid
    assert legacy.data == expected_data
    assert legacy.title == "Other AC"
    assert legacy.options == {"kept_option": True}
    assert legacy.disabled_by is ConfigEntryDisabler.USER
    assert legacy.state is ConfigEntryState.NOT_LOADED
    assert {entry.id: entry for entry in device_registry.devices} == devices_before
    restored_zone = entity_registry.async_get(zone.entity_id)
    assert restored_zone is not None
    assert restored_zone.config_entry_id == legacy.entry_id
    assert restored_zone.device_id == device.id
    assert restored_zone.name == "Other zone"
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
@pytest.mark.parametrize(
    ("card_uids", "expected_reason", "expected_placeholders"),
    [
        pytest.param(
            ["000000001"],
            "legacy_entry_conflict",
            {"entry_title": "Restored AC", "controller_uid": "000000001"},
            id="cached-conflict-without-another-response",
        ),
        pytest.param(
            ["000000001", "000000005"],
            "continue_setup",
            None,
            id="healthy-cached-card-keeps-priority",
        ),
    ],
)
async def test_user_search_cached_card_reports_restored_conflict_without_reply(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    card_uids: list[str],
    expected_reason: str,
    expected_placeholders: dict | None,
) -> None:
    """An existing shelf card is evidence even when the next scan receives no reply."""
    cards = {}
    for uid in card_uids:
        cards[uid] = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
                "unique_id": uid,
            },
            data={CONF_HOST: "192.0.2.1"},
        )
        assert cards[uid]["type"] is FlowResultType.FORM
    legacy = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        title="Restored AC",
        data={CONF_HOST: "192.0.2.88", "retained": True},
        options={"retained_option": True},
        disabled_by=ConfigEntryDisabler.USER,
        version=2,
        minor_version=2,
    )
    legacy.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=legacy.entry_id, identifiers={(DOMAIN, "000000001")}
    )
    device_registry.async_get_or_create(
        config_entry_id=legacy.entry_id, identifiers={(DOMAIN, "000000002")}
    )
    zone = entity_registry.async_get_or_create(
        "climate", DOMAIN, "000000001_z1", config_entry=legacy, device_id=device.id
    )
    devices_before = {entry.id: entry for entry in device_registry.devices}
    with (
        patch_discovered_controllers([]),
        patch.object(hass.config_entries, "async_remove") as remove,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await async_finish_user_discover(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == expected_reason
    assert result.get("description_placeholders") == expected_placeholders
    assert (
        result.get("next_flow")
        == {
            "legacy_entry_conflict": None,
            "continue_setup": (
                config_entries.FlowType.CONFIG_FLOW,
                cards[card_uids[-1]]["flow_id"],
            ),
        }[expected_reason]
    )
    remove.assert_not_called()
    assert hass.config_entries.async_entries(DOMAIN) == [legacy]
    assert legacy.unique_id == DOMAIN
    assert legacy.data == {CONF_HOST: "192.0.2.88", "retained": True}
    assert legacy.options == {"retained_option": True}
    assert legacy.disabled_by is ConfigEntryDisabler.USER
    assert legacy.state is ConfigEntryState.NOT_LOADED
    assert {entry.id: entry for entry in device_registry.devices} == devices_before
    assert entity_registry.async_get(zone.entity_id) == zone
    assert {
        flow["flow_id"]
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    } == {card["flow_id"] for card in cards.values()}
    assert DOMAIN not in hass.config.components
    for card in cards.values():
        hass.config_entries.flow.async_abort(card["flow_id"])
    await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
@pytest.mark.parametrize("other_uid", [DOMAIN, "000000002"], ids=["legacy", "modern"])
async def test_reconfigure_other_saved_host_retries_after_legacy_binding(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    other_uid: str,
) -> None:
    """A wrong controller's saved address stays a retry, even if binding drops it."""
    original = MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000001",
        title="Original AC",
        data={CONF_HOST: "192.0.2.1", "original": True},
        options={"original_option": True},
        disabled_by=ConfigEntryDisabler.USER,
        version=2,
        minor_version=2,
    )
    original.add_to_hass(hass)
    other = MockConfigEntry(
        domain=DOMAIN,
        unique_id=other_uid,
        title="Other AC",
        data={CONF_HOST: "other-izone.example", "retained": True},
        options={"retained_option": True},
        disabled_by=ConfigEntryDisabler.USER,
        version=2,
        minor_version=2,
    )
    other.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=other.entry_id, identifiers={(DOMAIN, "000000002")}
    )
    zone = entity_registry.async_get_or_create(
        "climate", DOMAIN, "000000002_z1", config_entry=other, device_id=device.id
    )
    devices_before = {entry.id: entry for entry in device_registry.devices}
    result = await original.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    with (
        patch.object(
            izone_discovery,
            "async_discover_by_host",
            new=AsyncMock(
                side_effect=[
                    ControllerEndpoint(uid="000000002", host="192.0.2.2"),
                    ControllerEndpoint(uid="000000001", host="192.0.2.3"),
                ]
            ),
        ) as probe,
        patch.object(hass.config_entries, "async_remove") as remove,
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "other-izone.example"}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reconfigure"
        assert result["errors"] == {"base": "wrong_controller_configured"}
        assert result["description_placeholders"] == {
            "controller_uid": "000000001",
            "host": "other-izone.example",
            "found_uid": "000000002",
        }
        assert original.data == {CONF_HOST: "192.0.2.1", "original": True}
        assert (
            other.data
            == {
                DOMAIN: {"retained": True},
                "000000002": {CONF_HOST: "other-izone.example", "retained": True},
            }[other_uid]
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "correct-izone.example"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert original.data == {CONF_HOST: "correct-izone.example", "original": True}
    assert original.options == {"original_option": True}
    assert original.disabled_by is ConfigEntryDisabler.USER
    assert other.unique_id == "000000002"
    assert other.title == "Other AC"
    assert other.options == {"retained_option": True}
    assert other.disabled_by is ConfigEntryDisabler.USER
    assert other.state is ConfigEntryState.NOT_LOADED
    assert {entry.id: entry for entry in device_registry.devices} == devices_before
    assert entity_registry.async_get(zone.entity_id) == zone
    assert {entry.entry_id for entry in hass.config_entries.async_entries(DOMAIN)} == {
        original.entry_id,
        other.entry_id,
    }
    assert probe.await_args_list == [
        call(hass, "other-izone.example"),
        call(hass, "correct-izone.example"),
    ]
    remove.assert_not_called()
    reload.assert_not_called()
    assert DOMAIN not in hass.config.components


@pytest.fixture
def reconfigure_legacy_pair(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> tuple[MockConfigEntry, MockConfigEntry, dr.DeviceEntry, er.RegistryEntry]:
    """Create disabled reconfigure and legacy entries with retained registry identity."""
    original = MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000001",
        title="Original AC",
        data={CONF_HOST: "192.0.2.1", "original": True},
        options={"original_option": True},
        disabled_by=ConfigEntryDisabler.USER,
        version=2,
        minor_version=2,
    )
    original.add_to_hass(hass)
    legacy = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        title="Other AC",
        data={CONF_HOST: "other-izone.example", "retained": True},
        options={"retained_option": True},
        disabled_by=ConfigEntryDisabler.USER,
        version=2,
        minor_version=2,
    )
    legacy.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=legacy.entry_id, identifiers={(DOMAIN, "000000002")}
    )
    zone = entity_registry.async_get_or_create(
        "climate", DOMAIN, "000000002_z1", config_entry=legacy, device_id=device.id
    )
    return original, legacy, device, zone


async def _async_reconfigure_with_discovery_during_probe(
    hass: HomeAssistant,
    original: MockConfigEntry,
    legacy: MockConfigEntry,
    current_data: dict,
) -> config_entries.ConfigFlowResult:
    """Bind through an actual discovery flow while the real reconfigure step awaits."""
    started = asyncio.Event()
    release = asyncio.Event()

    async def probe_host(_hass: HomeAssistant, _host: str) -> ControllerEndpoint:
        started.set()
        await release.wait()
        return ControllerEndpoint(uid="000000002", host="192.0.2.2")

    result = await original.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    with patch.object(
        izone_discovery, "async_discover_by_host", new=AsyncMock(side_effect=probe_host)
    ) as probe:
        task = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_HOST: "other-izone.example"}
            )
        )
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            discovery = await hass.config_entries.flow.async_init(
                DOMAIN,
                context={
                    "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
                    "unique_id": "000000002",
                },
                data={CONF_HOST: "192.0.2.2"},
            )
            assert discovery["type"] is FlowResultType.ABORT
            assert discovery["reason"] == "already_configured"
            assert legacy.unique_id == "000000002"
            assert legacy.data == {"retained": True}
            hass.config_entries.async_update_entry(legacy, data=current_data)
        finally:
            release.set()
            result = await task
    probe.assert_awaited_once_with(hass, "other-izone.example")
    return result


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
@pytest.mark.parametrize(
    ("saved_host", "current_data"),
    [
        pytest.param(
            "other-izone.example", {"retained": True}, id="binding-clears-host"
        ),
        pytest.param(
            "other-izone.example",
            {"retained": True, CONF_HOST: None},
            id="current-none-falls-back-to-captured-host",
        ),
        pytest.param(
            "previous-izone.example",
            {"retained": True, CONF_HOST: "other-izone.example"},
            id="newer-current-host-wins-over-captured-address",
        ),
        pytest.param(
            "other-izone.example",
            {"retained": True, CONF_HOST: "newer-izone.example"},
            id="newer-different-host-is-preserved-for-retry",
        ),
    ],
)
async def test_reconfigure_saved_host_survives_binding_while_probe_awaits(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    reconfigure_legacy_pair: tuple[
        MockConfigEntry, MockConfigEntry, dr.DeviceEntry, er.RegistryEntry
    ],
    saved_host: str,
    current_data: dict,
) -> None:
    """Concurrent binding keeps wrong-controller retry without restoring stale data."""
    original, legacy, device, zone = reconfigure_legacy_pair
    hass.config_entries.async_update_entry(
        legacy, data={CONF_HOST: saved_host, "retained": True}
    )
    devices_before = {entry.id: entry for entry in device_registry.devices}
    with (
        patch.object(hass.config_entries, "async_remove") as remove,
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await _async_reconfigure_with_discovery_during_probe(
            hass, original, legacy, current_data
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reconfigure"
        assert result["errors"] == {"base": "wrong_controller_configured"}
        assert legacy.data == current_data
        assert original.data == {CONF_HOST: "192.0.2.1", "original": True}
        with patch.object(
            izone_discovery,
            "async_discover_by_host",
            new=AsyncMock(
                return_value=ControllerEndpoint(uid="000000001", host="192.0.2.3")
            ),
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_HOST: "correct-izone.example"}
            )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert original.data == {CONF_HOST: "correct-izone.example", "original": True}
    assert original.options == {"original_option": True}
    assert original.disabled_by is ConfigEntryDisabler.USER
    assert legacy.data == current_data
    assert legacy.unique_id == "000000002"
    assert legacy.options == {"retained_option": True}
    assert legacy.disabled_by is ConfigEntryDisabler.USER
    assert legacy.state is ConfigEntryState.NOT_LOADED
    assert {entry.id: entry for entry in device_registry.devices} == devices_before
    assert entity_registry.async_get(zone.entity_id) == zone
    assert zone.device_id == device.id
    remove.assert_not_called()
    reload.assert_not_called()
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
@pytest.mark.parametrize("host", ["other-izone.example", "new-izone.example"])
async def test_reconfigure_disabled_legacy_target_recognises_its_bound_entry_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    reconfigure_legacy_pair: tuple[
        MockConfigEntry, MockConfigEntry, dr.DeviceEntry, er.RegistryEntry
    ],
    host: str,
) -> None:
    """Binding the target's own controller completes that entry's reconfigure."""
    original, legacy, device, zone = reconfigure_legacy_pair
    devices_before = {entry.id: entry for entry in device_registry.devices}
    result = await legacy.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    with (
        patch.object(
            izone_discovery,
            "async_discover_by_host",
            new=AsyncMock(
                return_value=ControllerEndpoint(uid="000000002", host="192.0.2.2")
            ),
        ) as probe,
        patch.object(hass.config_entries, "async_remove") as remove,
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: host}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert result["description_placeholders"] == {"title": "Other AC"}
    assert legacy.unique_id == "000000002"
    assert legacy.data == {"retained": True, CONF_HOST: host}
    assert legacy.title == "Other AC"
    assert legacy.options == {"retained_option": True}
    assert legacy.disabled_by is ConfigEntryDisabler.USER
    assert legacy.state is ConfigEntryState.NOT_LOADED
    assert original.data == {CONF_HOST: "192.0.2.1", "original": True}
    assert original.options == {"original_option": True}
    assert {entry.id: entry for entry in device_registry.devices} == devices_before
    assert entity_registry.async_get(zone.entity_id) == zone
    assert zone.config_entry_id == legacy.entry_id
    assert zone.device_id == device.id
    assert {entry.entry_id for entry in hass.config_entries.async_entries(DOMAIN)} == {
        original.entry_id,
        legacy.entry_id,
    }
    probe.assert_awaited_once_with(hass, host)
    remove.assert_not_called()
    reload.assert_not_called()
    assert DOMAIN not in hass.config.components


@pytest.fixture
async def automatic_address_reconfigure_entries(
    hass: HomeAssistant,
    mock_create_discovery: AsyncMock,
    mock_discovery_service: Mock,
) -> AsyncGenerator[
    tuple[MockConfigEntry, MockConfigEntry, Callable[[ControllerEndpoint], None]]
]:
    """Load a real entry setup and capture its genuine library address callback."""
    original = MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000001",
        title="Original AC",
        data={CONF_HOST: "192.0.2.1", "original": True},
        options={"original_option": True},
        disabled_by=ConfigEntryDisabler.USER,
        version=2,
        minor_version=2,
    )
    original.add_to_hass(hass)
    other = MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000002",
        title="Other AC",
        data={CONF_HOST: "192.0.2.2", "retained": True},
        options={"retained_option": True},
        version=2,
        minor_version=2,
    )
    other.add_to_hass(hass)
    mock_discovery_service.create_controller.return_value = create_mock_controller(
        "000000002", "192.0.2.2"
    )
    with patch("homeassistant.components.izone.PLATFORMS", []):
        assert await hass.config_entries.async_setup(other.entry_id)
        await hass.async_block_till_done()
        address_changed = mock_discovery_service.create_controller.await_args.kwargs[
            "on_address_changed"
        ]
        assert other.state is ConfigEntryState.LOADED
        yield original, other, address_changed


async def _automatic_address_once(
    _hass: HomeAssistant,
    _other: MockConfigEntry,
    address_changed: Callable[[ControllerEndpoint], None],
) -> None:
    """Deliver one real automatic address update."""
    address_changed(ControllerEndpoint(uid="000000002", host="192.0.2.99"))


async def _automatic_address_twice(
    _hass: HomeAssistant,
    _other: MockConfigEntry,
    address_changed: Callable[[ControllerEndpoint], None],
) -> None:
    """Deliver a contiguous chain of two real automatic updates."""
    address_changed(ControllerEndpoint(uid="000000002", host="192.0.2.98"))
    address_changed(ControllerEndpoint(uid="000000002", host="192.0.2.99"))


async def _explicit_endpoint_ip(
    hass: HomeAssistant,
    other: MockConfigEntry,
    _address_changed: Callable[[ControllerEndpoint], None],
) -> None:
    """Save the endpoint IP explicitly without an automatic callback."""
    hass.config_entries.async_update_entry(
        other, data={**other.data, CONF_HOST: "192.0.2.99"}
    )


async def _explicit_then_automatic_address(
    hass: HomeAssistant,
    other: MockConfigEntry,
    address_changed: Callable[[ControllerEndpoint], None],
) -> None:
    """An automatic update must not hide an intervening explicit save."""
    hass.config_entries.async_update_entry(
        other, data={**other.data, CONF_HOST: "192.0.2.98"}
    )
    address_changed(ControllerEndpoint(uid="000000002", host="192.0.2.99"))


async def _automatic_then_explicit_address(
    hass: HomeAssistant,
    other: MockConfigEntry,
    address_changed: Callable[[ControllerEndpoint], None],
) -> None:
    """An explicit save after automatic discovery must end its provenance."""
    address_changed(ControllerEndpoint(uid="000000002", host="192.0.2.98"))
    hass.config_entries.async_update_entry(
        other, data={**other.data, CONF_HOST: "192.0.2.99"}
    )


async def _automatic_explicit_automatic_address(
    hass: HomeAssistant,
    other: MockConfigEntry,
    address_changed: Callable[[ControllerEndpoint], None],
) -> None:
    """A later automatic callback cannot reconnect a broken provenance chain."""
    address_changed(ControllerEndpoint(uid="000000002", host="192.0.2.97"))
    hass.config_entries.async_update_entry(
        other, data={**other.data, CONF_HOST: "192.0.2.98"}
    )
    address_changed(ControllerEndpoint(uid="000000002", host="192.0.2.99"))


async def _explicit_then_two_automatic_addresses(
    hass: HomeAssistant,
    other: MockConfigEntry,
    address_changed: Callable[[ControllerEndpoint], None],
) -> None:
    """A second automatic callback cannot heal an initially broken chain."""
    hass.config_entries.async_update_entry(
        other, data={**other.data, CONF_HOST: "192.0.2.97"}
    )
    address_changed(ControllerEndpoint(uid="000000002", host="192.0.2.98"))
    address_changed(ControllerEndpoint(uid="000000002", host="192.0.2.99"))


async def _public_reconfigure_then_automatic_address(
    hass: HomeAssistant,
    other: MockConfigEntry,
    address_changed: Callable[[ControllerEndpoint], None],
) -> None:
    """Use the companion entry's supported manual reconfigure before discovery."""
    result = await other.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    with patch.object(
        izone_discovery,
        "async_discover_by_host",
        new=AsyncMock(
            return_value=ControllerEndpoint(uid="000000002", host="192.0.2.98")
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.98"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    address_changed(ControllerEndpoint(uid="000000002", host="192.0.2.99"))


async def _explicit_hostname_before_automatic_address(
    hass: HomeAssistant,
    other: MockConfigEntry,
    address_changed: Callable[[ControllerEndpoint], None],
) -> None:
    """The existing automatic callback keeps an explicitly selected hostname."""
    hass.config_entries.async_update_entry(
        other, data={**other.data, CONF_HOST: "chosen-izone.example"}
    )
    address_changed(ControllerEndpoint(uid="000000002", host="192.0.2.99"))


async def _reentrant_explicit_address_during_automatic_write(
    hass: HomeAssistant,
    other: MockConfigEntry,
    address_changed: Callable[[ControllerEndpoint], None],
) -> None:
    """A real Core subscriber supersedes the automatic write synchronously."""
    armed = True

    @callback
    def on_entry_change(
        change: config_entries.ConfigEntryChange, changed: config_entries.ConfigEntry
    ) -> None:
        nonlocal armed
        if (
            armed
            and change is config_entries.ConfigEntryChange.UPDATED
            and changed is other
            and changed.data.get(CONF_HOST) == "192.0.2.99"
        ):
            armed = False
            hass.config_entries.async_update_entry(
                other, data={**other.data, CONF_HOST: "192.0.2.77"}
            )

    unsubscribe = async_dispatcher_connect(
        hass, config_entries.SIGNAL_CONFIG_ENTRY_CHANGED, on_entry_change
    )
    try:
        address_changed(ControllerEndpoint(uid="000000002", host="192.0.2.99"))
    finally:
        unsubscribe()
    assert not armed


async def _async_reconfigure_during_address_operation(
    hass: HomeAssistant,
    original: MockConfigEntry,
    other: MockConfigEntry,
    address_changed: Callable[[ControllerEndpoint], None],
    operation: Callable[
        [HomeAssistant, MockConfigEntry, Callable[[ControllerEndpoint], None]],
        Awaitable[None],
    ],
    typed_host: str,
) -> config_entries.ConfigFlowResult:
    """Perform a real address operation while the public reconfigure awaits its probe."""
    started = asyncio.Event()
    release = asyncio.Event()

    async def probe_host(_hass: HomeAssistant, _host: str) -> ControllerEndpoint:
        started.set()
        await release.wait()
        return ControllerEndpoint(
            uid="000000002",
            host={"192.0.2.2": "192.0.2.2", "192.0.2.99": "192.0.2.99"}.get(
                _host, "192.0.2.99"
            ),
        )

    result = await original.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    with patch.object(
        izone_discovery, "async_discover_by_host", new=AsyncMock(side_effect=probe_host)
    ) as probe:
        task = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_HOST: typed_host}
            )
        )
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            await operation(hass, other, address_changed)
        finally:
            release.set()
            result = await task
    probe.assert_awaited_once_with(hass, typed_host)
    return result


@pytest.mark.parametrize(
    "operation",
    [
        pytest.param(_automatic_address_once, id="one-real-auto-update"),
        pytest.param(_automatic_address_twice, id="contiguous-real-auto-chain"),
    ],
)
async def test_reconfigure_saves_hostname_after_genuine_automatic_refresh(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    automatic_address_reconfigure_entries: tuple[
        MockConfigEntry, MockConfigEntry, Callable[[ControllerEndpoint], None]
    ],
    mock_discovery_service: Mock,
    operation: Callable[
        [HomeAssistant, MockConfigEntry, Callable[[ControllerEndpoint], None]],
        Awaitable[None],
    ],
) -> None:
    """Only an uninterrupted genuine automatic refresh permits the verified hostname."""
    original, other, address_changed = automatic_address_reconfigure_entries
    devices_before = {device.id: device for device in device_registry.devices}
    with (
        patch.object(hass.config_entries, "async_remove") as remove,
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await _async_reconfigure_during_address_operation(
            hass, original, other, address_changed, operation, "other-izone.example"
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "host_updated"
    assert other.data == {CONF_HOST: "other-izone.example", "retained": True}
    assert other.options == {"retained_option": True}
    assert other.unique_id == "000000002"
    assert other.disabled_by is None
    assert other.state is ConfigEntryState.LOADED
    assert original.data == {CONF_HOST: "192.0.2.1", "original": True}
    assert original.disabled_by is ConfigEntryDisabler.USER
    assert {device.id: device for device in device_registry.devices} == devices_before
    mock_discovery_service.set_host_name.assert_called_once_with(
        "000000002", "other-izone.example"
    )
    remove.assert_not_called()
    reload.assert_not_called()


async def _async_submit_accepted_other_host(
    hass: HomeAssistant, other: MockConfigEntry, host: str
) -> None:
    """Submit a supported own-target address save, even when its value is unchanged."""
    result = await other.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    with patch.object(
        izone_discovery,
        "async_discover_by_host",
        new=AsyncMock(return_value=ControllerEndpoint(uid="000000002", host=host)),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: host}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert other.data[CONF_HOST] == host


async def _auto_then_explicit_noop_save(
    hass: HomeAssistant,
    other: MockConfigEntry,
    address_changed: Callable[[ControllerEndpoint], None],
) -> None:
    """Accept a no-op save after a genuine automatic address refresh."""
    address_changed(ControllerEndpoint(uid="000000002", host="192.0.2.99"))
    before_data = other.data
    await _async_submit_accepted_other_host(hass, other, "192.0.2.99")
    assert other.data is before_data


async def _auto_then_explicit_captured_host_save(
    hass: HomeAssistant,
    other: MockConfigEntry,
    address_changed: Callable[[ControllerEndpoint], None],
) -> None:
    """Accept an explicit change back to the captured address after discovery."""
    address_changed(ControllerEndpoint(uid="000000002", host="192.0.2.99"))
    await _async_submit_accepted_other_host(hass, other, "192.0.2.2")


async def _explicit_noop_without_automatic_save(
    hass: HomeAssistant,
    other: MockConfigEntry,
    _address_changed: Callable[[ControllerEndpoint], None],
) -> None:
    """Accept a no-op save while preserving the same immutable data mapping."""
    before_data = other.data
    await _async_submit_accepted_other_host(hass, other, "192.0.2.2")
    assert other.data is before_data


async def _explicit_address_round_trip(
    hass: HomeAssistant,
    other: MockConfigEntry,
    _address_changed: Callable[[ControllerEndpoint], None],
) -> None:
    """Accept two explicit saves ending at the original captured value."""
    await _async_submit_accepted_other_host(hass, other, "192.0.2.98")
    await _async_submit_accepted_other_host(hass, other, "192.0.2.2")


@pytest.mark.parametrize(
    ("operation", "typed_host", "expected_host"),
    [
        pytest.param(
            _automatic_address_once,
            "192.0.2.2",
            "192.0.2.99",
            id="auto-refresh-does-not-restore-typed-captured-ip",
        ),
        pytest.param(
            _auto_then_explicit_noop_save,
            "other-izone.example",
            "192.0.2.99",
            id="accepted-noop-after-auto-breaks-provenance",
        ),
        pytest.param(
            _auto_then_explicit_captured_host_save,
            "other-izone.example",
            "192.0.2.2",
            id="accepted-change-back-after-auto-keeps-latest-choice",
        ),
        pytest.param(
            _explicit_noop_without_automatic_save,
            "other-izone.example",
            "192.0.2.2",
            id="accepted-noop-blocks-stable-host-alternative",
        ),
        pytest.param(
            _explicit_address_round_trip,
            "other-izone.example",
            "192.0.2.2",
            id="accepted-explicit-round-trip-keeps-latest-choice",
        ),
        pytest.param(
            _explicit_endpoint_ip,
            "192.0.2.99",
            "192.0.2.99",
            id="explicit-ip-equals-typed-and-endpoint-ip",
        ),
        pytest.param(
            _explicit_then_automatic_address,
            "other-izone.example",
            "192.0.2.99",
            id="manual-then-auto-breaks-chain",
        ),
        pytest.param(
            _automatic_then_explicit_address,
            "other-izone.example",
            "192.0.2.99",
            id="auto-then-manual-breaks-chain",
        ),
        pytest.param(
            _automatic_explicit_automatic_address,
            "other-izone.example",
            "192.0.2.99",
            id="auto-manual-auto-cannot-reconnect-chain",
        ),
        pytest.param(
            _explicit_then_two_automatic_addresses,
            "other-izone.example",
            "192.0.2.99",
            id="manual-auto-auto-cannot-heal-chain",
        ),
        pytest.param(
            _public_reconfigure_then_automatic_address,
            "other-izone.example",
            "192.0.2.99",
            id="supported-manual-reconfigure-then-auto",
        ),
        pytest.param(
            _explicit_hostname_before_automatic_address,
            "other-izone.example",
            "chosen-izone.example",
            id="explicit-hostname-kept-by-real-callback",
        ),
        pytest.param(
            _reentrant_explicit_address_during_automatic_write,
            "other-izone.example",
            "192.0.2.77",
            id="core-listener-supersedes-auto-write",
        ),
    ],
)
async def test_reconfigure_preserves_explicit_saves_during_probe(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    automatic_address_reconfigure_entries: tuple[
        MockConfigEntry, MockConfigEntry, Callable[[ControllerEndpoint], None]
    ],
    operation: Callable[
        [HomeAssistant, MockConfigEntry, Callable[[ControllerEndpoint], None]],
        Awaitable[None],
    ],
    typed_host: str,
    expected_host: str,
) -> None:
    """Neither IP equality nor auto/manual interleavings establish automatic ownership."""
    original, other, address_changed = automatic_address_reconfigure_entries
    devices_before = {device.id: device for device in device_registry.devices}
    with (
        patch.object(hass.config_entries, "async_remove") as remove,
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await _async_reconfigure_during_address_operation(
            hass, original, other, address_changed, operation, typed_host
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reconfigure"
        assert result["errors"] == {"base": "wrong_controller_configured"}
        assert other.data == {CONF_HOST: expected_host, "retained": True}
        with patch.object(
            izone_discovery,
            "async_discover_by_host",
            new=AsyncMock(
                return_value=ControllerEndpoint(uid="000000001", host="192.0.2.3")
            ),
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_HOST: "correct-izone.example"}
            )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert other.data == {CONF_HOST: expected_host, "retained": True}
    assert other.options == {"retained_option": True}
    assert other.unique_id == "000000002"
    assert other.state is ConfigEntryState.LOADED
    assert other.disabled_by is None
    assert original.data == {CONF_HOST: "correct-izone.example", "original": True}
    assert original.options == {"original_option": True}
    assert original.disabled_by is ConfigEntryDisabler.USER
    assert {device.id: device for device in device_registry.devices} == devices_before
    assert {entry.entry_id for entry in hass.config_entries.async_entries(DOMAIN)} == {
        original.entry_id,
        other.entry_id,
    }
    remove.assert_not_called()
    reload.assert_not_called()


@pytest.fixture
async def hostless_setup_reconfigure_entries(
    hass: HomeAssistant,
    mock_create_discovery: AsyncMock,
    mock_discovery_service: Mock,
) -> AsyncGenerator[tuple[MockConfigEntry, MockConfigEntry]]:
    """Prepare an unloaded hostless modern entry for real concurrent UID setup."""
    original = MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000001",
        title="Original AC",
        data={CONF_HOST: "192.0.2.1", "original": True},
        options={"original_option": True},
        disabled_by=ConfigEntryDisabler.USER,
        version=2,
        minor_version=2,
    )
    original.add_to_hass(hass)
    other = MockConfigEntry(
        domain=DOMAIN,
        unique_id="000000002",
        title="Hostless AC",
        data={"retained": True},
        options={"retained_option": True},
        version=2,
        minor_version=2,
    )
    other.add_to_hass(hass)
    mock_discovery_service.create_controller.return_value = create_mock_controller(
        "000000002", "192.0.2.99"
    )
    with patch("homeassistant.components.izone.PLATFORMS", []):
        yield original, other


async def _leave_initial_setup_hostless(
    _hass: HomeAssistant, _other: MockConfigEntry
) -> None:
    """Allow UID discovery to supply the initial saved address."""


async def _save_host_while_initial_uid_lookup_waits(
    hass: HomeAssistant, other: MockConfigEntry
) -> None:
    """Persist a user-selected address during the actual UID lookup."""
    hass.config_entries.async_update_entry(
        other, data={**other.data, CONF_HOST: "chosen-during-setup.example"}
    )


async def _async_finish_setup_during_reconfigure_probe(
    hass: HomeAssistant,
    original: MockConfigEntry,
    other: MockConfigEntry,
    mock_discovery_service: Mock,
    during_lookup: Callable[[HomeAssistant, MockConfigEntry], Awaitable[None]],
) -> config_entries.ConfigFlowResult:
    """Run real entry setup and its UID lookup inside a pending public host probe."""
    probe_started = asyncio.Event()
    release_probe = asyncio.Event()
    uid_started = asyncio.Event()
    release_uid = asyncio.Event()

    async def pending_probe(_hass: HomeAssistant, _host: str) -> ControllerEndpoint:
        probe_started.set()
        await release_probe.wait()
        return ControllerEndpoint(uid="000000002", host="192.0.2.99")

    async def pending_uid_lookup(_uid: str) -> ControllerEndpoint:
        uid_started.set()
        await release_uid.wait()
        return ControllerEndpoint(uid="000000002", host="192.0.2.99")

    result = await original.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    with (
        patch.object(
            izone_discovery,
            "async_discover_by_host",
            new=AsyncMock(side_effect=pending_probe),
        ),
        patch.object(
            mock_discovery_service,
            "discover_by_uid",
            new=AsyncMock(side_effect=pending_uid_lookup),
        ) as uid_lookup,
    ):
        probe_task = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_HOST: "other-izone.example"}
            )
        )
        setup_tasks = []
        try:
            await asyncio.wait_for(probe_started.wait(), timeout=5)
            setup_tasks.append(
                hass.async_create_task(hass.config_entries.async_setup(other.entry_id))
            )
            await asyncio.wait_for(uid_started.wait(), timeout=5)
            await during_lookup(hass, other)
            release_uid.set()
            assert await setup_tasks[0]
            assert other.state is ConfigEntryState.LOADED
        finally:
            release_uid.set()
            release_probe.set()
            await asyncio.gather(probe_task, *setup_tasks)
        result = probe_task.result()
    uid_lookup.assert_awaited_once_with("000000002")
    return result


async def test_reconfigure_tracks_initial_host_save_during_real_setup(
    hass: HomeAssistant,
    mock_discovery_service: Mock,
    hostless_setup_reconfigure_entries: tuple[MockConfigEntry, MockConfigEntry],
) -> None:
    """A hostless companion finishing setup can accept the verified hostname."""
    original, other = hostless_setup_reconfigure_entries
    with (
        patch.object(hass.config_entries, "async_remove") as remove,
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await _async_finish_setup_during_reconfigure_probe(
            hass, original, other, mock_discovery_service, _leave_initial_setup_hostless
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "host_updated"
    assert other.data == {"retained": True, CONF_HOST: "other-izone.example"}
    assert other.options == {"retained_option": True}
    assert other.unique_id == "000000002"
    assert other.state is ConfigEntryState.LOADED
    assert other.disabled_by is None
    assert original.data == {CONF_HOST: "192.0.2.1", "original": True}
    assert original.disabled_by is ConfigEntryDisabler.USER
    assert mock_discovery_service.create_controller.await_args.args == (
        "000000002",
        "192.0.2.99",
    )
    mock_discovery_service.set_host_name.assert_called_once_with(
        "000000002", "other-izone.example"
    )
    remove.assert_not_called()
    reload.assert_not_called()


async def test_initial_setup_keeps_address_saved_during_uid_lookup(
    hass: HomeAssistant,
    mock_discovery_service: Mock,
    hostless_setup_reconfigure_entries: tuple[MockConfigEntry, MockConfigEntry],
) -> None:
    """UID discovery and the pending wrong-target flow both keep a newer saved choice."""
    original, other = hostless_setup_reconfigure_entries
    with (
        patch.object(hass.config_entries, "async_remove") as remove,
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await _async_finish_setup_during_reconfigure_probe(
            hass,
            original,
            other,
            mock_discovery_service,
            _save_host_while_initial_uid_lookup_waits,
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reconfigure"
        assert result["errors"] == {"base": "wrong_controller_configured"}
        assert other.data == {
            "retained": True,
            CONF_HOST: "chosen-during-setup.example",
        }
        assert mock_discovery_service.create_controller.await_args.args == (
            "000000002",
            "chosen-during-setup.example",
        )
        with patch.object(
            izone_discovery,
            "async_discover_by_host",
            new=AsyncMock(
                return_value=ControllerEndpoint(uid="000000001", host="192.0.2.3")
            ),
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_HOST: "correct-izone.example"}
            )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert other.data == {"retained": True, CONF_HOST: "chosen-during-setup.example"}
    assert other.options == {"retained_option": True}
    assert other.state is ConfigEntryState.LOADED
    assert other.disabled_by is None
    assert original.data == {CONF_HOST: "correct-izone.example", "original": True}
    assert original.disabled_by is ConfigEntryDisabler.USER
    mock_discovery_service.set_host_name.assert_not_called()
    remove.assert_not_called()
    reload.assert_not_called()


async def _async_reconfigure_with_pending_action(
    hass: HomeAssistant,
    target: MockConfigEntry,
    action: Callable[[], Awaitable[None]],
    requested_host: str,
) -> config_entries.ConfigFlowResult:
    """Execute a genuine concurrent action during a public target host probe."""
    started = asyncio.Event()
    release = asyncio.Event()

    async def pending_probe(_hass: HomeAssistant, _host: str) -> ControllerEndpoint:
        started.set()
        await release.wait()
        return ControllerEndpoint(uid="000000002", host="192.0.2.99")

    result = await target.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    with patch.object(
        izone_discovery,
        "async_discover_by_host",
        new=AsyncMock(side_effect=pending_probe),
    ):
        task = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_HOST: requested_host}
            )
        )
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            await action()
        finally:
            release.set()
            result = await task
    return result


async def _async_bind_then_setup_other(
    hass: HomeAssistant, other: MockConfigEntry, expected_bound_data: dict
) -> None:
    """Bind through real discovery, then run real entry setup and UID host save."""
    discovery = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
            "unique_id": "000000002",
        },
        data={CONF_HOST: "192.0.2.99"},
    )
    assert discovery["type"] is FlowResultType.ABORT
    assert discovery["reason"] == "already_configured"
    assert other.unique_id == "000000002"
    assert other.data == expected_bound_data
    assert await hass.config_entries.async_setup(other.entry_id)
    assert other.state is ConfigEntryState.LOADED


async def test_reconfigure_tracks_passive_binding_then_real_initial_host_save(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_discovery_service: Mock,
    hostless_setup_reconfigure_entries: tuple[MockConfigEntry, MockConfigEntry],
) -> None:
    """Passive binding may bridge the genuine initial host-update provenance chain."""
    original, other = hostless_setup_reconfigure_entries
    hass.config_entries.async_update_entry(
        other, unique_id=DOMAIN, data={"retained": True, CONF_HOST: "192.0.2.2"}
    )
    device = device_registry.async_get_or_create(
        config_entry_id=other.entry_id, identifiers={(DOMAIN, "000000002")}
    )
    zone = entity_registry.async_get_or_create(
        "climate", DOMAIN, "000000002_z1", config_entry=other, device_id=device.id
    )
    mock_discovery_service.discover_by_uid.return_value = ControllerEndpoint(
        uid="000000002", host="192.0.2.99"
    )

    async def bind_and_setup() -> None:
        await _async_bind_then_setup_other(hass, other, {"retained": True})

    with (
        patch.object(hass.config_entries, "async_remove") as remove,
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await _async_reconfigure_with_pending_action(
            hass, original, bind_and_setup, "other-izone.example"
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "host_updated"
    assert other.data == {"retained": True, CONF_HOST: "other-izone.example"}
    assert other.options == {"retained_option": True}
    assert other.unique_id == "000000002"
    assert other.state is ConfigEntryState.LOADED
    assert other.disabled_by is None
    assert original.data == {CONF_HOST: "192.0.2.1", "original": True}
    assert original.disabled_by is ConfigEntryDisabler.USER
    assert entity_registry.async_get(zone.entity_id) == zone
    assert device_registry.async_get(device.id).identifiers == {(DOMAIN, "000000002")}
    mock_discovery_service.discover_by_uid.assert_awaited_once_with("000000002")
    mock_discovery_service.set_host_name.assert_called_once_with(
        "000000002", "other-izone.example"
    )
    remove.assert_not_called()
    reload.assert_not_called()


async def test_passive_binding_does_not_attribute_reentrant_manual_host_to_auto(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_discovery_service: Mock,
    hostless_setup_reconfigure_entries: tuple[MockConfigEntry, MockConfigEntry],
) -> None:
    """A real Core subscriber's explicit data replacement breaks passive provenance."""
    original, other = hostless_setup_reconfigure_entries
    hass.config_entries.async_update_entry(
        other, unique_id=DOMAIN, data={"retained": True, CONF_HOST: "192.0.2.2"}
    )
    device = device_registry.async_get_or_create(
        config_entry_id=other.entry_id, identifiers={(DOMAIN, "000000002")}
    )
    saved = []

    async def bind_and_setup() -> None:
        unsubscribe = _subscribe_explicit_address_during_binding(hass, other, saved)
        try:
            await _async_bind_then_setup_other(
                hass,
                other,
                {"retained": True, CONF_HOST: "chosen-during-binding.example"},
            )
        finally:
            unsubscribe()

    with (
        patch.object(hass.config_entries, "async_remove") as remove,
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await _async_reconfigure_with_pending_action(
            hass, original, bind_and_setup, "other-izone.example"
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "wrong_controller_configured"}
        assert other.data == {
            "retained": True,
            CONF_HOST: "chosen-during-binding.example",
        }
        with patch.object(
            izone_discovery,
            "async_discover_by_host",
            new=AsyncMock(
                return_value=ControllerEndpoint(uid="000000001", host="192.0.2.3")
            ),
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_HOST: "correct-izone.example"}
            )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert saved == [other.entry_id]
    assert other.data == {"retained": True, CONF_HOST: "chosen-during-binding.example"}
    assert other.options == {"retained_option": True}
    assert other.state is ConfigEntryState.LOADED
    assert device_registry.async_get(device.id).identifiers == {(DOMAIN, "000000002")}
    mock_discovery_service.discover_by_uid.assert_not_awaited()
    mock_discovery_service.set_host_name.assert_not_called()
    remove.assert_not_called()
    reload.assert_not_called()


def _subscribe_explicit_address_during_binding(
    hass: HomeAssistant, other: MockConfigEntry, saved: list[str]
) -> Callable[[], None]:
    """Replace a binding write using the real synchronous Core entry notification."""

    @callback
    def on_entry_change(
        change: config_entries.ConfigEntryChange, changed: config_entries.ConfigEntry
    ) -> None:
        if (
            not saved
            and change is config_entries.ConfigEntryChange.UPDATED
            and changed is other
            and changed.unique_id == "000000002"
            and CONF_HOST not in changed.data
        ):
            saved.append(other.entry_id)
            hass.config_entries.async_update_entry(
                other,
                data={**other.data, CONF_HOST: "chosen-during-binding.example"},
            )

    return async_dispatcher_connect(
        hass, config_entries.SIGNAL_CONFIG_ENTRY_CHANGED, on_entry_change
    )


async def _async_save_newer_manual_target(
    hass: HomeAssistant, host: str
) -> config_entries.ConfigFlowResult:
    """Reach the accepted manual-host updater through the real public flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await async_choose_manual_host(hass, result)
    with patch.object(
        izone_discovery,
        "async_discover_by_host",
        new=AsyncMock(
            return_value=ControllerEndpoint(uid="000000002", host="192.0.2.99")
        ),
    ):
        return await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: host}
        )


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_reconfigure_keeps_newer_manual_save_after_target_binds_during_probe(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    reconfigure_legacy_pair: tuple[
        MockConfigEntry, MockConfigEntry, dr.DeviceEntry, er.RegistryEntry
    ],
) -> None:
    """A newer public manual save wins when it binds the pending legacy target."""
    original, target, device, zone = reconfigure_legacy_pair
    devices_before = {entry.id: entry for entry in device_registry.devices}

    async def save_newer_target() -> None:
        result = await _async_save_newer_manual_target(hass, "newer-target.example")
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "host_updated"
        assert target.unique_id == "000000002"
        assert target.data == {"retained": True, CONF_HOST: "newer-target.example"}

    with (
        patch.object(hass.config_entries, "async_remove") as remove,
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await _async_reconfigure_with_pending_action(
            hass, target, save_newer_target, "older-target.example"
        )
        await hass.async_block_till_done()
    assert target.data == {"retained": True, CONF_HOST: "newer-target.example"}
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert target.unique_id == "000000002"
    assert target.options == {"retained_option": True}
    assert target.disabled_by is ConfigEntryDisabler.USER
    assert target.state is ConfigEntryState.NOT_LOADED
    assert original.data == {CONF_HOST: "192.0.2.1", "original": True}
    assert {entry.id: entry for entry in device_registry.devices} == devices_before
    assert entity_registry.async_get(zone.entity_id) == zone
    assert zone.device_id == device.id
    remove.assert_not_called()
    reload.assert_not_called()
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_reconfigure_keeps_confirmed_address_on_restored_legacy_target(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    reconfigure_legacy_pair: tuple[
        MockConfigEntry, MockConfigEntry, dr.DeviceEntry, er.RegistryEntry
    ],
) -> None:
    """A restored identity fixture preserves a pending public confirmation before binding."""
    original, target, device, zone = reconfigure_legacy_pair
    hass.config_entries.async_update_entry(target, unique_id="000000002")
    confirmation = await _async_save_newer_manual_target(hass, "newer-target.example")
    assert confirmation["type"] is FlowResultType.FORM
    assert confirmation["step_id"] == "confirm_update_host"
    devices_before = {entry.id: entry for entry in device_registry.devices}

    async def restore_identity_and_confirm() -> None:
        hass.config_entries.async_update_entry(target, unique_id=DOMAIN)
        saved = await hass.config_entries.flow.async_configure(
            confirmation["flow_id"], {}
        )
        assert saved["type"] is FlowResultType.ABORT
        assert saved["reason"] == "host_updated"
        assert target.unique_id == DOMAIN
        assert target.data == {"retained": True, CONF_HOST: "newer-target.example"}

    with (
        patch.object(hass.config_entries, "async_remove") as remove,
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await _async_reconfigure_with_pending_action(
            hass, target, restore_identity_and_confirm, "older-target.example"
        )
        await hass.async_block_till_done()
    assert target.data == {"retained": True, CONF_HOST: "newer-target.example"}
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert target.unique_id == DOMAIN
    assert target.title == "Other AC"
    assert target.options == {"retained_option": True}
    assert target.disabled_by is ConfigEntryDisabler.USER
    assert target.state is ConfigEntryState.NOT_LOADED
    assert original.data == {CONF_HOST: "192.0.2.1", "original": True}
    assert {entry.id: entry for entry in device_registry.devices} == devices_before
    assert entity_registry.async_get(zone.entity_id) == zone
    assert zone.device_id == device.id
    remove.assert_not_called()
    reload.assert_not_called()
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_reconfigure_keeps_companion_confirmed_address_on_restored_legacy_owner(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    reconfigure_legacy_pair: tuple[
        MockConfigEntry, MockConfigEntry, dr.DeviceEntry, er.RegistryEntry
    ],
) -> None:
    """A restored companion identity keeps its newer public confirmation without binding."""
    original, companion, device, zone = reconfigure_legacy_pair
    hass.config_entries.async_update_entry(companion, unique_id="000000002")
    confirmation = await _async_save_newer_manual_target(
        hass, "newer-companion.example"
    )
    assert confirmation["type"] is FlowResultType.FORM
    assert confirmation["step_id"] == "confirm_update_host"
    devices_before = {entry.id: entry for entry in device_registry.devices}

    async def restore_companion_and_confirm() -> None:
        hass.config_entries.async_update_entry(companion, unique_id=DOMAIN)
        saved = await hass.config_entries.flow.async_configure(
            confirmation["flow_id"], {}
        )
        assert saved["type"] is FlowResultType.ABORT
        assert saved["reason"] == "host_updated"
        assert companion.unique_id == DOMAIN
        assert companion.data == {
            "retained": True,
            CONF_HOST: "newer-companion.example",
        }

    with (
        patch.object(hass.config_entries, "async_remove") as remove,
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await _async_reconfigure_with_pending_action(
            hass, original, restore_companion_and_confirm, "older-companion.example"
        )
        assert companion.data == {
            "retained": True,
            CONF_HOST: "newer-companion.example",
        }
        assert companion.unique_id == DOMAIN
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reconfigure"
        assert result["errors"] == {"base": "wrong_controller_configured"}
        assert result["description_placeholders"] == {
            "controller_uid": "000000001",
            "host": "older-companion.example",
            "found_uid": "000000002",
        }
        with patch.object(
            izone_discovery,
            "async_discover_by_host",
            new=AsyncMock(
                return_value=ControllerEndpoint(uid="000000001", host="192.0.2.3")
            ),
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_HOST: "correct-original.example"}
            )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert companion.data == {"retained": True, CONF_HOST: "newer-companion.example"}
    assert companion.unique_id == DOMAIN
    assert companion.title == "Other AC"
    assert companion.options == {"retained_option": True}
    assert companion.disabled_by is ConfigEntryDisabler.USER
    assert companion.state is ConfigEntryState.NOT_LOADED
    assert original.data == {CONF_HOST: "correct-original.example", "original": True}
    assert {entry.id: entry for entry in device_registry.devices} == devices_before
    assert entity_registry.async_get(zone.entity_id) == zone
    assert zone.device_id == device.id
    remove.assert_not_called()
    reload.assert_not_called()
    assert DOMAIN not in hass.config.components


async def _make_restored_companion_ambiguous(
    _hass: HomeAssistant, device_registry: dr.DeviceRegistry, companion: MockConfigEntry
) -> list[MockConfigEntry]:
    """Add a distinct second controller claim through the real registry API."""
    device_registry.async_get_or_create(
        config_entry_id=companion.entry_id, identifiers={(DOMAIN, "000000003")}
    )
    return []


async def _ignore_restored_companion_uid(
    hass: HomeAssistant,
    _device_registry: dr.DeviceRegistry,
    _companion: MockConfigEntry,
) -> list[MockConfigEntry]:
    """Keep an explicitly ignored controller separate from restored legacy history."""
    ignored = MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_IGNORE,
        unique_id="000000002",
        data={},
    )
    ignored.add_to_hass(hass)
    return [ignored]


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
@pytest.mark.parametrize(
    ("restore_ownership", "expected_uids"),
    [
        pytest.param(
            _make_restored_companion_ambiguous,
            {"000000002", "000000003"},
            id="ambiguous-companion-still-blocks",
        ),
        pytest.param(
            _ignore_restored_companion_uid,
            {"000000002"},
            id="ignored-companion-still-blocks",
        ),
    ],
)
async def test_reconfigure_explicit_companion_save_keeps_unresolved_ownership_policy(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    reconfigure_legacy_pair: tuple[
        MockConfigEntry, MockConfigEntry, dr.DeviceEntry, er.RegistryEntry
    ],
    restore_ownership: Callable[
        [HomeAssistant, dr.DeviceRegistry, MockConfigEntry],
        Awaitable[list[MockConfigEntry]],
    ],
    expected_uids: set[str],
) -> None:
    """New companion preservation never treats ambiguous or ignored history as configured."""
    original, companion, device, zone = reconfigure_legacy_pair
    hass.config_entries.async_update_entry(companion, unique_id="000000002")
    confirmation = await _async_save_newer_manual_target(
        hass, "newer-companion.example"
    )
    assert confirmation["type"] is FlowResultType.FORM
    extra_entries = []

    async def restore_conflict_and_confirm() -> None:
        hass.config_entries.async_update_entry(companion, unique_id=DOMAIN)
        extra_entries.extend(await restore_ownership(hass, device_registry, companion))
        saved = await hass.config_entries.flow.async_configure(
            confirmation["flow_id"], {}
        )
        assert saved["type"] is FlowResultType.ABORT
        assert saved["reason"] == "host_updated"

    with (
        patch.object(hass.config_entries, "async_remove") as remove,
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await _async_reconfigure_with_pending_action(
            hass, original, restore_conflict_and_confirm, "older-companion.example"
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "legacy_entry_conflict"
    assert result["description_placeholders"] == {
        "entry_title": "Other AC",
        "controller_uid": "000000002",
    }
    assert companion.unique_id == DOMAIN
    assert companion.data == {"retained": True, CONF_HOST: "newer-companion.example"}
    assert companion.options == {"retained_option": True}
    assert companion.disabled_by is ConfigEntryDisabler.USER
    assert {
        uid
        for entry in dr.async_entries_for_config_entry(
            device_registry, companion.entry_id
        )
        for domain, uid in entry.identifiers
        if domain == DOMAIN
    } == expected_uids
    assert {entry.entry_id for entry in hass.config_entries.async_entries(DOMAIN)} == {
        original.entry_id,
        companion.entry_id,
        *(entry.entry_id for entry in extra_entries),
    }
    assert all(
        entry.source == config_entries.SOURCE_IGNORE
        and entry.unique_id == "000000002"
        and entry.data == {}
        for entry in extra_entries
    )
    assert original.data == {CONF_HOST: "192.0.2.1", "original": True}
    assert entity_registry.async_get(zone.entity_id) == zone
    assert zone.device_id == device.id
    remove.assert_not_called()
    reload.assert_not_called()
    assert DOMAIN not in hass.config.components


@pytest.mark.usefixtures("mock_create_discovery", "mock_controller")
async def test_reconfigure_target_keeps_host_replaced_by_binding_core_subscriber(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    reconfigure_legacy_pair: tuple[
        MockConfigEntry, MockConfigEntry, dr.DeviceEntry, er.RegistryEntry
    ],
) -> None:
    """The same-entry shortcut keeps a real synchronous post-binding host replacement."""
    original, target, device, zone = reconfigure_legacy_pair
    devices_before = {entry.id: entry for entry in device_registry.devices}
    saved = []

    async def leave_target_legacy() -> None:
        assert target.unique_id == DOMAIN

    unsubscribe = _subscribe_explicit_address_during_binding(hass, target, saved)
    try:
        with (
            patch.object(hass.config_entries, "async_remove") as remove,
            patch.object(hass.config_entries, "async_schedule_reload") as reload,
        ):
            result = await _async_reconfigure_with_pending_action(
                hass, target, leave_target_legacy, "older-target.example"
            )
            await hass.async_block_till_done()
    finally:
        unsubscribe()
    assert target.data == {"retained": True, CONF_HOST: "chosen-during-binding.example"}
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert saved == [target.entry_id]
    assert target.unique_id == "000000002"
    assert target.options == {"retained_option": True}
    assert target.disabled_by is ConfigEntryDisabler.USER
    assert target.state is ConfigEntryState.NOT_LOADED
    assert original.data == {CONF_HOST: "192.0.2.1", "original": True}
    assert {entry.id: entry for entry in device_registry.devices} == devices_before
    assert entity_registry.async_get(zone.entity_id) == zone
    assert zone.device_id == device.id
    remove.assert_not_called()
    reload.assert_not_called()
    assert DOMAIN not in hass.config.components
