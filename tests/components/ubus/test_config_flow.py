"""Tests for the OpenWrt (ubus) config flow."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aioubus import (
    UbusAuthenticationError,
    UbusConnectionError,
    UbusError,
    UbusResponseError,
)
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.ubus.const import (
    CEV_1,
    CONF_CONSIDER_HOME,
    CONF_DHCP_SOFTWARE,
    CONF_ZONE,
    DEFAULT_ZONE,
    DOMAIN,
    ISSUE_ZONE_CONTESTED,
    MIN_CONSIDER_HOME,
    SUBENTRY_TYPE_ROUTER,
)
from homeassistant.config_entries import SOURCE_IMPORT, SOURCE_USER, ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from .conftest import MOCK_CONFIG, MOCK_HOST, router_subentry

USER_INPUT = {
    CONF_HOST: MOCK_HOST,
    CONF_USERNAME: "root",
    CONF_PASSWORD: "password",
    CONF_SSL: False,
    CONF_VERIFY_SSL: True,
}

OTHER_HOST = "10.0.0.2"


def _zone_entry(hass: HomeAssistant, zone_id: str, *, host: str) -> MockConfigEntry:
    """Return a CEV 2 zone entry bound to `zone_id` with one router subentry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_ZONE: zone_id},
        title=zone_id,
        subentries_data=[router_subentry(host=host)],
    )
    entry.add_to_hass(hass)
    return entry


def _schema_default(schema: probatio.Schema, field: str) -> Any:
    """Return the default the form schema carries for a field."""
    for key in schema.schema:
        if key.schema == field:
            return key.default()
    raise AssertionError(f"{field} not in schema")


def _schema_suggested(schema: probatio.Schema, field: str) -> Any:
    """Return the suggested value the form schema carries for a field, if any."""
    for key in schema.schema:
        if key.schema == field:
            description = getattr(key, "description", None)
            if isinstance(description, dict):
                return description.get("suggested_value")
            return None
    raise AssertionError(f"{field} not in schema")


# ---------------------------------------------------------------------------
# User flow — the zone picker (§3)
# ---------------------------------------------------------------------------


async def test_user_flow_zone_picker(hass: HomeAssistant, zone_entities: None) -> None:
    """The user flow offers the zone picker, defaulted to zone.home."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    schema = result["data_schema"]
    assert _schema_default(schema, CONF_ZONE) == DEFAULT_ZONE
    selector = next(iter(schema.schema.values()))
    assert selector.config["options"] == ["zone.home", "zone.work"]


@pytest.mark.parametrize(
    ("zone_id", "friendly_name"),
    [
        pytest.param("zone.home", "Home", id="home"),
        pytest.param("zone.work", "Work", id="work"),
    ],
)
async def test_user_flow_creates_entry(
    hass: HomeAssistant,
    zone_entities: None,
    mock_setup_entry: AsyncMock,
    zone_id: str,
    friendly_name: str,
) -> None:
    """The flow creates the entry bound to the picked zone, titled by its name."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_ZONE: zone_id}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == friendly_name
    assert result["data"] == {CONF_ZONE: zone_id}


async def test_user_flow_title_falls_back_to_zone_id(
    hass: HomeAssistant, zone_entities: None, mock_setup_entry: AsyncMock
) -> None:
    """A zone whose entity is gone after the form rendered titles the entry with the raw zone id.

    The picker's options are fixed at render time, so the submission still
    validates.
    """
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    hass.states.async_remove("zone.work")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_ZONE: "zone.work"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "zone.work"


async def test_user_flow_zone_already_bound(
    hass: HomeAssistant, zone_entities: None, mock_setup_entry: AsyncMock
) -> None:
    """A zone another entry already tracks cannot be picked again."""
    _zone_entry(hass, "zone.work", host=OTHER_HOST)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_ZONE: "zone.work"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "zone_already_bound"


# ---------------------------------------------------------------------------
# Reconfigure flow — moving the entry to another zone (§3, §9)
# ---------------------------------------------------------------------------


async def test_reconfigure_moves_zone(
    hass: HomeAssistant, zone_entities: None, mock_setup_entry: AsyncMock
) -> None:
    """Reconfigure updates the zone binding, schedules the reload, and aborts."""
    entry = _zone_entry(hass, "zone.home", host=OTHER_HOST)

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        result = await entry.start_reconfigure_flow(hass)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reconfigure"
        assert _schema_default(result["data_schema"], CONF_ZONE) == "zone.home"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_ZONE: "zone.work"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_ZONE] == "zone.work"
    mock_reload.assert_called_once_with(entry.entry_id)


