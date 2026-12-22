"""Tests for how Apple Home recovers from changes that fail part way."""

from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest

from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.components.homekit import HomeKit
from homeassistant.components.homekit.const import (
    DATA_MANAGER,
    DOMAIN,
    ERR_PAUSED,
    MANAGEMENT_AUTO,
    MANAGEMENT_MANUAL,
    STATUS_RUNNING,
)
from homeassistant.components.homekit.manager import AppleHomeManager
from homeassistant.components.homekit.models import ChangeNotApplied
from homeassistant.components.homekit.store import STORAGE_KEY, AppleHomeStore
from homeassistant.const import CONF_NAME, EntityStateAttribute
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.entityfilter import (
    CONF_INCLUDE_DOMAINS,
    CONF_INCLUDE_ENTITY_GLOBS,
)
from homeassistant.util.file import WriteError

from .util import (
    AppleHomeClient,
    async_reconcile,
    async_set_up_apple_home,
    async_setup_homekit,
    bridged_entities,
    legacy_bridge,
    store_aids,
)

pytestmark = pytest.mark.usefixtures("mock_homekit_runtime")


@pytest.mark.parametrize(
    "other_filter",
    [
        pytest.param({CONF_INCLUDE_DOMAINS: ["light"]}, id="domain"),
        pytest.param({CONF_INCLUDE_ENTITY_GLOBS: ["light.*"]}, id="glob"),
    ],
)
async def test_sharing_off_while_the_state_is_missing_keeps_it_off(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
    other_filter: dict[str, list[str]],
) -> None:
    """Test a light switched off while it has no state stays off every bridge.

    Only one bridge shares it, but the rules of the other one pick it too.
    """
    first = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    second = legacy_bridge("Second", 21064, other_filter)
    first.add_to_hass(hass)
    second.add_to_hass(hass)
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)
    entity_id = entity_registry.async_get_or_create(
        "light", "demo", "lamp", suggested_object_id="lamp"
    ).entity_id
    hass.states.async_set(entity_id, "on")
    await async_reconcile(hass, freezer)
    manager = hass.data[DATA_MANAGER]
    assert len(manager.bridges_sharing(entity_id)) == 1
    hass.states.async_remove(entity_id)
    await async_reconcile(hass, freezer)

    await ws_client.command(
        type="homekit/entity/share", entity_id=entity_id, share=False
    )
    hass.states.async_set(entity_id, "on")
    await async_reconcile(hass, freezer)

    for entry in (first, second):
        assert manager.rules_for(entry.entry_id).names_never(entity_id)
        assert entity_id not in bridged_entities(hass, entry.entry_id)
    await hass.config_entries.async_reload(second.entry_id)
    await async_reconcile(hass, freezer)
    assert entity_id not in bridged_entities(hass, second.entry_id)

    await ws_client.command(
        type="homekit/entity/share", entity_id=entity_id, share=True
    )
    await async_reconcile(hass, freezer)

    assert len(manager.bridges_sharing(entity_id)) == 1
    assert entity_id in bridged_entities(hass, manager.bridges_sharing(entity_id)[0])


async def test_pausing_and_resuming_finish_after_failing(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test Apple Home pauses and resumes only once saved, and a retry finishes it."""
    bridge_id = await async_set_up_apple_home(hass, "recommended")
    entry = hass.config_entries.async_get_entry(bridge_id)
    assert entry is not None
    manager = hass.data[DATA_MANAGER]
    assert entry.runtime_data.homekit.status == STATUS_RUNNING

    with (
        patch.object(AppleHomeStore, "async_save", side_effect=WriteError("Disk")),
        pytest.raises(WriteError),
    ):
        await manager.async_set_enabled(False)

    assert not manager.paused
    assert entry.runtime_data.homekit.status == STATUS_RUNNING

    reload = hass.config_entries.async_reload
    with (
        patch.object(
            hass.config_entries,
            "async_reload",
            side_effect=[RuntimeError("Interrupted"), reload],
        ),
        pytest.raises(RuntimeError),
    ):
        await manager.async_set_enabled(False)

    assert manager.paused
    assert hass_storage[STORAGE_KEY]["data"]["paused"]
    assert entry.runtime_data.homekit.status == STATUS_RUNNING

    await manager.async_set_enabled(False)
    await hass.async_block_till_done()

    assert entry.runtime_data.homekit.status != STATUS_RUNNING

    with (
        patch.object(AppleHomeStore, "async_save", side_effect=WriteError("Disk")),
        pytest.raises(WriteError),
    ):
        await manager.async_set_enabled(True)

    assert manager.paused
    assert entry.runtime_data.homekit.status != STATUS_RUNNING

    await manager.async_set_enabled(True)
    await hass.async_block_till_done()

    assert not manager.paused
    assert entry.runtime_data.homekit.status == STATUS_RUNNING


async def test_taking_over_changes_nothing_when_saving_fails(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a takeover that cannot save leaves the bridges as they were.

    Trying again merges the bridges, and the climate entity that moves keeps
    its accessory then.
    """
    hass.states.async_set("light.lamp", "on")
    hass.states.async_set("switch.pump", "on")
    hass.states.async_set(
        "climate.office",
        "cool",
        {
            EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.FAN_MODE,
            "fan_modes": ["low", "high"],
            "hvac_modes": ["off", "cool", "heat"],
        },
    )
    first = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    second = legacy_bridge(
        "Second", 21064, {CONF_INCLUDE_DOMAINS: ["switch", "climate"]}
    )
    first.add_to_hass(hass)
    second.add_to_hass(hass)
    store_aids(hass_storage, second, {"climate.office": 2})
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)
    manager = hass.data[DATA_MANAGER]
    bridges = {
        entry_id: list(entities) for entry_id, entities in manager.data.bridges.items()
    }
    target = await manager.async_aid_storage(first.entry_id)
    assert manager.async_preview_management(MANAGEMENT_AUTO).removed_bridges == [
        second.entry_id
    ]

    with (
        patch.object(AppleHomeStore, "async_save", side_effect=WriteError("Disk")),
        pytest.raises(WriteError),
    ):
        await manager.async_set_management(MANAGEMENT_AUTO)

    assert manager.data.management == MANAGEMENT_MANUAL
    assert manager.data.bridges == bridges
    assert target.get_accessory_type("climate.office") is None
    assert "switch.pump" in bridged_entities(hass, second.entry_id)

    await manager.async_set_management(
        MANAGEMENT_AUTO,
        manager.management_preview_token(
            manager.async_preview_management(MANAGEMENT_AUTO)
        ),
    )
    await async_reconcile(hass, freezer)

    assert manager.data.management == MANAGEMENT_AUTO
    assert hass.config_entries.async_get_entry(second.entry_id) is None
    assert {"light.lamp", "switch.pump", "climate.office"} <= bridged_entities(
        hass, first.entry_id
    )
    assert target.get_accessory_type("climate.office") == "thermostat"


