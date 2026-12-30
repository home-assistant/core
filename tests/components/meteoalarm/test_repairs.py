"""Tests for the MeteoAlarm repair for partial region names."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import ClientSession
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.meteoalarm.const import (
    CONF_GEOCODES,
    CONF_PREVIOUS_PROVINCES,
    CONF_PROVINCE,
    CONF_PROVINCE_CONFIRMED,
    DOMAIN,
)
from homeassistant.components.meteoalarm.coordinator import SCAN_INTERVAL
from homeassistant.components.repairs import FlowType
from homeassistant.config_entries import (
    SOURCE_IMPORT,
    SOURCE_RECONFIGURE,
    ConfigEntryDisabler,
)
from homeassistant.const import (
    CONF_COUNTRY,
    CONF_LANGUAGE,
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_NAME,
    STATE_ON,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.integration_platform import LazyIntegrationPlatforms
from homeassistant.setup import async_setup_component

from .conftest import GEOCODES, LATITUDE, LONGITUDE

ENTITY_ID = "binary_sensor.rogaland"
AREA = "Coast and fjords in Rogaland"
OTHER_AREA = "Inner Rogaland"

pytestmark = pytest.mark.freeze_time("2026-01-01T12:00:00+00:00")


@pytest.fixture
def partial_entry() -> MockConfigEntry:
    """Return an entry whose region name is only part of an area name."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Rogaland",
        unique_id="norway_rogaland_en",
        data={CONF_COUNTRY: "norway", CONF_PROVINCE: "Rogaland", CONF_LANGUAGE: "en"},
    )


@pytest.fixture
def partial_meteoalert(mock_meteoalert: MagicMock) -> MagicMock:
    """Mock a client that matches the region only as part of an area name."""
    api = mock_meteoalert.return_value

    def create(
        *args: str, session: ClientSession, partial: bool = False, **location: Any
    ) -> MagicMock:
        api.partial = partial
        return api

    mock_meteoalert.side_effect = create
    api.province_matched = False
    api.partial_areas = [AREA]
    return mock_meteoalert


def _issue_id(entry: MockConfigEntry) -> str:
    return f"partial_province_{entry.entry_id}"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _start_fix_flow(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    entry: MockConfigEntry,
) -> tuple[ClientSessionGenerator, dict]:
    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(entry))
    return client, data


async def _open_area_form(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    entry: MockConfigEntry,
) -> tuple[ClientSessionGenerator, dict]:
    client, data = await _start_fix_flow(hass, hass_client, entry)
    assert data["type"] == "menu"
    data = await process_repair_fix_flow(
        client, data["flow_id"], {"next_step_id": "pick_area"}
    )
    return client, data


async def test_partial_name_raises_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    partial_entry: MockConfigEntry,
    partial_meteoalert: MagicMock,
) -> None:
    """Test a name that is only part of an area name gets warnings and a repair."""
    await _setup(hass, partial_entry)

    assert partial_meteoalert.call_args.kwargs == {
        "session": async_get_clientsession(hass),
        "partial": True,
    }
    assert hass.states.get(ENTITY_ID).state == STATE_ON
    issue = issue_registry.async_get_issue(DOMAIN, _issue_id(partial_entry))
    assert issue is not None
    assert issue.is_fixable
    assert issue.config_entry_id == partial_entry.entry_id
    assert issue.breaks_in_ha_version == "2027.7.0"
    assert issue.translation_placeholders == {"province": "Rogaland"}
    assert issue.data == {
        "entry_id": partial_entry.entry_id,
        "areas": AREA,
        CONF_COUNTRY: "norway",
        CONF_PROVINCE: "Rogaland",
    }
    assert CONF_PROVINCE_CONFIRMED not in partial_entry.data


async def test_partial_name_keeps_areas_seen(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    partial_entry: MockConfigEntry,
    partial_meteoalert: MagicMock,
) -> None:
    """Test the issue lists every area seen, as the feed only has areas with warnings."""
    await _setup(hass, partial_entry)
    api = partial_meteoalert.return_value

    api.partial_areas = [OTHER_AREA, AREA.upper()]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    api.partial_areas = []
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    issue = issue_registry.async_get_issue(DOMAIN, _issue_id(partial_entry))
    assert issue is not None
    assert issue.data == {
        "entry_id": partial_entry.entry_id,
        "areas": f"{AREA}|{OTHER_AREA}",
        CONF_COUNTRY: "norway",
        CONF_PROVINCE: "Rogaland",
    }


