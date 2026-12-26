"""Test the HomeKit repairs."""

import asyncio
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.homekit.const import (
    CONF_ENTITY_CONFIG,
    CONF_FILTER,
    CONF_STREAM_SOURCE,
    DATA_MANAGER,
    DOMAIN,
    STATUS_STOPPED,
)
from homeassistant.components.homekit.manager import AppleHomeManager
from homeassistant.components.homekit.models import EntryNotCreated
from homeassistant.components.homekit.rules import Rules
from homeassistant.const import ATTR_CODE, CONF_NAME, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.entityfilter import CONF_INCLUDE_ENTITIES
from homeassistant.setup import async_setup_component

from .util import (
    AppleHomeClient,
    async_reconcile,
    async_set_up_apple_home,
    async_setup_homekit,
    bridged_entities,
)

pytestmark = pytest.mark.usefixtures("mock_homekit_runtime")


@pytest.mark.parametrize(
    ("choice", "always", "entities"),
    [
        pytest.param("keep", ["light.lamp"], {"light.lamp"}, id="keep"),
        pytest.param("remove", [], set(), id="remove"),
    ],
)
async def test_no_longer_matches_repair(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    ws_client: AppleHomeClient,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    choice: str,
    always: list[str],
    entities: set[str],
) -> None:
    """Test the repair keeps a moved entity as an exception, or removes it."""
    kitchen = area_registry.async_create("Kitchen")
    garden = area_registry.async_create("Garden")
    lamp = entity_registry.async_get_or_create(
        "light", "demo", "1", suggested_object_id="lamp"
    )
    entity_registry.async_update_entity(lamp.entity_id, area_id=kitchen.id)
    hass.states.async_set(lamp.entity_id, "on")
    assert await async_setup_component(hass, "repairs", {})
    await async_setup_homekit(hass)
    bridge_id = await async_set_up_apple_home(hass, "empty")
    await ws_client.command(
        type="homekit/rules/update",
        rules=Rules(areas=frozenset({kitchen.id})).as_dict(),
    )
    assert bridged_entities(hass, bridge_id) == {"light.lamp"}
    entity_registry.async_update_entity(lamp.entity_id, area_id=garden.id)
    await async_reconcile(hass, freezer)

    issue_id = f"no_longer_matches_{bridge_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)
    assert data["type"] == "menu"
    assert data["description_placeholders"]["entities"] == "- lamp (light.lamp)"

    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"next_step_id": choice}
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert bridged_entities(hass, bridge_id) == entities
    assert (await ws_client.overview())["rules"]["always"] == always
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.usefixtures("bridge_size")
async def test_new_bridge_repair_shows_code(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    ws_client: AppleHomeClient,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the repair for an added bridge shows its pairing code."""
    for index in range(3):
        hass.states.async_set(f"light.lamp_{index}", "on")
    assert await async_setup_component(hass, "repairs", {})
    await async_setup_homekit(hass)
    await async_set_up_apple_home(hass, "recommended")
    await async_reconcile(hass, freezer)
    new_bridge = (await ws_client.overview())["bridges"][1]["entry_id"]
    issue_id = f"new_bridge_to_pair_{new_bridge}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    # Nothing raises it again after a restart
    assert issue.is_persistent

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)
    assert data["step_id"] == "confirm"
    placeholders = data["description_placeholders"]
    assert placeholders["bridge"] == "Golden Gate bridge"
    assert len(placeholders["code"]) == 10
    assert placeholders["qr_code"].startswith("![QR code](/api/homekit/pairingqr?")

    # It stays until the bridge is paired, as nothing raises it again
    data = await process_repair_fix_flow(client, data["flow_id"], json={})
    assert data["type"] == "form"
    assert data["errors"] == {"base": "not_paired"}
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    entry = hass.config_entries.async_get_entry(new_bridge)
    assert entry is not None
    entry.runtime_data.homekit.driver.state.paired_clients[uuid4()] = b"key"
    data = await process_repair_fix_flow(client, data["flow_id"], json={})
    assert data["type"] == "create_entry"


@pytest.mark.usefixtures("bridge_size")
async def test_new_bridge_repair_while_bridge_not_running(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    ws_client: AppleHomeClient,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the repair says so when the added bridge has no code, and stays."""
    for index in range(3):
        hass.states.async_set(f"light.lamp_{index}", "on")
    assert await async_setup_component(hass, "repairs", {})
    await async_setup_homekit(hass)
    await async_set_up_apple_home(hass, "recommended")
    await async_reconcile(hass, freezer)
    new_bridge = (await ws_client.overview())["bridges"][1]["entry_id"]
    entry = hass.config_entries.async_get_entry(new_bridge)
    assert entry is not None
    entry.runtime_data.homekit.status = STATUS_STOPPED
    issue_id = f"new_bridge_to_pair_{new_bridge}"

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)

    assert data["type"] == "abort"
    assert data["reason"] == "not_running"
    assert issue_registry.async_get_issue(DOMAIN, issue_id)