@pytest.mark.parametrize(
    "holder_state",
    [ConfigEntryState.LOADED, ConfigEntryState.NOT_LOADED],
    ids=["loaded", "unloaded"],
)
async def test_reconfigure_contested_by_other_entry(
    hass: HomeAssistant,
    zone_entities: None,
    mock_setup_entry: AsyncMock,
    holder_state: ConfigEntryState,
) -> None:
    """A zone another entry holds is contested, loaded or not (§3.1, R2).

    Core sets a domain's entries up concurrently at startup and an entry is
    LOADED only at the end of its own setup, so a loaded-only check would let
    two entries bind the same zone side by side. Reconfigure rejects a zone
    *any* other entry holds; the form errors and the data stays.
    """
    entry = _zone_entry(hass, "zone.home", host=OTHER_HOST)
    holder = _zone_entry(hass, "zone.work", host="10.0.0.3")
    holder.mock_state(hass, holder_state)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_ZONE: "zone.work"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "zone_already_bound"}
    assert entry.data[CONF_ZONE] == "zone.home"

    # The holder moves off the contested zone and the same submission finishes.
    hass.config_entries.async_update_entry(holder, data={CONF_ZONE: "zone.garage"})
    with patch.object(hass.config_entries, "async_schedule_reload"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_ZONE: "zone.work"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


async def test_reconfigure_resolves_contested_repair(
    hass: HomeAssistant,
    zone_entities: None,
    mock_setup_entry: AsyncMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Moving to a free zone deletes the entry's contested-zone repair (§9)."""
    entry = _zone_entry(hass, "zone.home", host=OTHER_HOST)
    issue_id = f"{ISSUE_ZONE_CONTESTED}_{entry.entry_id}"
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=entry.entry_id,
        data={"entry_id": entry.entry_id, "zone": "zone.work"},
        is_fixable=False,
        is_persistent=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_ZONE_CONTESTED,
        translation_placeholders={"zone": "zone.work", "other_entry": "Other"},
    )
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    with patch.object(hass.config_entries, "async_schedule_reload"):
        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_ZONE: "zone.work"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


# ---------------------------------------------------------------------------
# Router subentry flow — add and reconfigure (§6)
# ---------------------------------------------------------------------------


async def _start_subentry_flow(
    hass: HomeAssistant, entry: MockConfigEntry
) -> dict[str, Any]:
    """Start the entry's router-subentry add flow."""
    return await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_ROUTER), context={"source": SOURCE_USER}
    )