async def test_partial_name_issue_kept_across_restarts(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    partial_entry: MockConfigEntry,
    partial_meteoalert: MagicMock,
) -> None:
    """Test the issue and its areas are saved, as the area's warning may be gone after a restart."""
    await _setup(hass, partial_entry)

    issue = issue_registry.async_get_issue(DOMAIN, _issue_id(partial_entry))
    assert issue is not None
    assert issue.is_persistent
    assert issue.to_json()["data"] == {
        "entry_id": partial_entry.entry_id,
        "areas": AREA,
        CONF_COUNTRY: "norway",
        CONF_PROVINCE: "Rogaland",
    }


async def test_no_issue_without_partial_areas(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    partial_entry: MockConfigEntry,
    partial_meteoalert: MagicMock,
) -> None:
    """Test no issue is raised while no area name contains the region name."""
    partial_meteoalert.return_value.partial_areas = []
    await _setup(hass, partial_entry)

    assert issue_registry.async_get_issue(DOMAIN, _issue_id(partial_entry)) is None
    assert CONF_PROVINCE_CONFIRMED not in partial_entry.data


async def test_whole_name_confirmed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    partial_entry: MockConfigEntry,
    partial_meteoalert: MagicMock,
) -> None:
    """Test a name that matches as a whole is confirmed and drops the repair."""
    await _setup(hass, partial_entry)
    api = partial_meteoalert.return_value
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(partial_entry))

    api.province_matched = True
    api.async_get_alerts.reset_mock()
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The next update leaves out the areas containing the name
    assert api.async_get_alerts.call_count == 1
    assert api.partial is False
    assert partial_entry.data[CONF_PROVINCE_CONFIRMED] is True
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(partial_entry)) is None


async def test_fetch_after_confirmed_raises_no_issue(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    partial_entry: MockConfigEntry,
    partial_meteoalert: MagicMock,
) -> None:
    """Test a fetch by the old client after the repair confirmed the name raises no issue."""
    await _setup(hass, partial_entry)
    issue_registry.async_delete(DOMAIN, _issue_id(partial_entry))
    hass.config_entries.async_update_entry(
        partial_entry, data={**partial_entry.data, CONF_PROVINCE_CONFIRMED: True}
    )

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert issue_registry.async_get_issue(DOMAIN, _issue_id(partial_entry)) is None