async def _setup_with_new_lock(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> str:
    """Set up Apple Home with a lock, then add a second one."""
    hass.states.async_set("lock.front_door", "locked")
    assert await async_setup_component(hass, "repairs", {})
    await async_setup_homekit(hass)
    await async_set_up_apple_home(hass, "empty")
    await async_reconcile(hass, freezer)

    hass.states.async_set("lock.back_door", "locked", {"friendly_name": "Back door"})
    await async_reconcile(hass, freezer)
    return "new_accessory_lock.back_door"


async def test_new_accessory_repair_adds_it(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    ws_client: AppleHomeClient,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new lock raises a repair that pairs it on its own."""
    issue_id = await _setup_with_new_lock(hass, freezer)
    # Locks there when Apple Home was set up are only suggested
    assert not issue_registry.async_get_issue(DOMAIN, "new_accessory_lock.front_door")
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_key == "new_accessory"
    assert issue.translation_placeholders == {"name": "Back door"}

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)
    assert data["type"] == "menu"
    assert data["menu_options"] == ["add", "ignore"]

    started = asyncio.Event()
    wait_running = AppleHomeManager.async_wait_running

    async def _wait_running(manager: AppleHomeManager, entry_id: str) -> None:
        await started.wait()
        await wait_running(manager, entry_id)

    with patch.object(AppleHomeManager, "async_wait_running", _wait_running):
        data = await process_repair_fix_flow(
            client, data["flow_id"], json={"next_step_id": "add"}
        )
        # Shown while the accessory starts and gets its code
        assert data["type"] == "progress"
        assert data["progress_action"] == "adding"
        started.set()
        await hass.async_block_till_done()
    resp = await client.get(f"/api/repairs/issues/fix/{data['flow_id']}")
    data = await resp.json()
    assert data["step_id"] == "pair"
    assert len(data["description_placeholders"]["code"]) == 10
    data = await process_repair_fix_flow(client, data["flow_id"], json={})
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    overview = await ws_client.overview()
    assert [acc["entity_id"] for acc in overview["accessories"]] == ["lock.back_door"]
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_new_accessory_repair_when_it_was_paired_meanwhile(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the repair shows no code for an accessory paired while it was open."""
    issue_id = await _setup_with_new_lock(hass, freezer)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)
    started = asyncio.Event()
    wait_running = AppleHomeManager.async_wait_running

    async def _paired_meanwhile(manager: AppleHomeManager, entry_id: str) -> bool:
        await started.wait()
        running = await wait_running(manager, entry_id)
        entry = hass.config_entries.async_get_entry(entry_id)
        entry.runtime_data.homekit.driver.state.paired_clients[uuid4()] = b"key"
        return running

    with patch.object(AppleHomeManager, "async_wait_running", _paired_meanwhile):
        data = await process_repair_fix_flow(
            client, data["flow_id"], json={"next_step_id": "add"}
        )
        assert data["type"] == "progress"
        started.set()
        await hass.async_block_till_done()
    resp = await client.get(f"/api/repairs/issues/fix/{data['flow_id']}")
    data = await resp.json()

    assert data["type"] == "abort"
    assert data["reason"] == "already_paired"


async def test_new_accessory_repair_when_it_does_not_start(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the repair says so when the accessory did not start in time."""
    issue_id = await _setup_with_new_lock(hass, freezer)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)

    with (
        patch("homeassistant.components.homekit.HomeKit.async_start"),
        patch.object(AppleHomeManager, "async_wait_running", return_value=False),
    ):
        data = await process_repair_fix_flow(
            client, data["flow_id"], json={"next_step_id": "add"}
        )

    assert data["type"] == "abort"
    assert data["reason"] == "not_running"
    # Which the abort asks to check
    assert "did not start in time" in caplog.text


async def test_new_accessory_repair_while_switched_off(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    ws_client: AppleHomeClient,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new lock is not added while Apple Home is switched off."""
    issue_id = await _setup_with_new_lock(hass, freezer)
    await ws_client.command(type="homekit/set_enabled", enabled=False)

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)
    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"next_step_id": "add"}
    )

    assert data["type"] == "abort"
    assert data["reason"] == "paused"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert issue_registry.async_get_issue(DOMAIN, issue_id)