async def test_subentry_add(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Adding a router creates the subentry with the address as its identity."""
    mock_config_entry.add_to_hass(hass)

    result = await _start_subentry_flow(hass, mock_config_entry)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: OTHER_HOST}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentry = next(
        sub
        for sub in mock_config_entry.subentries.values()
        if sub.data[CONF_HOST] == OTHER_HOST
    )
    assert subentry.subentry_type == SUBENTRY_TYPE_ROUTER
    assert subentry.title == OTHER_HOST
    assert subentry.unique_id == OTHER_HOST
    assert dict(subentry.data) == {**MOCK_CONFIG, CONF_HOST: OTHER_HOST}


async def test_subentry_add_already_configured_same_entry(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The entry's own subentries reject a duplicate address."""
    mock_config_entry.add_to_hass(hass)

    result = await _start_subentry_flow(hass, mock_config_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "already_configured"}

    # A fresh address creates the subentry.
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: OTHER_HOST}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_subentry_add_rejects_same_router_different_notation(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
) -> None:
    """A bracketed and a bare IPv6 subentry are one router: the add is refused (§3.1).

    The same-entry guards compare in canonical form, so a subentry migrated
    as ``[fd00::1]`` blocks adding ``fd00::1`` — two configurations sharing
    one poll-queue address are one router, not two.
    """
    entry = _zone_entry(hass, "zone.home", host="[fd00::1]")

    result = await _start_subentry_flow(hass, entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: "fd00::1"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "already_configured"}

    # The flow stays usable: a genuinely new address still creates.
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: OTHER_HOST}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_subentry_add_rejects_bracketed_ipv6_of_other_entry(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """An address entered bracketed is the same router: the add is rejected (§3.1)."""
    mock_config_entry.add_to_hass(hass)
    other = _zone_entry(hass, "zone.work", host="fd00::1")
    other.add_to_hass(hass)

    result = await _start_subentry_flow(hass, mock_config_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: "[fd00::1]"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "already_configured"}

    # A fresh address creates the subentry: the rejection did not strand
    # the flow.
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: OTHER_HOST}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize("legacy", [False, True], ids=["cev2_subentry", "cev1_data"])
async def test_subentry_add_already_configured_other_entry(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    legacy: bool,
) -> None:
    """Another entry's router — CEV 1 data or CEV 2 subentry — rejects the add."""
    mock_config_entry.add_to_hass(hass)
    if legacy:
        other = MockConfigEntry(
            domain=DOMAIN, version=CEV_1, data=dict(MOCK_CONFIG), title=MOCK_HOST
        )
    else:
        other = _zone_entry(hass, "zone.work", host=MOCK_HOST)
    other.add_to_hass(hass)

    result = await _start_subentry_flow(hass, mock_config_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "already_configured"}

    # A fresh address creates the subentry.
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: OTHER_HOST}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(UbusAuthenticationError, "invalid_auth", id="invalid_auth"),
        pytest.param(UbusConnectionError, "cannot_connect", id="cannot_connect"),
        pytest.param(UbusResponseError, "cannot_connect", id="unexpected_response"),
        pytest.param(ValueError, "cannot_connect", id="invalid_host"),
    ],
)
async def test_subentry_add_login_errors(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    side_effect: type[UbusError | ValueError],
    error: str,
) -> None:
    """Login failures error the form, and the same input recovers after."""
    mock_config_entry.add_to_hass(hass)
    # A fresh address: the fixture's own subentry would conflict first.
    user_input = {**USER_INPUT, CONF_HOST: OTHER_HOST}
    mock_ubus_client.return_value.login.side_effect = side_effect("boom")

    result = await _start_subentry_flow(hass, mock_config_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=user_input
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    mock_ubus_client.return_value.login.side_effect = None

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=user_input
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_subentry_add_invalid_host(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A host that is not a valid address errors before any client is built."""
    mock_config_entry.add_to_hass(hass)

    result = await _start_subentry_flow(hass, mock_config_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: "router.lan:abc"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    mock_ubus_client.assert_not_called()

    # A valid address creates the subentry.
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: OTHER_HOST}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_subentry_add_address_claimed_during_login(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """An address claimed while the login awaits is caught by the re-check.

    The pre-login check passes, then a competing entry claims the address
    during the login await; the post-login re-check must refuse the subentry
    instead of creating a second configuration of the same router (§3.1).
    """
    mock_config_entry.add_to_hass(hass)

    def _claim_address_during_login(*args: Any) -> None:
        """Simulate another flow claiming the address during the login await."""
        _zone_entry(hass, "zone.work", host=OTHER_HOST)

    mock_ubus_client.return_value.login.side_effect = _claim_address_during_login

    result = await _start_subentry_flow(hass, mock_config_entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: OTHER_HOST}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "already_configured"}

    # The flow stays usable: an address nothing claims still creates.
    mock_ubus_client.return_value.login.side_effect = None
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: "10.0.0.3"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_subentry_reconfigure(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Reconfigure rewrites the subentry's data, title and unique id in place."""
    mock_config_entry.add_to_hass(hass)
    subentry_id = next(iter(mock_config_entry.subentries))

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert _schema_suggested(result["data_schema"], CONF_HOST) == MOCK_HOST, (
        "the form prefills the subentry's current data"
    )

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: OTHER_HOST}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = mock_config_entry.subentries[subentry_id]
    assert subentry.data[CONF_HOST] == OTHER_HOST
    assert subentry.title == OTHER_HOST
    assert subentry.unique_id == OTHER_HOST


async def test_subentry_reconfigure_conflict(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Reconfiguring onto an address another subentry holds errors the form."""
    mock_config_entry.add_to_hass(hass)
    result = await _start_subentry_flow(hass, mock_config_entry)
    await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: "10.0.0.9"}
    )
    second_id = next(
        sid
        for sid, sub in mock_config_entry.subentries.items()
        if sub.data[CONF_HOST] == "10.0.0.9"
    )

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, second_id)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "already_configured"}

    # An address no other subentry holds completes the reconfigure.
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: OTHER_HOST}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(UbusAuthenticationError, "invalid_auth", id="invalid_auth"),
        pytest.param(UbusConnectionError, "cannot_connect", id="cannot_connect"),
        pytest.param(UbusResponseError, "cannot_connect", id="unexpected_response"),
        pytest.param(ValueError, "cannot_connect", id="invalid_host"),
    ],
)
async def test_subentry_reconfigure_login_errors(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    side_effect: type[UbusError | ValueError],
    error: str,
) -> None:
    """Login failures error the reconfigure form, and the same input recovers after."""
    mock_config_entry.add_to_hass(hass)
    subentry_id = next(iter(mock_config_entry.subentries))
    user_input = {**USER_INPUT, CONF_HOST: OTHER_HOST}
    mock_ubus_client.return_value.login.side_effect = side_effect("boom")

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=user_input
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    mock_ubus_client.return_value.login.side_effect = None

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=user_input
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


async def test_subentry_reconfigure_address_claimed_during_login(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A reconfigure target claimed during the login await is caught by the re-check."""
    mock_config_entry.add_to_hass(hass)
    subentry_id = next(iter(mock_config_entry.subentries))

    def _claim_address_during_login(*args: Any) -> None:
        """Simulate another flow claiming the address during the login await."""
        _zone_entry(hass, "zone.work", host=OTHER_HOST)

    mock_ubus_client.return_value.login.side_effect = _claim_address_during_login

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: OTHER_HOST}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "already_configured"}

    mock_ubus_client.return_value.login.side_effect = None
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: "10.0.0.3"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