async def test_confirmed_name_not_partial(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_meteoalert: MagicMock,
) -> None:
    """Test an entry whose name has matched as a whole doesn't match partially."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, CONF_PROVINCE_CONFIRMED: True},
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_meteoalert.call_args.kwargs == {
        "session": async_get_clientsession(hass),
        "partial": False,
    }


async def test_repair_picks_area(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    partial_entry: MockConfigEntry,
    partial_meteoalert: MagicMock,
) -> None:
    """Test picking an area renames the entry and confirms the name."""
    await _setup(hass, partial_entry)
    entity_id = hass.states.get(ENTITY_ID).entity_id

    client, data = await _open_area_form(hass, hass_client, partial_entry)
    assert data["step_id"] == "pick_area"
    assert data["description_placeholders"] == {
        "title": "Rogaland",
        "province": "Rogaland",
        "version": "2027.7",
    }

    data = await process_repair_fix_flow(client, data["flow_id"], {CONF_PROVINCE: AREA})
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert partial_entry.data == {
        CONF_COUNTRY: "norway",
        CONF_PROVINCE: AREA,
        CONF_LANGUAGE: "en",
        CONF_PREVIOUS_PROVINCES: ["Rogaland"],
        CONF_PROVINCE_CONFIRMED: True,
    }
    assert partial_entry.unique_id == "norway_coast and fjords in rogaland_en"
    assert partial_entry.title == AREA
    assert partial_meteoalert.call_args.args == ("norway", AREA, "en")
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(partial_entry)) is None
    # The entity keeps its ID
    assert hass.states.get(entity_id).state == STATE_ON


async def test_repair_keeps_name(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    partial_entry: MockConfigEntry,
    partial_meteoalert: MagicMock,
) -> None:
    """Test keeping the name confirms it, so it no longer matches partially."""
    await _setup(hass, partial_entry)

    client, data = await _open_area_form(hass, hass_client, partial_entry)
    data = await process_repair_fix_flow(
        client, data["flow_id"], {CONF_PROVINCE: "Rogaland"}
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert partial_entry.data[CONF_PROVINCE] == "Rogaland"
    assert partial_entry.data[CONF_PROVINCE_CONFIRMED] is True
    assert CONF_PREVIOUS_PROVINCES not in partial_entry.data
    assert partial_meteoalert.call_args.kwargs == {
        "session": async_get_clientsession(hass),
        "partial": False,
    }
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(partial_entry)) is None

    # The reloaded client doesn't raise the issue again
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(partial_entry)) is None


async def test_repair_keeps_yaml_title(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    partial_entry: MockConfigEntry,
    partial_meteoalert: MagicMock,
) -> None:
    """Test an imported entry keeps its YAML name as its title."""
    partial_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(partial_entry, title="meteoalarm")
    await hass.config_entries.async_setup(partial_entry.entry_id)
    await hass.async_block_till_done()

    client, data = await _open_area_form(hass, hass_client, partial_entry)
    await process_repair_fix_flow(client, data["flow_id"], {CONF_PROVINCE: AREA})
    await hass.async_block_till_done()

    assert partial_entry.title == "meteoalarm"
    assert partial_entry.data[CONF_PROVINCE] == AREA


async def test_repair_keeps_yaml_title_of_region(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    partial_meteoalert: MagicMock,
) -> None:
    """Test an imported entry keeps its YAML name when it is the region's name."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        title="Rogaland",
        unique_id="norway_rogaland_en",
        data={CONF_COUNTRY: "norway", CONF_PROVINCE: "Rogaland", CONF_LANGUAGE: "en"},
    )
    await _setup(hass, entry)

    client, data = await _open_area_form(hass, hass_client, entry)
    await process_repair_fix_flow(client, data["flow_id"], {CONF_PROVINCE: AREA})
    await hass.async_block_till_done()

    assert entry.title == "Rogaland"
    assert entry.data[CONF_PROVINCE] == AREA


async def test_repair_area_already_configured(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    partial_entry: MockConfigEntry,
    partial_meteoalert: MagicMock,
) -> None:
    """Test the repair aborts when another entry already has the area."""
    MockConfigEntry(
        domain=DOMAIN,
        title=AREA,
        unique_id="norway_coast and fjords in rogaland_en",
        data={CONF_COUNTRY: "norway", CONF_PROVINCE: AREA, CONF_LANGUAGE: "en"},
    ).add_to_hass(hass)
    await _setup(hass, partial_entry)

    client, data = await _open_area_form(hass, hass_client, partial_entry)
    data = await process_repair_fix_flow(client, data["flow_id"], {CONF_PROVINCE: AREA})

    assert data["type"] == "abort"
    assert data["reason"] == "already_configured"
    assert partial_entry.data[CONF_PROVINCE] == "Rogaland"
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(partial_entry))


async def test_repair_entry_removed(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    partial_entry: MockConfigEntry,
    partial_meteoalert: MagicMock,
) -> None:
    """Test removing the entry drops its repair issue, and an open flow aborts."""
    await _setup(hass, partial_entry)
    client, data = await _open_area_form(hass, hass_client, partial_entry)

    await hass.config_entries.async_remove(partial_entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(partial_entry)) is None

    data = await process_repair_fix_flow(client, data["flow_id"], {CONF_PROVINCE: AREA})
    assert data["type"] == "abort"
    assert data["reason"] == "entry_removed"


region_changes = pytest.mark.parametrize(
    "new_data",
    [
        {CONF_COUNTRY: "norway", CONF_PROVINCE: "Oslo", CONF_LANGUAGE: "en"},
        {
            CONF_COUNTRY: "norway",
            CONF_LANGUAGE: "en",
            CONF_LATITUDE: LATITUDE,
            CONF_LONGITUDE: LONGITUDE,
            CONF_GEOCODES: GEOCODES,
        },
    ],
    ids=["region", "location"],
)


