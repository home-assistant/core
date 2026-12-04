"""Tests for the OpenWrt (ubus) config flow."""

from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.components.device_tracker.const import CONF_CONSIDER_HOME
from homeassistant.components.ubus.const import (
    CONF_DHCP_SOFTWARE,
    DOMAIN,
    HUB_TITLE,
    SUBENTRY_TYPE_ROUTER,
)
from homeassistant.config_entries import (
    SOURCE_IMPORT,
    SOURCE_USER,
    ConfigEntryDisabler,
    ConfigEntryState,
    ConfigSubentryData,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    STATE_HOME,
    STATE_NOT_HOME,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, UnknownHandler
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.translation import async_get_translations
from homeassistant.setup import async_setup_component

from .conftest import (
    MAC_PHONE,
    MOCK_CONFIG,
    MOCK_HOST,
    MOCK_HOST_B,
    MOCK_HOST_C,
    MOCK_HOST_CONFIG_B,
    MOCK_HOST_CONFIG_C,
    router_subentry_data,
)

USER_INPUT = {
    CONF_HOST: MOCK_HOST,
    CONF_USERNAME: "root",
    CONF_PASSWORD: "password",
    CONF_SSL: False,
    CONF_VERIFY_SSL: True,
}


async def test_user_flow_success(
    hass: HomeAssistant, mock_setup_entry: AsyncMock, mock_ubus: MagicMock
) -> None:
    """Test the user flow creates the hub entry with a first router subentry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == HUB_TITLE
    assert result["data"] == {}
    assert result["subentries"] == [router_subentry_data(MOCK_CONFIG)]


@pytest.mark.parametrize(
    ("ssl", "verify_ssl"),
    [
        pytest.param(False, False, id="http"),
        pytest.param(True, False, id="https"),
        pytest.param(True, True, id="https_verified"),
    ],
)
async def test_user_flow_ssl_options(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus: MagicMock,
    ssl: bool,
    verify_ssl: bool,
) -> None:
    """Test the user flow stores the selected SSL options on the subentry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={**USER_INPUT, CONF_SSL: ssl, CONF_VERIFY_SSL: verify_ssl},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentry_data = result["subentries"][0]["data"]
    assert subentry_data[CONF_SSL] is ssl
    assert subentry_data[CONF_VERIFY_SSL] is verify_ssl
    mock_ubus.assert_called_once_with(
        f"{'https' if ssl else 'http'}://{MOCK_HOST}/ubus",
        "root",
        "password",
        verify=verify_ssl,
    )


async def test_user_flow_cannot_connect(
    hass: HomeAssistant, mock_setup_entry: AsyncMock, mock_ubus: MagicMock
) -> None:
    """Test the user flow recovers after a connection error."""
    mock_ubus.return_value.connect.side_effect = ConnectionError("boom")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    mock_ubus.return_value.connect.side_effect = None
    mock_ubus.return_value.connect.return_value = "session-id"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    "connect",
    [
        pytest.param(
            {"side_effect": PermissionError("Access denied")}, id="access_denied"
        ),
        pytest.param({"side_effect": None, "return_value": None}, id="no_session"),
    ],
)
async def test_user_flow_invalid_auth(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus: MagicMock,
    connect: dict,
) -> None:
    """Test the user flow reports invalid credentials and then recovers."""
    mock_ubus.return_value.connect.configure_mock(**connect)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}

    mock_ubus.return_value.connect.configure_mock(
        side_effect=None, return_value="session-id"
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_second_entry_aborts(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a second entry flow is rejected: routers are added as subentries."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_flow_aborts_when_hub_created_during_validation(
    hass: HomeAssistant, mock_ubus: MagicMock
) -> None:
    """Test a user flow aborts when a concurrent flow creates the hub."""
    concurrent_hub = MockConfigEntry(domain=DOMAIN, data={}, title=HUB_TITLE)

    # The concurrent flow creates the hub while the validation's
    # connection is in flight, after the flow's entry checks.
    def connect_during_validation() -> str:
        concurrent_hub.add_to_hass(hass)
        return "session-id"

    mock_ubus.return_value.connect.side_effect = connect_during_validation

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert [entry.entry_id for entry in hass.config_entries.async_entries(DOMAIN)] == [
        concurrent_hub.entry_id
    ]


async def test_subentry_flow_adds_router(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the subentry user flow adds a router to the hub."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_TYPE_ROUTER),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: MOCK_HOST_B}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == MOCK_HOST_B
    assert result["data"] == MOCK_HOST_CONFIG_B
    assert {
        subentry.unique_id for subentry in mock_config_entry.subentries.values()
    } == {
        MOCK_HOST,
        MOCK_HOST_B,
    }


@pytest.mark.usefixtures("mock_ubus_by_host")
async def test_subentry_flow_refuses_data_host_on_legacy_entry(
    hass: HomeAssistant,
) -> None:
    """Test the legacy entry's router flow refuses its own data host.

    The capability is advertised unconditionally, as core caches it
    without an invalidation hook: hiding the flow while the entry still
    carries its router in entry.data would keep it hidden after setup
    converts that router into a subentry. The flow itself refuses the
    host the data still carries, which the conversion would claim.
    """
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG, title=MOCK_HOST)
    entry.add_to_hass(hass)
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_ROUTER),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM

    # The host the entry's data still carries is converted into a
    # subentry on setup, so adding it now would collide with it.
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "already_configured"}

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: MOCK_HOST_B}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == MOCK_HOST_B
    assert {subentry.unique_id for subentry in entry.subentries.values()} == {
        MOCK_HOST_B
    }