# ---------------------------------------------------------------------------
# Options flow — window and polling (§8)
# ---------------------------------------------------------------------------


async def test_options_flow_saves_options(
    hass: HomeAssistant, mock_setup_entry: AsyncMock
) -> None:
    """The options flow prefills the entry's current options and stores new ones."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_ZONE: "zone.home"},
        title="Home",
        options={CONF_CONSIDER_HOME: 300},
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert _schema_suggested(result["data_schema"], CONF_CONSIDER_HOME) == 300

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_CONSIDER_HOME: 600},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert dict(entry.options) == {CONF_CONSIDER_HOME: 600}


async def test_options_flow_floor_rejected_by_schema(
    hass: HomeAssistant, mock_setup_entry: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """A window below the floor never reaches the step.

    The picker's minimum rejects it at schema validation (§8).
    """
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={CONF_CONSIDER_HOME: MIN_CONSIDER_HOME - 1},
        )
    assert not mock_config_entry.options


async def test_options_flow_applies_live(
    hass: HomeAssistant,
    zone_entities: None,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Option changes apply to a loaded entry's coordinator without a reload."""
    mock_config_entry.add_to_hass(hass)
    # Setting up the component also sets up the domain's pending entries.
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    coordinator = mock_config_entry.runtime_data
    assert coordinator.polling is True

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_CONSIDER_HOME: 300},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert coordinator.window.total_seconds() == 300
    # Polling no longer rides the options flow: Core's system option does.
    assert coordinator.polling is True


# ---------------------------------------------------------------------------
# Import flow — the YAML path (§11)
# ---------------------------------------------------------------------------


async def test_import_creates_cev1_entry(
    hass: HomeAssistant, mock_setup_entry: AsyncMock, mock_ubus_client: MagicMock
) -> None:
    """The import creates one CEV 1 entry per YAML router, for migration."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=MOCK_CONFIG
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == MOCK_HOST
    assert result["data"] == MOCK_CONFIG
    # The entry is created at version 1: the version mismatch with the
    # handler triggers the CEV 1 → CEV 2 migration on the same startup.
    assert result["version"] == CEV_1


async def test_import_already_configured_legacy(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    mock_cev1_entry: MockConfigEntry,
) -> None:
    """A router already configured as CEV 1 entry data aborts the import."""
    mock_cev1_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=MOCK_CONFIG
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_import_already_configured_subentry(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A router already configured as a CEV 2 subentry aborts the import (§11).

    The host-level uniqueness check is subentry-aware: a CEV 2 entry's router
    lives in a subentry, so matching only entry data would re-import the
    unchanged YAML on every startup.
    """
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=MOCK_CONFIG
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("overrides", "field", "expected"),
    [
        pytest.param(
            {CONF_DHCP_SOFTWARE: "odhcpd"}, CONF_DHCP_SOFTWARE, "odhcpd", id="dhcp"
        ),
        pytest.param({CONF_SSL: True}, CONF_SSL, True, id="ssl"),
        pytest.param({CONF_VERIFY_SSL: False}, CONF_VERIFY_SSL, False, id="verify"),
    ],
)
async def test_import_preserves_options(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    overrides: dict[str, Any],
    field: str,
    expected: Any,
) -> None:
    """The YAML router's options survive the import untouched."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data={**MOCK_CONFIG, **overrides}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][field] == expected


@pytest.mark.parametrize(
    ("side_effect", "reason"),
    [
        pytest.param(UbusConnectionError, "cannot_connect", id="cannot_connect"),
        pytest.param(UbusResponseError, "cannot_connect", id="unexpected_response"),
        pytest.param(UbusAuthenticationError, "invalid_auth", id="invalid_auth"),
    ],
)
async def test_import_login_errors(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    side_effect: type[UbusError],
    reason: str,
) -> None:
    """The import aborts when the router can't be logged in to."""
    mock_ubus_client.return_value.login.side_effect = side_effect("boom")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=MOCK_CONFIG
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