@region_changes
async def test_repair_region_changed(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    partial_entry: MockConfigEntry,
    partial_meteoalert: MagicMock,
    new_data: dict[str, Any],
) -> None:
    """Test an open flow aborts when the entry was reconfigured meanwhile."""
    await _setup(hass, partial_entry)
    client, data = await _open_area_form(hass, hass_client, partial_entry)

    hass.config_entries.async_update_entry(partial_entry, data=new_data)

    data = await process_repair_fix_flow(client, data["flow_id"], {CONF_PROVINCE: AREA})
    assert data["type"] == "abort"
    assert data["reason"] == "region_changed"
    assert partial_entry.data == new_data


@region_changes
async def test_repair_region_changed_while_loading(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    partial_entry: MockConfigEntry,
    partial_meteoalert: MagicMock,
    new_data: dict[str, Any],
) -> None:
    """Test the flow aborts when the issue it loaded was for another region."""
    await _setup(hass, partial_entry)
    hass.config_entries.async_update_entry(partial_entry, data=new_data)

    _, data = await _start_fix_flow(hass, hass_client, partial_entry)

    assert data["type"] == "abort"
    assert data["reason"] == "region_changed"


async def test_repair_region_case_changed(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    partial_entry: MockConfigEntry,
    partial_meteoalert: MagicMock,
) -> None:
    """Test the repair still opens when only the case of the name has changed."""
    await _setup(hass, partial_entry)
    hass.config_entries.async_update_entry(
        partial_entry, data={**partial_entry.data, CONF_PROVINCE: "ROGALAND"}
    )

    _, data = await _open_area_form(hass, hass_client, partial_entry)

    assert data["step_id"] == "pick_area"


async def test_repair_uses_home_location(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    partial_entry: MockConfigEntry,
    partial_meteoalert: MagicMock,
    mock_update_geocodes: AsyncMock,
) -> None:
    """Test the repair continues in the reconfigure flow with the home location."""
    hass.config.latitude = LATITUDE
    hass.config.longitude = LONGITUDE
    await _setup(hass, partial_entry)

    client, data = await _start_fix_flow(hass, hass_client, partial_entry)
    assert data["type"] == "menu"
    assert data["menu_options"] == ["pick_area", "home_location"]
    assert data["description_placeholders"] == {
        "title": "Rogaland",
        "province": "Rogaland",
        "version": "2027.7",
    }

    data = await process_repair_fix_flow(
        client, data["flow_id"], {"next_step_id": "home_location"}
    )
    assert data["type"] == "abort"
    assert data["reason"] == "reconfigure_started"
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["step_id"] == "location"
    assert flows[0]["context"]["source"] == SOURCE_RECONFIGURE
    assert flows[0]["context"]["entry_id"] == partial_entry.entry_id
    flow_id = flows[0]["flow_id"]
    assert data["next_flow"] == [FlowType.CONFIG_FLOW, flow_id]
    # Kept until the location is saved
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(partial_entry))
    assert partial_entry.data[CONF_PROVINCE] == "Rogaland"

    # The form starts with the entry's country and language, and home
    form = await hass.config_entries.flow.async_configure(flow_id)
    suggested = {
        key.schema: key.description["suggested_value"]
        for key in form["data_schema"].schema
    }
    assert suggested == {
        CONF_COUNTRY: "NO",
        CONF_LOCATION: {CONF_LATITUDE: LATITUDE, CONF_LONGITUDE: LONGITUDE},
        CONF_LANGUAGE: "en",
    }

    result = await hass.config_entries.flow.async_configure(flow_id, suggested)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert partial_entry.data == {
        CONF_COUNTRY: "norway",
        CONF_LANGUAGE: "en",
        CONF_LATITUDE: LATITUDE,
        CONF_LONGITUDE: LONGITUDE,
        CONF_GEOCODES: GEOCODES,
    }
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(partial_entry)) is None
    # The entity keeps its ID
    assert hass.states.get(ENTITY_ID).state == STATE_ON