async def test_subentry_flow_unsupported_on_newer_schema(
    hass: HomeAssistant,
) -> None:
    """Test the router flow is refused for an entry on a newer schema.

    After a rollback, an empty-data version-3 hub still exposes the
    router flow otherwise, which can replace its subentry data with
    this release's version-2 fields.
    """
    entry = MockConfigEntry(domain=DOMAIN, data={}, title=HUB_TITLE, version=3)
    entry.add_to_hass(hass)
    with pytest.raises(UnknownHandler, match="does not support subentry 'router'"):
        await hass.config_entries.subentries.async_init(
            (entry.entry_id, SUBENTRY_TYPE_ROUTER),
            context={"source": SOURCE_USER},
        )


async def test_subentry_flow_existing_host_form_error(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test adding a host the hub already has is a form error, not a flow abort."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_TYPE_ROUTER),
        context={"source": SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "already_configured"}
    assert len(mock_config_entry.subentries) == 1
    # The duplicate-host form error must have a renderable translation.
    translations = await async_get_translations(
        hass, "en", "config_subentries", {DOMAIN}
    )
    assert translations.get(
        f"component.{DOMAIN}.config_subentries.router.error.already_configured"
    )

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: MOCK_HOST_B}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == MOCK_HOST_B
    assert {
        subentry.unique_id for subentry in mock_config_entry.subentries.values()
    } == {
        MOCK_HOST,
        MOCK_HOST_B,
    }


@pytest.mark.parametrize(
    ("connect", "reason"),
    [
        pytest.param(
            {"side_effect": ConnectionError("boom")},
            "cannot_connect",
            id="cannot_connect",
        ),
        pytest.param(
            {"side_effect": PermissionError("Access denied")},
            "invalid_auth",
            id="access_denied",
        ),
        pytest.param(
            {"side_effect": None, "return_value": None},
            "invalid_auth",
            id="no_session",
        ),
    ],
)
async def test_subentry_flow_connect_errors(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    connect: dict,
    reason: str,
) -> None:
    """Test the subentry flow reports connection failures as form errors."""
    mock_config_entry.add_to_hass(hass)
    mock_ubus.return_value.connect.configure_mock(**connect)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_TYPE_ROUTER),
        context={"source": SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: MOCK_HOST_B}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": reason}
    assert len(mock_config_entry.subentries) == 1

    def _connect() -> str:
        mock_ubus.return_value.session_id = "session-id"
        return "session-id"

    mock_ubus.return_value.connect.side_effect = _connect
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: MOCK_HOST_B}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == MOCK_HOST_B


@pytest.mark.parametrize(
    ("connect", "reason"),
    [
        pytest.param(
            {"side_effect": ConnectionError("boom")},
            "cannot_connect",
            id="cannot_connect",
        ),
        pytest.param(
            {"side_effect": PermissionError("Access denied")},
            "invalid_auth",
            id="access_denied",
        ),
        pytest.param(
            {"side_effect": None, "return_value": None},
            "invalid_auth",
            id="no_session",
        ),
    ],
)
async def test_subentry_reconfigure_connect_errors(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
    connect: dict,
    reason: str,
) -> None:
    """Test the reconfigure step reports connection failures as form errors."""
    mock_config_entry.add_to_hass(hass)
    mock_ubus.return_value.connect.configure_mock(**connect)
    subentry = next(iter(mock_config_entry.subentries.values()))

    result = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: MOCK_HOST_B}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": reason}
    assert len(mock_config_entry.subentries) == 1

    def _connect() -> str:
        mock_ubus.return_value.session_id = "session-id"
        return "session-id"

    mock_ubus.return_value.connect.side_effect = _connect
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: MOCK_HOST_B}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