@pytest.mark.parametrize(
    ("reason", "abort"),
    [
        pytest.param("option_conflict", "option_conflict", id="option_conflict"),
        pytest.param("paused", "paused", id="switched_off_meanwhile"),
        pytest.param("not_created", "cannot_add", id="other"),
    ],
)
async def test_new_accessory_repair_tells_why_it_was_not_added(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    reason: str,
    abort: str,
) -> None:
    """Test the repair says why the accessory was not added when the user can act."""
    issue_id = await _setup_with_new_lock(hass, freezer)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)

    with patch.object(
        AppleHomeManager,
        "async_create_accessory_entry",
        side_effect=EntryNotCreated(reason),
    ):
        data = await process_repair_fix_flow(
            client, data["flow_id"], json={"next_step_id": "add"}
        )

    assert data["type"] == "abort"
    assert data["reason"] == abort
    assert f"Could not add lock.back_door to Apple Home: {reason}" in caplog.text


async def test_new_accessory_repair_ignore(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    ws_client: AppleHomeClient,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test ignoring a new lock stops suggesting it, and it does not come back."""
    issue_id = await _setup_with_new_lock(hass, freezer)

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)
    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"next_step_id": "ignore"}
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    overview = await ws_client.overview()
    assert overview["accessories"] == []
    assert overview["suggestions"] == [
        {"entity_id": "lock.front_door", "reason": "not_shared"}
    ]
    # Not even when it comes back, for example after a restart of its integration
    hass.states.async_remove("lock.back_door")
    await async_reconcile(hass, freezer)
    hass.states.async_set("lock.back_door", "locked")
    await async_reconcile(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_new_accessory_repair_clears_when_added_elsewhere(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the repair goes away when the lock is added from the Apple Home page."""
    issue_id = await _setup_with_new_lock(hass, freezer)

    await ws_client.command(
        type="homekit/accessory/create",
        entity_id="lock.back_door",
    )

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_no_longer_matches_repair_acts_on_what_it_showed(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    ws_client: AppleHomeClient,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test removing takes off only the entities the repair showed.

    One that stopped matching while it was open is asked about next.
    """
    kitchen = area_registry.async_create("Kitchen")
    garden = area_registry.async_create("Garden")
    lamps = [
        entity_registry.async_get_or_create(
            "light", "demo", object_id, suggested_object_id=object_id
        )
        for object_id in ("lamp", "spot")
    ]
    for lamp in lamps:
        entity_registry.async_update_entity(lamp.entity_id, area_id=kitchen.id)
        hass.states.async_set(lamp.entity_id, "on")
    assert await async_setup_component(hass, "repairs", {})
    await async_setup_homekit(hass)
    bridge_id = await async_set_up_apple_home(hass, "empty")
    await ws_client.command(
        type="homekit/rules/update",
        rules=Rules(areas=frozenset({kitchen.id})).as_dict(),
    )
    entity_registry.async_update_entity("light.lamp", area_id=garden.id)
    await async_reconcile(hass, freezer)
    issue_id = f"no_longer_matches_{bridge_id}"
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)
    assert data["description_placeholders"]["entities"] == "- lamp (light.lamp)"
    entity_registry.async_update_entity("light.spot", area_id=garden.id)
    await async_reconcile(hass, freezer)

    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"next_step_id": "remove"}
    )
    await hass.async_block_till_done()

    assert data["type"] == "menu"
    assert data["description_placeholders"]["entities"] == "- spot (light.spot)"
    assert bridged_entities(hass, bridge_id) == {"light.spot"}
    assert hass.data[DATA_MANAGER].no_longer_matching == {bridge_id: {"light.spot"}}
    assert issue_registry.async_get_issue(DOMAIN, issue_id)


async def test_no_longer_matches_repair_for_a_deleted_bridge(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    ws_client: AppleHomeClient,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the repair ends quietly when its bridge was deleted while it was open."""
    kitchen = area_registry.async_create("Kitchen")
    lamp = entity_registry.async_get_or_create(
        "light", "demo", "1", suggested_object_id="lamp"
    )
    entity_registry.async_update_entity(lamp.entity_id, area_id=kitchen.id)
    hass.states.async_set(lamp.entity_id, "on")
    assert await async_setup_component(hass, "repairs", {})
    await async_setup_homekit(hass)
    bridge_id = await async_set_up_apple_home(hass, "empty")
    await ws_client.command(
        type="homekit/rules/update",
        rules=Rules(areas=frozenset({kitchen.id})).as_dict(),
    )
    entity_registry.async_update_entity(lamp.entity_id, area_id=None)
    await async_reconcile(hass, freezer)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, f"no_longer_matches_{bridge_id}")
    await hass.config_entries.async_remove(bridge_id)
    await hass.async_block_till_done()

    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"next_step_id": "remove"}
    )

    assert data["type"] == "create_entry"