async def test_taking_over_is_refused_when_paused_while_it_waits(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test the bridges stay as they are when paused before a takeover starts."""
    first = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    second = legacy_bridge("Second", 21064, {CONF_INCLUDE_DOMAINS: ["switch"]})
    first.add_to_hass(hass)
    second.add_to_hass(hass)
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)
    manager = hass.data[DATA_MANAGER]

    async with manager.lock:
        take_over = hass.async_create_task(
            manager.async_set_management(MANAGEMENT_AUTO)
        )
        await manager.async_set_enabled(False)

    with pytest.raises(ChangeNotApplied) as err:
        await take_over
    assert err.value.reason == ERR_PAUSED
    assert manager.data.management == MANAGEMENT_MANUAL
    assert set(manager.data.bridges) == {first.entry_id, second.entry_id}


async def test_removing_a_bridge_that_did_not_convert_shows_option_conflicts(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the option conflicts are asked about once a broken bridge is deleted.

    They wait for every bridge to convert, and a deleted one never does.
    """
    hass.states.async_set("light.lamp", "on")
    first = legacy_bridge(
        "First",
        21063,
        {CONF_INCLUDE_DOMAINS: ["light"]},
        {"light.lamp": {CONF_NAME: "Desk"}},
    )
    second = legacy_bridge(
        "Second",
        21064,
        {CONF_INCLUDE_DOMAINS: ["light"]},
        {"light.lamp": {CONF_NAME: "Reading"}},
    )
    broken = legacy_bridge("Broken", 21065, {CONF_INCLUDE_DOMAINS: ["switch"]})
    for entry in (first, second, broken):
        entry.add_to_hass(hass)
    paired = AppleHomeManager._async_paired

    async def _fail_broken(manager: AppleHomeManager, entry: Any) -> list[str]:
        if entry is broken:
            raise ValueError("Broken")
        return await paired(manager, entry)

    with patch.object(AppleHomeManager, "_async_paired", _fail_broken):
        await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)
    manager = hass.data[DATA_MANAGER]
    assert len(manager.bridges_sharing("light.lamp")) == 2
    assert not manager.option_conflicts

    await hass.config_entries.async_remove(broken.entry_id)
    await async_reconcile(hass, freezer)

    assert manager.option_conflicts == {"light.lamp": [first.entry_id, second.entry_id]}
    assert issue_registry.async_get_issue(DOMAIN, "option_conflict_light.lamp")


async def test_entity_options_reach_the_bridge_after_a_failed_reload(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test sending the same options again applies them when reloading failed."""
    hass.states.async_set("light.lamp", "on")
    bridge_id = await async_set_up_apple_home(hass, "recommended")
    entry = hass.config_entries.async_get_entry(bridge_id)
    assert entry is not None
    homekit = entry.runtime_data.homekit

    def _name() -> str:
        assert homekit.bridge is not None
        return next(
            accessory.display_name
            for accessory in homekit.bridge.accessories.values()
            if accessory.entity_id == "light.lamp"
        )

    command = {
        "type": "homekit/entity_config/update",
        "entity_id": "light.lamp",
        "changes": {CONF_NAME: "Reading"},
    }
    with patch.object(
        HomeKit, "async_reload_accessories", side_effect=RuntimeError("Busy")
    ):
        await ws_client.command(**command)

    assert _name() != "Reading"

    await ws_client.command(**command)
    await hass.async_block_till_done()

    assert _name() == "Reading"
    with patch.object(HomeKit, "async_reload_accessories") as reload:
        await ws_client.command(**command)
    reload.assert_not_called()