async def test_subentry_reconfigure_updates_data_and_repolls(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
) -> None:
    """Test reconfiguring a router updates the subentry and repolls it."""
    _mock, ubus = mock_ubus_by_host
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    subentry = next(iter(mock_config_entry.subentries.values()))
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 1

    result = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=MOCK_HOST_CONFIG_B
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    # The repoll is an entry-owned background task a plain block skips.
    await hass.async_block_till_done(wait_background_tasks=True)

    # The entry update listener repolled the hub, so the new router is
    # polled and the old host is no longer polled.
    assert mock_config_entry.state is ConfigEntryState.LOADED
    updated = mock_config_entry.subentries[subentry.subentry_id]
    assert updated.data == MOCK_HOST_CONFIG_B
    assert updated.title == MOCK_HOST_B
    assert ubus[MOCK_HOST_B].get_hostapd_clients.call_count == 1
    assert ubus[MOCK_HOST].get_hostapd_clients.call_count == 1


@pytest.mark.usefixtures("mock_ubus_by_host")
async def test_subentry_reconfigure_keeps_host_collision_repair_while_duplicate_lives(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a reconfigure keeps the collision repair while the duplicate lives.

    The collision repair records the duplicate configuration a hub merge
    kept separate and directs the user to resolve the conflict: while the
    other entry still holds the host, the conflict lives, so a
    successful reconfigure of the hub's router clears nothing — the
    repair is cleared with the other entry's removal.
    """
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    duplicate = MockConfigEntry(
        domain=DOMAIN,
        data={**MOCK_CONFIG, CONF_USERNAME: "other"},
        title=MOCK_HOST,
        entry_id="00000000000000000000000000B",
    )
    duplicate.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    kept = next(
        subentry
        for subentry in hub.subentries.values()
        if subentry.unique_id == MOCK_HOST
    )
    issue_id = f"migration_host_collision_{kept.subentry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    result = await hub.start_subentry_reconfigure_flow(hass, kept.subentry_id)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**MOCK_CONFIG, CONF_USERNAME: "other"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done(wait_background_tasks=True)

    # The hub's router was changed, but the other entry still holds the
    # host, so the conflict the repair points at is unresolved.
    assert hub.subentries[kept.subentry_id].data == {
        **MOCK_CONFIG,
        CONF_USERNAME: "other",
    }
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None


@pytest.mark.usefixtures("mock_ubus_by_host")
async def test_subentry_reconfigure_clears_host_collision_repair_once_host_free(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a reconfigure clears the collision repair once the host is free.

    The other entry which the collision kept is reconfigured to a
    different host, so no entry besides the hub holds the host anymore:
    a successful reconfigure of the hub's router is then the "Change
    router" the repair points at, and clears it.
    """
    hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
        subentries_data=[router_subentry_data(MOCK_CONFIG)],
    )
    hub.add_to_hass(hass)
    duplicate = MockConfigEntry(
        domain=DOMAIN,
        data={**MOCK_CONFIG, CONF_USERNAME: "other"},
        title=MOCK_HOST,
        entry_id="00000000000000000000000000B",
    )
    duplicate.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    kept = next(
        subentry
        for subentry in hub.subentries.values()
        if subentry.unique_id == MOCK_HOST
    )
    issue_id = f"migration_host_collision_{kept.subentry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    # The kept duplicate moves its router to a different host.
    other_subentry = next(iter(duplicate.subentries.values()))
    result = await duplicate.start_subentry_reconfigure_flow(
        hass, other_subentry.subentry_id
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=MOCK_HOST_CONFIG_B
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert duplicate.subentries[other_subentry.subentry_id].unique_id == (MOCK_HOST_B)

    # The hub's router is changed; with the other entry off the host,
    # the reconfigure clears the repair.
    result = await hub.start_subentry_reconfigure_flow(hass, kept.subentry_id)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**MOCK_CONFIG, CONF_USERNAME: "other"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hub.subentries[kept.subentry_id].data == {
        **MOCK_CONFIG,
        CONF_USERNAME: "other",
    }
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.usefixtures("mock_ubus_by_host")
async def test_subentry_reconfigure_updates_unique_id(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfiguring a router moves its duplicate-host detection."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    subentry = next(iter(mock_config_entry.subentries.values()))
    assert subentry.unique_id == MOCK_HOST

    result = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=MOCK_HOST_CONFIG_B
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert mock_config_entry.subentries[subentry.subentry_id].unique_id == MOCK_HOST_B

    # The new host is taken and the old one is free: a router for the new
    # host is rejected, and the flow completes with the old host.
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_TYPE_ROUTER),
        context={"source": SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=MOCK_HOST_CONFIG_B
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "already_configured"}

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=MOCK_CONFIG
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_ubus_by_host")
async def test_subentry_reconfigure_host_collision_form_error(
    hass: HomeAssistant,
    two_router_hub: MockConfigEntry,
) -> None:
    """Test reconfiguring a router to another subentry's host is a form error."""
    two_router_hub.add_to_hass(hass)
    subentry_a = next(
        subentry
        for subentry in two_router_hub.subentries.values()
        if subentry.data[CONF_HOST] == MOCK_HOST
    )

    result = await two_router_hub.start_subentry_reconfigure_flow(
        hass, subentry_a.subentry_id
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=MOCK_HOST_CONFIG_B
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "already_configured"}
    assert two_router_hub.subentries[subentry_a.subentry_id].data[CONF_HOST] == (
        MOCK_HOST
    )

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=dict(subentry_a.data)
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


@pytest.mark.usefixtures("mock_ubus_by_host")
async def test_subentry_reconfigure_refuses_data_host_form_error(
    hass: HomeAssistant,
) -> None:
    """Test reconfiguring a router to the host in the entry's data is refused.

    An entry which still carries its router in data converts it into a
    subentry on setup, so reconfiguring another subentry to that host
    would collide with the converted one.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        title=MOCK_HOST,
        subentries_data=[router_subentry_data(MOCK_HOST_CONFIG_B)],
    )
    entry.add_to_hass(hass)
    subentry = next(iter(entry.subentries.values()))

    result = await entry.start_subentry_reconfigure_flow(hass, subentry.subentry_id)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=MOCK_CONFIG
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "already_configured"}
    assert entry.subentries[subentry.subentry_id].data[CONF_HOST] == MOCK_HOST_B

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=MOCK_HOST_CONFIG_C
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.subentries[subentry.subentry_id].data[CONF_HOST] == MOCK_HOST_C


async def test_import_flow_creates_hub(
    hass: HomeAssistant, mock_setup_entry: AsyncMock, mock_ubus: MagicMock
) -> None:
    """Test importing a YAML configuration without entries creates the hub."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=MOCK_CONFIG
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == HUB_TITLE
    assert result["data"] == {}
    assert result["subentries"] == [router_subentry_data(MOCK_CONFIG)]


async def test_import_flow_adds_subentry_to_hub(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test importing with an existing hub adds the router as a subentry."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=MOCK_HOST_CONFIG_B
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "added_to_hub"
    assert {
        subentry.unique_id for subentry in mock_config_entry.subentries.values()
    } == {
        MOCK_HOST,
        MOCK_HOST_B,
    }


async def test_import_flow_adds_subentry_to_populated_hub(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an import joins the populated hub over an empty shell."""
    shell = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        entry_id="00000000000000000000000000A",
    )
    shell.add_to_hass(hass)
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=MOCK_HOST_CONFIG_B
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "added_to_hub"
    assert {
        subentry.unique_id for subentry in mock_config_entry.subentries.values()
    } == {
        MOCK_HOST,
        MOCK_HOST_B,
    }
    assert not shell.subentries


async def test_import_flow_joins_hub_created_during_validation(
    hass: HomeAssistant, mock_ubus: MagicMock
) -> None:
    """Test an import joins a hub created by a concurrent import."""
    concurrent_hub = MockConfigEntry(domain=DOMAIN, data={}, title=HUB_TITLE)

    # The concurrent import creates the hub while the validation's
    # connection is in flight, between the flow's two entry checks.
    def connect_during_validation() -> str:
        concurrent_hub.add_to_hass(hass)
        return "session-id"

    mock_ubus.return_value.connect.side_effect = connect_during_validation

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=MOCK_HOST_CONFIG_B
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "added_to_hub"
    assert {subentry.unique_id for subentry in concurrent_hub.subentries.values()} == {
        MOCK_HOST_B
    }
    assert [entry.entry_id for entry in hass.config_entries.async_entries(DOMAIN)] == [
        concurrent_hub.entry_id
    ]


async def test_import_flow_host_collision_with_concurrent_hub(
    hass: HomeAssistant, mock_ubus: MagicMock
) -> None:
    """Test an import aborts cleanly when a concurrent hub added the host."""
    concurrent_hub = MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=(
            ConfigSubentryData(
                data=MOCK_HOST_CONFIG_B,
                subentry_type=SUBENTRY_TYPE_ROUTER,
                title=MOCK_HOST_B,
                unique_id=MOCK_HOST_B,
            ),
        ),
    )

    # The concurrent import creates the hub with this host while the
    # validation's connection is in flight, after the flow's host check.
    def connect_during_validation() -> str:
        concurrent_hub.add_to_hass(hass)
        return "session-id"

    mock_ubus.return_value.connect.side_effect = connect_during_validation

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=MOCK_HOST_CONFIG_B
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert {subentry.unique_id for subentry in concurrent_hub.subentries.values()} == {
        MOCK_HOST_B
    }


async def test_import_flow_host_as_subentry_aborts(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test importing a host which is already a subentry aborts without adding it."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=MOCK_CONFIG
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(mock_config_entry.subentries) == 1


async def test_import_flow_legacy_entries_join_lowest(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus: MagicMock,
) -> None:
    """Test importing with only legacy entries adds the subentry to the lowest one."""
    legacy_a = MockConfigEntry(
        domain=DOMAIN,
        entry_id="01JZ5YXV8T000000000000000A",
        data=MOCK_CONFIG,
        title=MOCK_HOST,
    )
    legacy_a.add_to_hass(hass)
    legacy_b = MockConfigEntry(
        domain=DOMAIN,
        entry_id="01JZ5YXV8T000000000000000B",
        data=MOCK_HOST_CONFIG_B,
        title=MOCK_HOST_B,
    )
    legacy_b.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=MOCK_HOST_CONFIG_C
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "added_to_hub"
    assert {subentry.unique_id for subentry in legacy_a.subentries.values()} == {
        MOCK_HOST_C
    }
    assert not legacy_b.subentries


@pytest.mark.parametrize(
    ("existing", "import_config", "hub_hosts", "entry_count"),
    [
        pytest.param(
            MockConfigEntry(
                domain=DOMAIN,
                data=MOCK_CONFIG,
                title=MOCK_HOST,
                disabled_by=ConfigEntryDisabler.USER,
            ),
            MOCK_HOST_CONFIG_B,
            {MOCK_HOST, MOCK_HOST_B},
            1,
            id="disabled-data-other-host",
        ),
        pytest.param(
            MockConfigEntry(
                domain=DOMAIN,
                data=MOCK_CONFIG,
                title=MOCK_HOST,
                version=3,
            ),
            MOCK_CONFIG,
            {MOCK_HOST},
            2,
            id="newer-schema-data-same-host",
        ),
        pytest.param(
            MockConfigEntry(
                domain=DOMAIN,
                data=MOCK_CONFIG,
                title=MOCK_HOST,
                version=3,
            ),
            MOCK_HOST_CONFIG_B,
            {MOCK_HOST_B},
            2,
            id="newer-schema-data-other-host",
        ),
        pytest.param(
            MockConfigEntry(
                domain=DOMAIN,
                data={},
                title=HUB_TITLE,
                version=3,
            ),
            MOCK_HOST_CONFIG_B,
            {MOCK_HOST_B},
            2,
            id="newer-schema-hub-other-host",
        ),
    ],
)
async def test_import_flow_skips_ineligible_entries(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus: MagicMock,
    existing: MockConfigEntry,
    import_config: dict[str, Any],
    hub_hosts: set[str],
    entry_count: int,
) -> None:
    """Test an import creates the hub instead of joining an entry which cannot poll.

    A disabled entry is off, and an entry on a schema newer than the
    config flow's version is refused by this release; a router added to
    either would never be polled, so both are excluded from the hub
    selection. Only the newer-schema entry's hosts are skipped by the
    host dedup, as this release cannot read its data. The disabled entry
    is consolidated into the new hub at setup, as by the migration; the
    newer-schema entry is left in place for the release which owns its
    schema.
    """
    existing.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=import_config
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == HUB_TITLE
    assert result["data"] == {}
    assert result["subentries"] == [router_subentry_data(import_config)]

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == entry_count
    hub = next(entry for entry in entries if entry is not existing)
    assert {subentry.unique_id for subentry in hub.subentries.values()} == hub_hosts


@pytest.mark.parametrize(
    ("existing", "import_config"),
    [
        pytest.param(
            MockConfigEntry(
                domain=DOMAIN,
                data=MOCK_CONFIG,
                title=MOCK_HOST,
                disabled_by=ConfigEntryDisabler.USER,
            ),
            MOCK_CONFIG,
            id="disabled-data-same-host",
        ),
        pytest.param(
            MockConfigEntry(
                domain=DOMAIN,
                data={},
                title=HUB_TITLE,
                subentries_data=[router_subentry_data(MOCK_CONFIG)],
                disabled_by=ConfigEntryDisabler.USER,
            ),
            MOCK_CONFIG,
            id="disabled-subentry-same-host",
        ),
    ],
)
async def test_import_flow_disabled_same_host_aborts(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus: MagicMock,
    existing: MockConfigEntry,
    import_config: dict[str, Any],
) -> None:
    """Test importing the host of a disabled entry aborts as already configured.

    The disabled entry is off, but its host is still configured, and a
    new entry for the same host would only be consolidated into it at
    setup; the import aborts instead of creating it.
    """
    existing.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=import_config
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_entries(DOMAIN) == [existing]


async def test_import_flow_preserves_dhcp_software(
    hass: HomeAssistant, mock_setup_entry: AsyncMock, mock_ubus: MagicMock
) -> None:
    """Test a non-default DHCP software choice survives the import."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={**MOCK_CONFIG, CONF_DHCP_SOFTWARE: "odhcpd"},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["subentries"][0]["data"][CONF_DHCP_SOFTWARE] == "odhcpd"


@pytest.mark.parametrize(
    ("ssl", "verify_ssl"),
    [
        pytest.param(False, False, id="http"),
        pytest.param(True, False, id="https"),
        pytest.param(True, True, id="https_verified"),
    ],
)
async def test_import_flow_preserves_ssl_options(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus: MagicMock,
    ssl: bool,
    verify_ssl: bool,
) -> None:
    """Test the SSL options survive the import."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={**MOCK_CONFIG, CONF_SSL: ssl, CONF_VERIFY_SSL: verify_ssl},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentry_data = result["subentries"][0]["data"]
    assert subentry_data[CONF_SSL] is ssl
    assert subentry_data[CONF_VERIFY_SSL] is verify_ssl
    mock_ubus.assert_called_once_with(
        f"{'https' if ssl else 'http'}://{MOCK_HOST}/ubus",
        "root",
        "password",
        verify=verify_ssl,
    )


@pytest.mark.parametrize(
    ("side_effect", "reason"),
    [
        pytest.param(TypeError, "cannot_connect", id="cannot_connect"),
        pytest.param(PermissionError, "invalid_auth", id="invalid_auth"),
    ],
)
async def test_import_flow_errors(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus: MagicMock,
    side_effect: type[Exception],
    reason: str,
) -> None:
    """Test the import flow aborts when the router can't be logged in to."""
    mock_ubus.return_value.connect.side_effect = side_effect

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=MOCK_CONFIG
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_options_flow_consider_home(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ubus_by_host: tuple[MagicMock, dict[str, MagicMock]],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the options flow applies consider_home in place without a reload.

    The window is raised before the stamp ages out, so it still holds
    the client home past the default window; the client reports not
    home under a lowered window and under the default window once the
    option is unset.
    """
    _mock, ubus = mock_ubus_by_host
    mock_config_entry.add_to_hass(hass)
    ubus[MOCK_HOST].get_hostapd_clients.return_value = {
        "clients": {MAC_PHONE: {"authorized": True}}
    }
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # The phone is seen on the first poll, then leaves the router.
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    entity_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, MAC_PHONE
    )
    assert hass.states.get(entity_id).state == STATE_HOME

    # The window is raised while the stamp is still fresh.
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_CONSIDER_HOME: 300}
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_HOME

    ubus[MOCK_HOST].get_hostapd_clients.return_value = {"clients": {}}
    # After 200 s the stamp is older than the default 180 s window, but
    # the entry was not reloaded and the raised window still holds it.
    freezer.tick(timedelta(seconds=200))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_HOME

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_CONSIDER_HOME: 150}
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_NOT_HOME

    # An unset option keeps the default window.
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    assert mock_config_entry.options == {}
    assert hass.states.get(entity_id).state == STATE_NOT_HOME