async def test_new_accessory_repair_for_an_entity_gone(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test adding an entity gone while the repair was open says it could not."""
    issue_id = await _setup_with_new_lock(hass, freezer)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)
    hass.states.async_remove("lock.back_door")

    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"next_step_id": "add"}
    )

    assert data["type"] == "abort"
    assert data["reason"] == "cannot_add"
    assert "Could not add lock.back_door to Apple Home: it no longer exists" in (
        caplog.text
    )


async def test_new_accessory_repair_ignore_after_a_rename(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test ignoring a lock renamed while the repair was open ignores no old ID."""
    issue_id = await _setup_with_new_lock(hass, freezer)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)
    hass.states.async_remove("lock.back_door")

    await process_repair_fix_flow(
        client, data["flow_id"], json={"next_step_id": "ignore"}
    )

    assert hass.data[DATA_MANAGER].data.dismissed_suggestions == set()


async def test_new_accessory_repair_ignore_while_it_has_no_state(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test ignoring a lock whose integration is reloading still ignores it."""
    issue_id = await _setup_with_new_lock(hass, freezer)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)
    hass.states.async_remove("lock.back_door")
    entity_registry.async_get_or_create(
        "lock", "test", "back_door", suggested_object_id="back_door"
    )

    await process_repair_fix_flow(
        client, data["flow_id"], json={"next_step_id": "ignore"}
    )

    assert hass.data[DATA_MANAGER].data.dismissed_suggestions == {"lock.back_door"}


async def test_option_conflict_repair(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test choosing which bridge's options an entity uses everywhere."""
    hass.states.async_set("light.kitchen", "on")
    first, second = (
        MockConfigEntry(
            domain=DOMAIN,
            title=name,
            data={CONF_NAME: name, CONF_PORT: port},
            options={
                CONF_FILTER: {CONF_INCLUDE_ENTITIES: ["light.kitchen"]},
                CONF_ENTITY_CONFIG: entity_config,
            },
        )
        for name, port, entity_config in (
            ("First", 21063, {"light.kitchen": {CONF_NAME: "Lamp"}}),
            ("Second", 21064, {"light.kitchen": {CONF_NAME: "Kitchen"}}),
        )
    )
    first.add_to_hass(hass)
    second.add_to_hass(hass)
    assert await async_setup_component(hass, "repairs", {})
    await async_setup_homekit(hass)
    issue_id = "option_conflict_light.kitchen"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)
    assert data["step_id"] == "choose"
    assert data["description_placeholders"]["entries"] == (
        "- First: name: Lamp\n- Second: name: Kitchen"
    )
    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"entry_id": second.entry_id}
    )

    assert data["type"] == "create_entry"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    manager = hass.data[DATA_MANAGER]
    for entry in (first, second):
        assert manager.entity_config_for(entry.entry_id)["light.kitchen"] == {
            CONF_NAME: "Kitchen"
        }