@pytest.mark.parametrize("step", ["pick_area", "home_location"])
@region_changes
async def test_repair_region_changed_in_menu(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    partial_entry: MockConfigEntry,
    partial_meteoalert: MagicMock,
    new_data: dict[str, Any],
    step: str,
) -> None:
    """Test the repair aborts when the region changed while its menu was open."""
    await _setup(hass, partial_entry)
    client, data = await _start_fix_flow(hass, hass_client, partial_entry)

    hass.config_entries.async_update_entry(partial_entry, data=new_data)

    data = await process_repair_fix_flow(
        client, data["flow_id"], {"next_step_id": step}
    )
    assert data["type"] == "abort"
    assert data["reason"] == "region_changed"
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_repair_home_location_entry_disabled(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    partial_entry: MockConfigEntry,
    partial_meteoalert: MagicMock,
) -> None:
    """Test the repair aborts when the entry was disabled while its menu was open."""
    await _setup(hass, partial_entry)
    client, data = await _start_fix_flow(hass, hass_client, partial_entry)

    await hass.config_entries.async_set_disabled_by(
        partial_entry.entry_id, ConfigEntryDisabler.USER
    )

    data = await process_repair_fix_flow(
        client, data["flow_id"], {"next_step_id": "home_location"}
    )
    assert data["type"] == "abort"
    assert data["reason"] == "cannot_reconfigure"
    assert "next_flow" not in data
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(partial_entry))


def _create_issue_without_region(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Create an issue as saved before its data included the region."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        _issue_id(entry),
        data={"entry_id": entry.entry_id, "areas": AREA},
        is_fixable=True,
        is_persistent=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="partial_province",
        translation_placeholders={"province": "Rogaland"},
    )


async def test_repair_issue_without_region(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    partial_entry: MockConfigEntry,
    partial_meteoalert: MagicMock,
) -> None:
    """Test an older issue can be fixed while no warning updates it."""
    partial_meteoalert.return_value.partial_areas = []
    await _setup(hass, partial_entry)
    _create_issue_without_region(hass, partial_entry)

    client, data = await _open_area_form(hass, hass_client, partial_entry)
    assert data["step_id"] == "pick_area"

    data = await process_repair_fix_flow(client, data["flow_id"], {CONF_PROVINCE: AREA})
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert partial_entry.data[CONF_PROVINCE] == AREA


@region_changes
async def test_repair_issue_without_region_changed(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    partial_entry: MockConfigEntry,
    partial_meteoalert: MagicMock,
    new_data: dict[str, Any],
) -> None:
    """Test an open flow for an older issue aborts when the entry was reconfigured."""
    partial_meteoalert.return_value.partial_areas = []
    await _setup(hass, partial_entry)
    _create_issue_without_region(hass, partial_entry)
    client, data = await _open_area_form(hass, hass_client, partial_entry)
    assert data["step_id"] == "pick_area"

    hass.config_entries.async_update_entry(partial_entry, data=new_data)

    data = await process_repair_fix_flow(client, data["flow_id"], {CONF_PROVINCE: AREA})
    assert data["type"] == "abort"
    assert data["reason"] == "region_changed"


@region_changes
async def test_repair_issue_without_region_changed_while_loading(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    partial_entry: MockConfigEntry,
    partial_meteoalert: MagicMock,
    new_data: dict[str, Any],
) -> None:
    """Test an older issue's areas aren't offered for a region set while loading."""
    partial_meteoalert.return_value.partial_areas = []
    await _setup(hass, partial_entry)
    _create_issue_without_region(hass, partial_entry)
    get_platform = LazyIntegrationPlatforms.async_get_platform

    async def reconfigure_while_loading(
        platforms: LazyIntegrationPlatforms, domain: str
    ) -> Any:
        ir.async_delete_issue(hass, DOMAIN, _issue_id(partial_entry))
        hass.config_entries.async_update_entry(partial_entry, data=new_data)
        return await get_platform(platforms, domain)

    with patch.object(
        LazyIntegrationPlatforms,
        "async_get_platform",
        autospec=True,
        side_effect=reconfigure_while_loading,
    ):
        _, data = await _start_fix_flow(hass, hass_client, partial_entry)

    assert data["type"] == "abort"
    assert data["reason"] == "region_changed"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_yaml_import_skips_replaced_name(hass: HomeAssistant) -> None:
    """Test the YAML import doesn't add a name the repair has replaced."""
    MockConfigEntry(
        domain=DOMAIN,
        title="meteoalarm",
        unique_id="norway_coast and fjords in rogaland_en",
        data={
            CONF_COUNTRY: "norway",
            CONF_PROVINCE: AREA,
            CONF_LANGUAGE: "en",
            CONF_PREVIOUS_PROVINCES: ["Rogaland"],
            CONF_PROVINCE_CONFIRMED: True,
        },
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            CONF_COUNTRY: "Norway",
            CONF_PROVINCE: "rogaland ",
            CONF_LANGUAGE: "EN",
            CONF_NAME: "meteoalarm",
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
