"""Test the repairs websocket API."""

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from http import HTTPStatus
from typing import Any
from unittest.mock import ANY, AsyncMock, Mock

import orjson
import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    MockUser,
    async_capture_events,
    mock_config_flow,
    mock_integration,
    mock_platform,
)
from pytest_homeassistant.typing import (
    ClientSessionGenerator,
    MockHAClientWebSocket,
    WebSocketGenerator,
)

from homeassistant import data_entry_flow
from homeassistant.components.repairs import (
    FlowType,
    RepairsFlow,
    RepairsFlowResult,
    repairs_flow_manager,
)
from homeassistant.components.repairs.const import DOMAIN
from homeassistant.config_entries import (
    ConfigEntryDisabler,
    ConfigEntryState,
    ConfigFlow,
)
from homeassistant.const import __version__ as ha_version
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

DEFAULT_ISSUES = [
    {
        "breaks_in_ha_version": "2022.9",
        "domain": "fake_integration",
        "issue_id": "issue_1",
        "is_fixable": True,
        "learn_more_url": "https://theuselessweb.com",
        "severity": "error",
        "translation_key": "abc_123",
        "translation_placeholders": {"abc": "123"},
    }
]


async def create_issues(
    hass: HomeAssistant,
    ws_client: MockHAClientWebSocket,
    issues: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Create issues."""

    def api_issue(issue):
        excluded_keys = ("data",)
        return dict(
            {key: issue[key] for key in issue if key not in excluded_keys},
            created=ANY,
            dismissed_version=None,
            ignored=False,
            issue_domain=None,
        )

    if issues is None:
        issues = DEFAULT_ISSUES

    for issue in issues:
        ir.async_create_issue(
            hass,
            issue["domain"],
            issue["issue_id"],
            breaks_in_ha_version=issue["breaks_in_ha_version"],
            data=issue.get("data"),
            is_fixable=issue["is_fixable"],
            is_persistent=False,
            learn_more_url=issue["learn_more_url"],
            severity=issue["severity"],
            translation_key=issue["translation_key"],
            translation_placeholders=issue["translation_placeholders"],
        )

    await ws_client.send_json({"id": 1, "type": "repairs/list_issues"})
    msg = await ws_client.receive_json()

    assert msg["success"]
    assert msg["result"] == {"issues": [api_issue(issue) for issue in issues]}

    return issues


EXPECTED_DATA = {
    "issue_1": None,
    "issue_2": {"blah": "bleh"},
    "abort_issue1": None,
    "issue_3": None,
    "invalid_flow": None,
    "unknown_entry": None,
    "unknown_entry_via_form": None,
    "repairs_flow_issue": ANY,
}


class MockFixFlow(RepairsFlow):
    """Handler for an issue fixing flow."""

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of a fix flow."""

        assert self.issue_id in EXPECTED_DATA
        assert self.data == EXPECTED_DATA[self.issue_id]

        return await self.async_step_custom_step()

    async def async_step_custom_step(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle a custom_step step of a fix flow."""
        if user_input is not None:
            return self.async_create_entry(data={})

        return self.async_show_form(
            step_id="custom_step", data_schema=probatio.Schema({})
        )


class MockFixFlowAbort(RepairsFlow):
    """Handler for an issue fixing flow that aborts."""

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of a fix flow."""
        return self.async_abort(reason="not_given")


class MockFixFlowNextFlowRepairsFlow(RepairsFlow):
    """Mock RepairsFlow for testing repairs flow that continue in other repairs flows."""

    _step_confirm_call_count = 0

    async def async_step_init(
        self, user_input: dict[str, Any] | None
    ) -> RepairsFlowResult:
        """Start a flow."""
        return await self.async_step_confirm(None)

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None
    ) -> RepairsFlowResult:
        """Complete the mock repairs flow."""
        if user_input is not None or self._step_confirm_call_count > 0:
            if self.data is None or "continue_in_same_flow" not in self.data:
                repairs = repairs_flow_manager(self.hass)
                next_flow = await repairs.async_init(
                    "fake_integration", context={"issue_id": "issue_1"}
                )
                if self.data is not None and "remove_issue" in self.data:
                    ir.async_delete_issue(self.hass, "fake_integration", "issue_1")
            else:
                next_flow = {"flow_id": self.flow_id}
            return self.async_abort(
                reason="next_flow",
                next_flow=(FlowType.REPAIRS_FLOW, next_flow["flow_id"]),
            )
        self._step_confirm_call_count += 1  # Allow a GET to run block above
        return self.async_show_form(
            step_id="confirm",
            data_schema=probatio.Schema({}),
        )


@pytest.fixture(autouse=True)
async def mock_repairs_integration(hass: HomeAssistant) -> None:
    """Mock a repairs integration."""
    hass.config.components.add("fake_integration")

    def async_create_fix_flow(
        hass: HomeAssistant,
        issue_id: str,
        data: dict[str, str | int | float | None] | None,
    ) -> RepairsFlow:
        assert issue_id in EXPECTED_DATA
        assert data == EXPECTED_DATA[issue_id]

        if issue_id == "abort_issue1":
            return MockFixFlowAbort()
        if issue_id in (
            "issue_3",
            "invalid_flow",
            "unknown_entry",
            "unknown_entry_via_form",
        ):
            return MockFixFlowNextFlow()
        if issue_id in ("repairs_flow_issue"):
            return MockFixFlowNextFlowRepairsFlow()
        return MockFixFlow()

    mock_platform(
        hass,
        "fake_integration.repairs",
        Mock(async_create_fix_flow=AsyncMock(wraps=async_create_fix_flow)),
    )
    mock_platform(
        hass,
        "integration_without_repairs.repairs",
        Mock(spec=[]),
    )


@pytest.mark.parametrize("ignore_translations_for_mock_domains", ["fake_integration"])
async def test_dismiss_issue(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test we can dismiss an issue."""
    assert await async_setup_component(hass, DOMAIN, {})

    client = await hass_ws_client(hass)

    issues = await create_issues(hass, client)

    await client.send_json(
        {
            "id": 2,
            "type": "repairs/ignore_issue",
            "domain": "fake_integration",
            "issue_id": "no_such_issue",
            "ignore": True,
        }
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"] == {
        "code": "unknown_issue",
        "message": "Issue 'no_such_issue' not found",
    }

    await client.send_json(
        {
            "id": 3,
            "type": "repairs/ignore_issue",
            "domain": "fake_integration",
            "issue_id": "issue_1",
            "ignore": True,
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] is None

    await client.send_json({"id": 4, "type": "repairs/list_issues"})
    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == {
        "issues": [
            dict(
                issue,
                created=ANY,
                dismissed_version=ha_version,
                ignored=True,
                issue_domain=None,
            )
            for issue in issues
        ]
    }

    await client.send_json(
        {
            "id": 5,
            "type": "repairs/ignore_issue",
            "domain": "fake_integration",
            "issue_id": "issue_1",
            "ignore": False,
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] is None

    await client.send_json({"id": 6, "type": "repairs/list_issues"})
    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == {
        "issues": [
            dict(
                issue,
                created=ANY,
                dismissed_version=None,
                ignored=False,
                issue_domain=None,
            )
            for issue in issues
        ]
    }


@pytest.mark.parametrize("ignore_translations_for_mock_domains", ["fake_integration"])
async def test_fix_non_existing_issue(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test trying to fix an issue that doesn't exist."""
    assert await async_setup_component(hass, "http", {})
    assert await async_setup_component(hass, DOMAIN, {})

    ws_client = await hass_ws_client(hass)
    client = await hass_client()

    issues = await create_issues(hass, ws_client)

    url = "/api/repairs/issues/fix"
    resp = await client.post(
        url, json={"handler": "no_such_integration", "issue_id": "no_such_issue"}
    )

    assert resp.status != HTTPStatus.OK

    url = "/api/repairs/issues/fix"
    resp = await client.post(
        url, json={"handler": "fake_integration", "issue_id": "no_such_issue"}
    )

    assert resp.status != HTTPStatus.OK

    await ws_client.send_json({"id": 3, "type": "repairs/list_issues"})
    msg = await ws_client.receive_json()

    assert msg["success"]
    assert msg["result"] == {
        "issues": [
            dict(
                issue,
                created=ANY,
                dismissed_version=None,
                ignored=False,
                issue_domain=None,
            )
            for issue in issues
        ]
    }


@pytest.mark.parametrize(
    (
        "domain",
        "step",
        "description_placeholders",
        "ignore_translations_for_mock_domains",
    ),
    [
        ("fake_integration", "custom_step", None, ["fake_integration"]),
        (
            "fake_integration_default_handler",
            "confirm",
            {"abc": "123"},
            ["fake_integration_default_handler"],
        ),
    ],
)
async def test_fix_issue(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    domain,
    step,
    description_placeholders,
) -> None:
    """Test we can fix an issue."""
    assert await async_setup_component(hass, "http", {})
    assert await async_setup_component(hass, DOMAIN, {})

    ws_client = await hass_ws_client(hass)
    client = await hass_client()

    issues = [
        {
            **DEFAULT_ISSUES[0],
            "data": {"blah": "bleh"},
            "domain": domain,
            "issue_id": "issue_2",
        }
    ]
    await create_issues(hass, ws_client, issues=issues)

    url = "/api/repairs/issues/fix"
    resp = await client.post(url, json={"handler": domain, "issue_id": "issue_2"})

    assert resp.status == HTTPStatus.OK
    data = await resp.json()

    flow_id = data["flow_id"]
    assert data == {
        "data_schema": [],
        "description_placeholders": description_placeholders,
        "errors": None,
        "flow_id": ANY,
        "handler": domain,
        "last_step": None,
        "preview": None,
        "step_id": step,
        "type": "form",
    }

    url = f"/api/repairs/issues/fix/{flow_id}"
    # Test we can get the status of the flow
    resp2 = await client.get(url)

    assert resp2.status == HTTPStatus.OK
    data2 = await resp2.json()

    assert data == data2

    resp = await client.post(url)

    assert resp.status == HTTPStatus.OK
    data = await resp.json()

    flow_id = data["flow_id"]
    assert data == {
        "description": None,
        "description_placeholders": None,
        "flow_id": flow_id,
        "handler": domain,
        "type": "create_entry",
    }

    await ws_client.send_json({"id": 4, "type": "repairs/list_issues"})
    msg = await ws_client.receive_json()

    assert msg["success"]
    assert msg["result"] == {"issues": []}


@contextmanager
def mock_core_config_flow() -> Generator[None]:
    """Mock a config flow."""

    class CompConfigFlow(ConfigFlow):
        """Config flow with options and subentries flow."""

        async def async_step_user(self, user_input=None):
            return self.async_show_form(step_id="user")

        async def async_step_reconfigure(self, user_input=None):
            return self.async_show_form(step_id="reconfigure")

    with mock_config_flow("comp", CompConfigFlow):
        yield


class MockFixFlowNextFlow(RepairsFlow):
    """Mock flow fix supporting `next_flow`."""

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of a fix flow."""

        assert self.issue_id in EXPECTED_DATA

        mock_integration(self.hass, MockModule("comp"))
        mock_platform(self.hass, "comp.config_flow", None)

        entries = self.hass.config_entries.async_entries("comp")
        assert len(entries) == 1
        mock_entry: MockConfigEntry = entries[0]
        if self.issue_id == "unknown_entry_via_form":
            return await self.async_step_user()

        with mock_core_config_flow():
            flow_type: str = FlowType.CONFIG_FLOW
            match self.issue_id:
                case "issue_3":
                    next_flow = await mock_entry.start_reconfigure_flow(self.hass)
                case "invalid_flow":
                    flow_type = "fake_flow_type"
                    next_flow = {"flow_id": "fake_flow_id"}
                case "unknown_entry":
                    next_flow = await mock_entry.start_reconfigure_flow(self.hass)
                    # Remove the entry to trigger UnknownEntry error.
                    await self.hass.config_entries.async_remove(mock_entry.entry_id)
            return self.async_create_entry(
                data={},
                next_flow=(
                    flow_type,
                    next_flow["flow_id"],
                ),
            )

    async def async_step_user(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle an UnknownEntry error via a form.

        Test RepairsFlowResourceView.post error handling.
        """
        if user_input:
            entries = self.hass.config_entries.async_entries("comp")
            mock_entry: MockConfigEntry = entries[0]
            next_flow = await mock_entry.start_reconfigure_flow(self.hass)
            await self.hass.config_entries.async_remove(mock_entry.entry_id)
            return self.async_create_entry(
                data={}, next_flow=(FlowType.CONFIG_FLOW, next_flow["flow_id"])
            )
        return self.async_show_form(step_id="user")


@pytest.mark.parametrize("ignore_translations_for_mock_domains", ["fake_integration"])
async def test_fix_issue_next_flow(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test next_flow RepairFlows."""
    assert await async_setup_component(hass, "http", {})
    assert await async_setup_component(hass, DOMAIN, {})

    ws_client = await hass_ws_client(hass)
    client = await hass_client()

    issues = [{**DEFAULT_ISSUES[0], "issue_id": "issue_3"}]
    await create_issues(hass, ws_client, issues=issues)

    mock_entry = MockConfigEntry(
        domain="comp",
        data={},
    )
    mock_entry.add_to_hass(hass)

    url = "/api/repairs/issues/fix"

    resp = await client.post(
        url, json={"handler": "fake_integration", "issue_id": "issue_3"}
    )

    assert resp.status == HTTPStatus.OK, (
        f"Error: {resp.status} cause {await resp.text()}"
    )

    data = await resp.json()

    _, next_flow_id = data["next_flow"]

    assert data == {
        "description_placeholders": None,
        "flow_id": ANY,
        "handler": "fake_integration",
        "description": None,
        "type": data_entry_flow.FlowResultType.CREATE_ENTRY,
        "next_flow": [
            FlowType.CONFIG_FLOW,
            next_flow_id,
        ],
        "result": orjson.loads(orjson.dumps(mock_entry.as_json_fragment)),
    }


@pytest.mark.parametrize("ignore_translations_for_mock_domains", ["fake_integration"])
async def test_fix_issue_next_flow_errors(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test next_flow as config flows."""
    assert await async_setup_component(hass, "http", {})
    assert await async_setup_component(hass, DOMAIN, {})

    ws_client = await hass_ws_client(hass)
    client = await hass_client()

    issues = [
        {
            **DEFAULT_ISSUES[0],
            "issue_id": "invalid_flow",
        },
        {
            **DEFAULT_ISSUES[0],
            "issue_id": "unknown_entry",
        },
        {
            **DEFAULT_ISSUES[0],
            "issue_id": "unknown_entry_via_form",
        },
    ]
    await create_issues(hass, ws_client, issues=issues)
    mock_entry = MockConfigEntry(
        domain="comp",
        data={},
    )
    mock_entry.add_to_hass(hass)

    url = "/api/repairs/issues/fix"

    resp = await client.post(
        url, json={"handler": "fake_integration", "issue_id": "invalid_flow"}
    )

    assert resp.status == HTTPStatus.NOT_FOUND
    data = await resp.json()
    assert "Invalid next_flow FlowType" in data["message"]

    resp = await client.post(
        url, json={"handler": "fake_integration", "issue_id": "unknown_entry"}
    )
    assert resp.status == HTTPStatus.BAD_REQUEST
    data = await resp.json()
    assert "not found in next_flow" in data["message"]

    # Re add removed mock entry
    mock_entry = MockConfigEntry(
        domain="comp",
        data={},
    )
    mock_entry.add_to_hass(hass)
    resp = await client.post(
        url, json={"handler": "fake_integration", "issue_id": "unknown_entry_via_form"}
    )
    assert resp.status == HTTPStatus.OK
    data = await resp.json()
    assert data["type"] == "form"
    resp = await client.post(f"{url}/{data['flow_id']}", json={"submit": "True"})
    assert resp.status == HTTPStatus.BAD_REQUEST
    data = await resp.json()
    assert "not found in next_flow" in data["message"]


@pytest.mark.parametrize(
    ("ignore_translations_for_mock_domains"),
    [
        ["fake_integration"],
    ],
)
async def test_fix_issue_next_flow_repair_flow(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test that that a repair flow can continue in another repairs flow.

    This also tests serialization of the `IssueEntry`.
    """

    assert await async_setup_component(hass, "http", {})
    assert await async_setup_component(hass, DOMAIN, {})

    client = await hass_client()

    ir.async_create_issue(
        hass,
        issue_id="repairs_flow_issue",
        domain="fake_integration",
        is_fixable=True,
        severity="error",
        translation_key="fake_key",
    )

    ir.async_create_issue(hass, **DEFAULT_ISSUES[0])
    issue = issue_registry.async_get_issue("fake_integration", "issue_1")
    assert issue
    url = "/api/repairs/issues/fix"

    async with client.post(
        url, json={"handler": "fake_integration", "issue_id": "repairs_flow_issue"}
    ) as resp:
        assert resp.ok
        data = await resp.json()
    assert data["type"] == data_entry_flow.FlowResultType.FORM
    async with client.post(f"{url}/{data['flow_id']}", json={}) as resp:
        assert resp.ok
        data = await resp.json()
    assert data["result"] == {
        "breaks_in_ha_version": issue.breaks_in_ha_version,
        "created": ANY,
        "dismissed_version": issue.dismissed_version,
        "ignored": issue.dismissed_version is not None,
        "domain": issue.domain,
        "is_fixable": issue.is_fixable,
        "issue_domain": issue.issue_domain,
        "issue_id": issue.issue_id,
        "learn_more_url": issue.learn_more_url,
        "severity": issue.severity,
        "translation_key": issue.translation_key,
        "translation_placeholders": issue.translation_placeholders,
    }
    assert data["type"] == data_entry_flow.FlowResultType.ABORT
    assert data["reason"] == "next_flow"
    flow_mgr = repairs_flow_manager(hass)
    flows = flow_mgr.async_progress_by_handler(
        handler="fake_integration", match_context={"issue_id": "issue_1"}
    )
    assert len(flows) == 1
    assert data["next_flow"] == [FlowType.REPAIRS_FLOW.value, flows[0]["flow_id"]]
    assert (
        issue_registry.async_get_issue("fake_integration", "repairs_flow_issue")
        is not None
    )


@pytest.mark.parametrize(
    ("ignore_translations_for_mock_domains"),
    [
        ["fake_integration"],
    ],
)
async def test_fix_issue_next_flow_issue_removed(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test that flow resource view handles errors with `next_flow`.

    This tests error handling when the issue behind the continuing
    flow is deleted.
    """

    assert await async_setup_component(hass, "http", {})
    assert await async_setup_component(hass, DOMAIN, {})

    client = await hass_client()

    repairs_issue = {
        "issue_id": "repairs_flow_issue",
        "domain": "fake_integration",
        "is_fixable": True,
        "severity": ir.IssueSeverity.ERROR,
        "translation_key": "fake_key",
        "data": {"remove_issue": True},
    }

    ir.async_create_issue(hass, **repairs_issue)
    ir.async_create_issue(hass, **DEFAULT_ISSUES[0])

    url = "/api/repairs/issues/fix"
    async with client.post(
        url,
        json={"handler": "fake_integration", "issue_id": "repairs_flow_issue"},
    ) as resp:
        assert resp.ok
        data = await resp.json()
    assert data["type"] == data_entry_flow.FlowResultType.FORM
    flow_id = data["flow_id"]
    async with client.post(f"{url}/{flow_id}", json={}) as resp:
        assert resp.status == HTTPStatus.BAD_REQUEST
        data = await resp.json()
    assert data["message"] == "issue issue_1 does not exist"
    flow_mgr = repairs_flow_manager(hass)
    assert len(flow_mgr.async_progress_by_handler("fake_integration")) == 1
    # recreate issue and test via get
    ir.async_create_issue(hass, **DEFAULT_ISSUES[0])
    async with client.get(f"{url}/{flow_id}") as resp:
        assert resp.status == HTTPStatus.BAD_REQUEST
        data = await resp.json()
    assert data["message"] == "issue issue_1 does not exist"


async def test_fix_issue_unauth(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, hass_admin_user: MockUser
) -> None:
    """Test we can't query the result if not authorized."""
    assert await async_setup_component(hass, "http", {})
    assert await async_setup_component(hass, DOMAIN, {})

    hass_admin_user.groups = []

    client = await hass_client()

    url = "/api/repairs/issues/fix"
    resp = await client.post(
        url, json={"handler": "fake_integration", "issue_id": "issue_1"}
    )

    assert resp.status == HTTPStatus.UNAUTHORIZED


@pytest.mark.parametrize("ignore_translations_for_mock_domains", ["fake_integration"])
async def test_get_progress_unauth(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
) -> None:
    """Test we can't fix an issue if not authorized."""
    assert await async_setup_component(hass, "http", {})
    assert await async_setup_component(hass, DOMAIN, {})

    ws_client = await hass_ws_client(hass)
    client = await hass_client()

    await create_issues(hass, ws_client)

    url = "/api/repairs/issues/fix"
    resp = await client.post(
        url, json={"handler": "fake_integration", "issue_id": "issue_1"}
    )
    assert resp.status == HTTPStatus.OK
    data = await resp.json()
    flow_id = data["flow_id"]

    hass_admin_user.groups = []

    url = f"/api/repairs/issues/fix/{flow_id}"
    # Test we can't get the status of the flow
    resp = await client.get(url)
    assert resp.status == HTTPStatus.UNAUTHORIZED


@pytest.mark.parametrize("ignore_translations_for_mock_domains", ["fake_integration"])
async def test_step_unauth(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
) -> None:
    """Test we can't fix an issue if not authorized."""
    assert await async_setup_component(hass, "http", {})
    assert await async_setup_component(hass, DOMAIN, {})

    ws_client = await hass_ws_client(hass)
    client = await hass_client()

    await create_issues(hass, ws_client)

    url = "/api/repairs/issues/fix"
    resp = await client.post(
        url, json={"handler": "fake_integration", "issue_id": "issue_1"}
    )
    assert resp.status == HTTPStatus.OK
    data = await resp.json()
    flow_id = data["flow_id"]

    hass_admin_user.groups = []

    url = f"/api/repairs/issues/fix/{flow_id}"
    # Test we can't get the status of the flow
    resp = await client.post(url)
    assert resp.status == HTTPStatus.UNAUTHORIZED


@pytest.mark.parametrize("ignore_translations_for_mock_domains", ["test"])
@pytest.mark.freeze_time("2022-07-19 07:53:05")
async def test_list_issues(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test we can list issues."""

    # Add an inactive issue, this should not be exposed in the list
    hass_storage[ir.STORAGE_KEY] = {
        "version": ir.STORAGE_VERSION_MAJOR,
        "data": {
            "issues": [
                {
                    "created": "2022-07-19T09:41:13.746514+00:00",
                    "dismissed_version": None,
                    "domain": "test",
                    "is_persistent": False,
                    "issue_id": "issue_3_inactive",
                    "issue_domain": None,
                },
            ]
        },
    }

    assert await async_setup_component(hass, DOMAIN, {})

    client = await hass_ws_client(hass)

    await client.send_json({"id": 1, "type": "repairs/list_issues"})
    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == {"issues": []}

    issues = [
        {
            "breaks_in_ha_version": "2022.9",
            "domain": "test",
            "is_fixable": True,
            "issue_id": "issue_1",
            "issue_domain": None,
            "learn_more_url": "https://theuselessweb.com",
            "severity": "error",
            "translation_key": "abc_123",
            "translation_placeholders": {"abc": "123"},
        },
        {
            "breaks_in_ha_version": "2022.8",
            "domain": "test",
            "is_fixable": False,
            "issue_id": "issue_2",
            "issue_domain": None,
            "learn_more_url": "https://theuselessweb.com/abc",
            "severity": "other",
            "translation_key": "even_worse",
            "translation_placeholders": {"def": "456"},
        },
    ]

    for issue in issues:
        ir.async_create_issue(
            hass,
            issue["domain"],
            issue["issue_id"],
            breaks_in_ha_version=issue["breaks_in_ha_version"],
            is_fixable=issue["is_fixable"],
            is_persistent=False,
            learn_more_url=issue["learn_more_url"],
            severity=issue["severity"],
            translation_key=issue["translation_key"],
            translation_placeholders=issue["translation_placeholders"],
        )

    await client.send_json({"id": 2, "type": "repairs/list_issues"})
    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == {
        "issues": [
            dict(
                issue,
                created="2022-07-19T07:53:05+00:00",
                dismissed_version=None,
                ignored=False,
            )
            for issue in issues
        ]
    }


async def _async_list_issue_ids(client: MockHAClientWebSocket) -> dict[str, bool]:
    """Return listed issue ids mapped to their ignored flag."""
    await client.send_json_auto_id({"type": "repairs/list_issues"})
    msg = await client.receive_json()
    assert msg["success"]
    return {issue["issue_id"]: issue["ignored"] for issue in msg["result"]["issues"]}


@pytest.fixture
def mock_test_config_flow() -> Iterator[None]:
    """Mock a config flow for the test domain."""
    with mock_config_flow("test", ConfigFlow):
        yield


@pytest.mark.parametrize("ignore_translations_for_mock_domains", ["test"])
@pytest.mark.usefixtures("mock_test_config_flow")
async def test_list_issues_hides_disabled_config_entry_issues(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test issues of a disabled config entry are hidden until it's re-enabled."""
    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=AsyncMock(return_value=None),
            async_unload_entry=AsyncMock(return_value=None),
        ),
    )
    mock_platform(hass, "test.config_flow", None)
    hass.config.components.add("test")
    entry = MockConfigEntry(domain="test", state=ConfigEntryState.LOADED)
    entry.add_to_hass(hass)
    other_entry = MockConfigEntry(domain="test")
    other_entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})

    for issue_id, config_entry_id in (
        ("entry_issue", entry.entry_id),
        ("other_entry_issue", other_entry.entry_id),
        ("no_entry_issue", None),
    ):
        ir.async_create_issue(
            hass,
            "test",
            issue_id,
            config_entry_id=config_entry_id,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="abc_123",
        )
    ir.async_ignore_issue(hass, "test", "entry_issue", True)

    client = await hass_ws_client(hass)
    assert await _async_list_issue_ids(client) == {
        "entry_issue": True,
        "other_entry_issue": False,
        "no_entry_issue": False,
    }

    events = async_capture_events(hass, ir.EVENT_REPAIRS_ISSUE_REGISTRY_UPDATED)
    assert await hass.config_entries.async_set_disabled_by(
        entry.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()
    # Let the frontend refresh the issue list
    assert [event.data for event in events] == [
        {"action": "update", "domain": "test", "issue_id": "entry_issue"}
    ]

    assert await _async_list_issue_ids(client) == {
        "other_entry_issue": False,
        "no_entry_issue": False,
    }
    # Hidden issues are kept in the registry and can still be accessed directly
    assert issue_registry.async_get_issue("test", "entry_issue").dismissed_version == (
        ha_version
    )
    await client.send_json_auto_id(
        {"type": "repairs/get_issue_data", "domain": "test", "issue_id": "entry_issue"}
    )
    msg = await client.receive_json()
    assert msg["success"]

    events.clear()
    assert await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    await hass.async_block_till_done()
    assert [event.data for event in events] == [
        {"action": "update", "domain": "test", "issue_id": "entry_issue"}
    ]

    assert await _async_list_issue_ids(client) == {
        "entry_issue": True,
        "other_entry_issue": False,
        "no_entry_issue": False,
    }
    assert issue_registry.async_get_issue("test", "entry_issue").dismissed_version == (
        ha_version
    )


@pytest.mark.parametrize("ignore_translations_for_mock_domains", ["fake_integration"])
async def test_fix_issue_aborted(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test we can fix an issue."""
    assert await async_setup_component(hass, "http", {})
    assert await async_setup_component(hass, DOMAIN, {})

    ws_client = await hass_ws_client(hass)
    client = await hass_client()

    await create_issues(
        hass,
        ws_client,
        issues=[
            {
                **DEFAULT_ISSUES[0],
                "domain": "fake_integration",
                "issue_id": "abort_issue1",
            }
        ],
    )

    await ws_client.send_json({"id": 3, "type": "repairs/list_issues"})
    msg = await ws_client.receive_json()

    assert msg["success"]
    assert len(msg["result"]["issues"]) == 1

    first_issue = msg["result"]["issues"][0]

    assert first_issue["domain"] == "fake_integration"
    assert first_issue["issue_id"] == "abort_issue1"

    resp = await client.post(
        "/api/repairs/issues/fix",
        json={"handler": "fake_integration", "issue_id": "abort_issue1"},
    )

    assert resp.status == HTTPStatus.OK
    data = await resp.json()

    flow_id = data["flow_id"]
    assert data == {
        "type": "abort",
        "flow_id": flow_id,
        "handler": "fake_integration",
        "reason": "not_given",
        "description_placeholders": None,
    }

    await ws_client.send_json({"id": 4, "type": "repairs/list_issues"})
    msg = await ws_client.receive_json()

    assert msg["success"]
    assert len(msg["result"]["issues"]) == 1
    assert msg["result"]["issues"][0] == first_issue


@pytest.mark.parametrize("ignore_translations_for_mock_domains", ["test"])
@pytest.mark.freeze_time("2022-07-19 07:53:05")
async def test_get_issue_data(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test we can get issue data."""

    assert await async_setup_component(hass, DOMAIN, {})

    client = await hass_ws_client(hass)

    issues = [
        {
            "breaks_in_ha_version": "2022.9",
            "data": None,
            "domain": "test",
            "is_fixable": True,
            "issue_id": "issue_1",
            "issue_domain": None,
            "learn_more_url": "https://theuselessweb.com",
            "severity": "error",
            "translation_key": "abc_123",
            "translation_placeholders": {"abc": "123"},
        },
        {
            "breaks_in_ha_version": "2022.8",
            "data": {"key": "value"},
            "domain": "test",
            "is_fixable": False,
            "issue_id": "issue_2",
            "issue_domain": None,
            "learn_more_url": "https://theuselessweb.com/abc",
            "severity": "other",
            "translation_key": "even_worse",
            "translation_placeholders": {"def": "456"},
        },
    ]

    for issue in issues:
        ir.async_create_issue(
            hass,
            issue["domain"],
            issue["issue_id"],
            breaks_in_ha_version=issue["breaks_in_ha_version"],
            data=issue["data"],
            is_fixable=issue["is_fixable"],
            is_persistent=False,
            learn_more_url=issue["learn_more_url"],
            severity=issue["severity"],
            translation_key=issue["translation_key"],
            translation_placeholders=issue["translation_placeholders"],
        )

    await client.send_json_auto_id(
        {"type": "repairs/get_issue_data", "domain": "test", "issue_id": "issue_1"}
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {"issue_data": None}

    await client.send_json_auto_id(
        {"type": "repairs/get_issue_data", "domain": "test", "issue_id": "issue_2"}
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {"issue_data": {"key": "value"}}

    await client.send_json_auto_id(
        {"type": "repairs/get_issue_data", "domain": "test", "issue_id": "unknown"}
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"] == {
        "code": "unknown_issue",
        "message": "Issue 'unknown' not found",
    }


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(
            {"type": "repairs/get_issue_data", "domain": "test", "issue_id": "issue_1"},
            id="get_issue_data",
        ),
        pytest.param(
            {
                "type": "repairs/ignore_issue",
                "domain": "test",
                "issue_id": "issue_1",
                "ignore": True,
            },
            id="ignore_issue",
        ),
    ],
)
@pytest.mark.parametrize("ignore_translations_for_mock_domains", ["test"])
async def test_commands_require_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
    issue_registry: ir.IssueRegistry,
    command: dict[str, Any],
) -> None:
    """Test non-admin users can't read issue data or ignore issues."""
    assert await async_setup_component(hass, DOMAIN, {})
    ir.async_create_issue(
        hass,
        "test",
        "issue_1",
        data={"key": "value"},
        is_fixable=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key="abc_123",
    )

    client = await hass_ws_client(hass, hass_read_only_access_token)

    await client.send_json_auto_id(command)
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "unauthorized"

    issue = issue_registry.async_get_issue("test", "issue_1")
    assert issue is not None
    assert issue.dismissed_version is None


@pytest.mark.parametrize("ignore_translations_for_mock_domains", ["test"])
async def test_list_issues_non_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    """Test non-admin users can list issues, the frontend loads them for all users."""
    assert await async_setup_component(hass, DOMAIN, {})
    ir.async_create_issue(
        hass,
        "test",
        "issue_1",
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key="abc_123",
    )

    client = await hass_ws_client(hass, hass_read_only_access_token)

    await client.send_json_auto_id({"type": "repairs/list_issues"})
    msg = await client.receive_json()
    assert msg["success"]
    assert [issue["issue_id"] for issue in msg["result"]["issues"]] == ["issue_1"]