@pytest.mark.parametrize(
    ("entity_id", "state", "first_options", "second_options", "entries"),
    [
        pytest.param(
            "lock.front_door",
            "locked",
            {ATTR_CODE: "1234"},
            {ATTR_CODE: "4321"},
            "- First: code: ••••\n- Second: code: ••••",
            id="code",
        ),
        pytest.param(
            "camera.porch",
            "idle",
            {CONF_STREAM_SOURCE: "rtsp://user:secret@porch.local"},
            {},
            "- First: stream_source: ••••\n- Second: -",
            id="stream_source",
        ),
    ],
)
async def test_option_conflict_repair_hides_secrets(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    entity_id: str,
    state: str,
    first_options: dict[str, Any],
    second_options: dict[str, Any],
    entries: str,
) -> None:
    """Test the repair tells apart settings without showing a code or stream source."""
    hass.states.async_set(entity_id, state)
    for name, port, options in (
        ("First", 21063, first_options),
        ("Second", 21064, second_options),
    ):
        MockConfigEntry(
            domain=DOMAIN,
            title=name,
            data={CONF_NAME: name, CONF_PORT: port},
            options={
                CONF_FILTER: {CONF_INCLUDE_ENTITIES: [entity_id]},
                CONF_ENTITY_CONFIG: {entity_id: options},
            },
        ).add_to_hass(hass)
    assert await async_setup_component(hass, "repairs", {})
    await async_setup_homekit(hass)

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, f"option_conflict_{entity_id}")

    assert data["description_placeholders"]["entries"] == entries


async def test_option_conflict_repair_without_a_removed_bridge(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test choosing a bridge removed while the repair was open shows the choices again."""
    hass.states.async_set("light.kitchen", "on")
    entries = [
        MockConfigEntry(
            domain=DOMAIN,
            title=name,
            data={CONF_NAME: name, CONF_PORT: port},
            options={
                CONF_FILTER: {CONF_INCLUDE_ENTITIES: ["light.kitchen"]},
                CONF_ENTITY_CONFIG: {"light.kitchen": {CONF_NAME: lamp}},
            },
        )
        for name, port, lamp in (
            ("First", 21063, "Lamp"),
            ("Second", 21064, "Kitchen"),
            ("Third", 21065, "Light"),
        )
    ]
    for entry in entries:
        entry.add_to_hass(hass)
    assert await async_setup_component(hass, "repairs", {})
    await async_setup_homekit(hass)
    issue_id = "option_conflict_light.kitchen"
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)

    await hass.config_entries.async_remove(entries[2].entry_id)
    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"entry_id": entries[2].entry_id}
    )

    assert data["type"] == "form"
    assert data["errors"] == {"base": "entry_removed"}
    assert data["description_placeholders"]["entries"] == (
        "- First: name: Lamp\n- Second: name: Kitchen"
    )
    manager = hass.data[DATA_MANAGER]
    assert manager.entity_config_for(entries[0].entry_id)["light.kitchen"] == {
        CONF_NAME: "Lamp"
    }
    assert manager.entity_config_for(entries[1].entry_id)["light.kitchen"] == {
        CONF_NAME: "Kitchen"
    }


async def test_option_conflict_repair_with_one_bridge_left(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test the repair ends when all but one of its bridges were removed meanwhile."""
    hass.states.async_set("light.kitchen", "on")
    entries = [
        MockConfigEntry(
            domain=DOMAIN,
            title=name,
            data={CONF_NAME: name, CONF_PORT: port},
            options={
                CONF_FILTER: {CONF_INCLUDE_ENTITIES: ["light.kitchen"]},
                CONF_ENTITY_CONFIG: {"light.kitchen": {CONF_NAME: lamp}},
            },
        )
        for name, port, lamp in (
            ("First", 21063, "Lamp"),
            ("Second", 21064, "Kitchen"),
        )
    ]
    for entry in entries:
        entry.add_to_hass(hass)
    assert await async_setup_component(hass, "repairs", {})
    await async_setup_homekit(hass)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, "option_conflict_light.kitchen")

    await hass.config_entries.async_remove(entries[1].entry_id)
    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"entry_id": entries[0].entry_id}
    )

    assert data["type"] == "abort"
    assert data["reason"] == "resolved"
