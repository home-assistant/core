"""Test the repairs of the Hikvision integration."""

import asyncio
from collections.abc import Callable
import json
import threading
from typing import Any
from unittest.mock import MagicMock, patch
import uuid

from aiohttp.test_utils import TestClient
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator
import requests

from homeassistant.components.hikvision import repairs
from homeassistant.components.hikvision.const import (
    CONF_CONFIRMED_ID,
    CONF_DECLINED,
    CONF_RANDOM_ID,
    CONF_RECORDER,
    CONF_STABLE_ID,
    DOMAIN,
)
from homeassistant.components.hikvision.identity import (
    _channel_in,
    async_link_entity,
    declined_copy,
)
from homeassistant.components.hikvision.repairs import LEAVE_UNCHANGED
from homeassistant.config_entries import (
    ConfigEntryDisabler,
    ConfigEntryState,
    OperationNotAllowed,
)
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_USERNAME,
    STATE_UNAVAILABLE,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import TEST_USERNAME

MOTION = "_Motion_1"
LINE_CROSSING = "_Line Crossing_1"
DERIVED = uuid.uuid5(uuid.NAMESPACE_OID, "DS-2CD2143G0-I20200101AAWR123456789")
TAMPER = "_Tamper Detection_1"


class Earlier:
    """The identities of a camera registered under earlier made-up IDs."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: MockConfigEntry,
        rests: tuple[str, ...],
        with_devices: bool,
    ) -> None:
        """Register two copies of each, as two setups of older versions did."""
        self.made_up = [str(uuid.uuid4()) for _ in range(2)]
        entity_registry = er.async_get(hass)
        device_registry = dr.async_get(hass)
        self.devices = [
            device_registry.async_get_or_create(
                config_entry_id=entry.entry_id, identifiers={(DOMAIN, made_up)}
            )
            for made_up in self.made_up
            if with_devices
        ]
        self.entities = {
            rest: [
                entity_registry.async_get_or_create(
                    Platform.BINARY_SENSOR,
                    DOMAIN,
                    f"{made_up}{rest}",
                    config_entry=entry,
                    device_id=self.devices[index].id if with_devices else None,
                )
                for index, made_up in enumerate(self.made_up)
            ]
            for rest in rests
        }


@pytest.fixture
async def own_id(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> str:
    """Return the made-up ID the entry was created with."""
    assert await async_setup_component(hass, "repairs", {})
    own = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    # pyHik before 0.5.1 makes up another one at each connection.
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    return own


def _register_ties(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entry: MockConfigEntry,
    rests: tuple[str, ...] = (MOTION,),
    with_devices: bool = True,
) -> Earlier:
    """Register earlier identities that share their date of creation."""
    now = dt_util.utcnow()
    freezer.move_to("2024-01-01T00:00:00+00:00")
    earlier = Earlier(hass, entry, rests, with_devices)
    # Back to now: the client's access token is from now.
    freezer.move_to(now)
    return earlier


async def _set_up_with_ties(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entry: MockConfigEntry,
    rests: tuple[str, ...] = (MOTION,),
) -> Earlier:
    """Register tied earlier identities, then set the entry up."""
    earlier = _register_ties(hass, freezer, entry, rests)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return earlier


def _registries(
    hass: HomeAssistant, entry: MockConfigEntry
) -> tuple[dict[str, set[tuple[str, str]]], dict[str, str]]:
    """Return the identifiers of the entry's devices and its entities' unique IDs."""
    return (
        {
            device.id: set(device.identifiers)
            for device in dr.async_entries_for_config_entry(
                dr.async_get(hass), entry.entry_id
            )
        },
        {
            entity.entity_id: entity.unique_id
            for entity in er.async_entries_for_config_entry(
                er.async_get(hass), entry.entry_id
            )
        },
    )


def _current_device(hass: HomeAssistant, entry: MockConfigEntry) -> dr.DeviceEntry:
    """Return the device the setup registered under the entry's ID."""
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, str(entry.unique_id)), entry.entry_id
    )
    assert device is not None
    return device


def _current_entity(hass: HomeAssistant, entry: MockConfigEntry, rest: str) -> str:
    """Return the entity the setup registered under the entry's ID."""
    entity_id = er.async_get(hass).async_get_entity_id(
        Platform.BINARY_SENSOR, DOMAIN, f"{entry.unique_id}{rest}"
    )
    assert entity_id is not None
    return entity_id


def _current_entity_id(hass: HomeAssistant, entry: MockConfigEntry, rest: str) -> str:
    """Return the registry ID of the entity the setup registered under the entry's ID."""
    return er.async_get(hass).async_get(_current_entity(hass, entry, rest)).id


_ANOTHER_DERIVED = uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:another")


def _issue_id(entry: MockConfigEntry) -> str:
    return f"ambiguous_identities_{entry.entry_id}"


@pytest.mark.usefixtures("own_id")
async def test_an_earlier_device_and_entity_are_kept(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the chosen earlier device and entity take the place of the current ones.

    The device the setup registered is removed, after its entities move to the
    kept one; the entity it registered is removed, and the kept one gets its
    unique ID, with its own entity ID.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    own = str(mock_config_entry.unique_id)
    current_device = _current_device(hass, mock_config_entry)
    current_entity = _current_entity(hass, mock_config_entry, MOTION)
    kept_device, other_device = earlier.devices[1], earlier.devices[0]
    kept_entity, other_entity = earlier.entities[MOTION][1], earlier.entities[MOTION][0]

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    assert data["step_id"] == "choose_device"
    assert data["description_placeholders"]["name"] == mock_config_entry.title
    flow_id = data["flow_id"]
    data = await process_repair_fix_flow(client, flow_id, json={"keep": kept_device.id})
    assert data["step_id"] == "choose_entity"
    assert data["description_placeholders"]["current"].endswith(f"({current_entity})")
    data = await process_repair_fix_flow(client, flow_id, json={"keep": kept_entity.id})
    assert data["type"] == "create_entry"
    await hass.async_block_till_done()

    assert device_registry.async_get(current_device.id) is None
    assert device_registry.async_get(kept_device.id).identifiers == {(DOMAIN, own)}
    assert device_registry.async_get(other_device.id).identifiers == {
        (DOMAIN, earlier.made_up[0])
    }
    assert entity_registry.async_get(current_entity) is None
    kept = entity_registry.async_get(kept_entity.entity_id)
    assert kept.unique_id == f"{own}{MOTION}"
    assert kept.device_id == kept_device.id
    assert entity_registry.async_get(other_entity.entity_id).unique_id == (
        f"{earlier.made_up[0]}{MOTION}"
    )
    # The entry was reloaded: the kept entity is the camera's motion sensor now.
    assert hass.states.get(kept_entity.entity_id).state != STATE_UNAVAILABLE
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry)) is None


@pytest.mark.usefixtures("own_id")
async def test_a_chosen_entity_is_kept_whatever_the_kept_device_makes_of_it(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the entity chosen is kept once the devices are, by its registry ID.

    Keeping a device can change what an entity on it counts as, such as a channel's
    once the device holding it is the camera: it is not looked for again.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    own = str(mock_config_entry.unique_id)
    current_entity = _current_entity(hass, mock_config_entry, MOTION)
    kept_entity = earlier.entities[MOTION][1]
    devices_kept: list[bool] = []
    move = repairs.async_move_device
    group = repairs.async_earlier_entities

    def _move(*args: Any) -> None:
        move(*args)
        devices_kept.append(True)

    def _group(*args: Any) -> dict[tuple[str, str], list[er.RegistryEntry]]:
        # None found once a device is kept.
        return {} if devices_kept else group(*args)

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.devices[1].id}
    )
    with (
        patch.object(repairs, "async_move_device", _move),
        patch.object(repairs, "async_earlier_entities", _group),
    ):
        data = await process_repair_fix_flow(
            client, flow_id, json={"keep": kept_entity.id}
        )
        await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert devices_kept
    assert entity_registry.async_get(current_entity) is None
    assert entity_registry.async_get(kept_entity.entity_id).unique_id == (
        f"{own}{MOTION}"
    )


async def test_a_copy_under_the_derived_id_can_be_kept(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    own_id: str,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the copy a setup with pyHik 0.5.1 registered is offered, and kept.

    It is under the stable ID pyHik derives, the one the device gives now.
    """
    derived = uuid.uuid5(uuid.NAMESPACE_OID, "DS-2CD2143G0-I20200101AAWR123456789")
    mock_hikcamera.return_value.get_id = derived
    made_up = (str(uuid.uuid4()), str(derived))
    devices = [
        device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, old_id)}
        )
        for old_id in made_up
    ]
    entities = [
        entity_registry.async_get_or_create(
            Platform.BINARY_SENSOR,
            DOMAIN,
            f"{old_id}{MOTION}",
            config_entry=mock_config_entry,
            device_id=device.id,
        )
        for old_id, device in zip(made_up, devices, strict=True)
    ]
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    assert data["step_id"] == "choose_device"
    options = {
        option["value"]
        for option in data["data_schema"][0]["selector"]["select"]["options"]
    }
    assert {device.id for device in devices} <= options
    data = await process_repair_fix_flow(client, flow_id, json={"keep": devices[1].id})
    assert data["step_id"] == "choose_entity"
    data = await process_repair_fix_flow(client, flow_id, json={"keep": entities[1].id})
    assert data["type"] == "create_entry"
    await hass.async_block_till_done()

    assert device_registry.async_get(devices[1].id).identifiers == {(DOMAIN, own_id)}
    kept = entity_registry.async_get(entities[1].entity_id)
    assert kept.unique_id == f"{own_id}{MOTION}"
    assert kept.device_id == devices[1].id


@pytest.mark.usefixtures("own_id")
async def test_keeping_the_ones_set_up_now_changes_nothing(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the default choice, the ones the setup registered, changes nothing."""
    await _set_up_with_ties(hass, freezer, mock_config_entry)
    before = _registries(hass, mock_config_entry)

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(
        client, flow_id, json={"keep": _current_device(hass, mock_config_entry).id}
    )
    data = await process_repair_fix_flow(
        client,
        flow_id,
        json={"keep": _current_entity_id(hass, mock_config_entry, MOTION)},
    )
    assert data["type"] == "create_entry"
    await hass.async_block_till_done()

    assert _registries(hass, mock_config_entry) == before
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry)) is None


def _keep_current_device(
    hass: HomeAssistant, entry: MockConfigEntry, earlier: Earlier
) -> str:
    return _current_device(hass, entry).id


def _keep_earlier_device(
    hass: HomeAssistant, entry: MockConfigEntry, earlier: Earlier
) -> str:
    return earlier.devices[0].id


def _keep_current_entity(
    hass: HomeAssistant, entry: MockConfigEntry, earlier: Earlier
) -> str:
    return _current_entity_id(hass, entry, MOTION)


def _keep_earlier_entity(
    hass: HomeAssistant, entry: MockConfigEntry, earlier: Earlier
) -> str:
    return earlier.entities[MOTION][0].id


def _remove_nothing(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    pass


def _remove_current_entity(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    er.async_get(hass).async_remove(_current_entity(hass, entry, MOTION))


def _remove_current_ones(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    _remove_current_entity(hass, entry)
    dr.async_get(hass).async_remove_device(_current_device(hass, entry).id)


type _Keep = Callable[[HomeAssistant, MockConfigEntry, Earlier], str]


@pytest.mark.usefixtures("own_id")
@pytest.mark.parametrize(
    ("keep_device", "keep_entity", "remove", "first_unload"),
    [
        (_keep_current_device, _keep_current_entity, _remove_nothing, []),
        (_keep_earlier_device, _keep_current_entity, _remove_nothing, [True]),
        (_keep_current_device, _keep_earlier_entity, _remove_nothing, [True]),
        # Nothing holds the entry's ID any more: the earlier one takes it. Removing
        # a device removes its entities.
        (_keep_earlier_device, _keep_earlier_entity, _remove_current_ones, [True]),
        (_keep_current_device, _keep_earlier_entity, _remove_current_entity, [True]),
    ],
    ids=[
        "keep_current",
        "keep_earlier_device",
        "keep_earlier_entity",
        "current_ones_removed",
        "current_entity_removed",
    ],
)
async def test_the_entry_is_unloaded_before_what_it_uses_is_replaced(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    keep_device: _Keep,
    keep_entity: _Keep,
    remove: Callable[[HomeAssistant, MockConfigEntry], None],
    first_unload: list[bool],
) -> None:
    """Test the entry is unloaded first only when an answer replaces something.

    Keeping the current device and entity needs no unload, nor any reload.
    ``first_unload`` is whether nothing was replaced yet at the first unload, if
    there is one.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    device_answer = keep_device(hass, mock_config_entry, earlier)
    entity_answer = keep_entity(hass, mock_config_entry, earlier)
    remove(hass, mock_config_entry)
    before = _registries(hass, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": device_answer})
    unload = hass.config_entries.async_unload
    seen: list[bool] = []

    async def unload_and_look(entry_id: str, **kwargs: Any) -> bool:
        # Whether nothing was replaced yet when the entry is unloaded.
        seen.append(_registries(hass, mock_config_entry) == before)
        return await unload(entry_id, **kwargs)

    with patch.object(hass.config_entries, "async_unload", unload_and_look):
        data = await process_repair_fix_flow(
            client, flow_id, json={"keep": entity_answer}
        )
        await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert seen[:1] == first_unload
    assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("own_id")
async def test_the_choices_show_names_and_keep_the_current_one_by_default(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test each choice shows its name, and the one set up now is the default."""
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    device_registry.async_update_device(earlier.devices[0].id, name="Old camera")
    entity_registry.async_update_entity(
        earlier.entities[MOTION][0].entity_id, name="Old motion"
    )
    current_device = _current_device(hass, mock_config_entry)
    client = await hass_client()

    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    [field, same] = data["data_schema"]
    assert field["default"] == current_device.id
    # Optional, and off to start with: each one is asked about.
    assert same["name"] == "same_for_the_rest"
    assert same["default"] is False
    labels = {
        option["value"]: option["label"]
        for option in field["selector"]["select"]["options"]
    }
    assert labels[earlier.devices[0].id] == "Old camera"
    # The description names the first earlier copy.
    first = field["selector"]["select"]["options"][0]
    assert data["description_placeholders"]["device"] == first["label"]

    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"keep": current_device.id}
    )
    [field, _] = data["data_schema"]
    assert field["default"] == _current_entity_id(hass, mock_config_entry, MOTION)
    labels = {
        option["value"]: option["label"]
        for option in field["selector"]["select"]["options"]
    }
    entity = earlier.entities[MOTION][0]
    assert labels[entity.id] == f"Old motion ({entity.entity_id})"
    first = field["selector"]["select"]["options"][0]
    assert data["description_placeholders"]["entity"] == first["label"]


@pytest.mark.usefixtures("own_id")
async def test_a_repair_of_a_setup_that_left_platforms_needs_a_restart(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a failed setup whose platforms stay is not repaired until a restart.

    Their entities are still running, and no setup can replace them.
    """
    _register_ties(hass, freezer, mock_config_entry)
    with (
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            side_effect=ConfigEntryNotReady("busy"),
        ),
        patch.object(hass.config_entries, "async_unload_platforms", return_value=False),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    before = _registries(hass, mock_config_entry)
    client = await hass_client()

    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))

    assert data["type"] == "abort"
    assert data["reason"] == "restart_required"
    assert _registries(hass, mock_config_entry) == before


@pytest.mark.usefixtures("own_id")
async def test_a_repair_whose_entry_lost_its_id_ends(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an entry with no ID left has nothing its identities are made from."""
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=None)

    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"keep": earlier.devices[0].id}
    )

    assert data["type"] == "abort"
    assert data["reason"] == "entry_removed"


@pytest.mark.usefixtures("own_id")
async def test_a_repair_left_halfway_changes_nothing(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test nothing is changed until every question is answered.

    Here the user keeps earlier ones for the device and the first entity, then
    leaves the repair: the current entities keep running, and the issue stays.
    """
    earlier = await _set_up_with_ties(
        hass, freezer, mock_config_entry, rests=(MOTION, LINE_CROSSING)
    )
    before = _registries(hass, mock_config_entry)

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": earlier.devices[0].id})
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
    )
    assert data["step_id"] == "choose_entity"
    await hass.async_block_till_done()

    assert _registries(hass, mock_config_entry) == before
    current = _current_entity(hass, mock_config_entry, MOTION)
    assert hass.states.get(current).state != STATE_UNAVAILABLE
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))


@pytest.mark.usefixtures("own_id")
async def test_the_copies_of_one_setup_are_kept_for_the_rest(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test one answer can keep the copies of its setup for the rest.

    An NVR can have hundreds of copies: only those that setup has none of are
    still asked about.
    """
    earlier = await _set_up_with_ties(
        hass, freezer, mock_config_entry, rests=(MOTION, LINE_CROSSING, TAMPER)
    )
    # Of another setup than the second one.
    entity_registry.async_remove(earlier.entities[TAMPER][1].entity_id)
    other = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{uuid.uuid4()}{TAMPER}",
        config_entry=mock_config_entry,
    )
    own = str(mock_config_entry.unique_id)
    client = await hass_client()

    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    data = await process_repair_fix_flow(
        client,
        data["flow_id"],
        json={"keep": earlier.devices[1].id, "same_for_the_rest": True},
    )
    # The setup has no copy of this one: it is still asked about.
    [field, _] = data["data_schema"]
    assert {option["value"] for option in field["selector"]["select"]["options"]} >= {
        earlier.entities[TAMPER][0].id,
        other.id,
    }
    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"keep": earlier.entities[TAMPER][0].id}
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert {
        rest: entity_registry.async_get(entities[index].entity_id).unique_id
        for rest, entities, index in (
            (MOTION, earlier.entities[MOTION], 1),
            (LINE_CROSSING, earlier.entities[LINE_CROSSING], 1),
            (TAMPER, earlier.entities[TAMPER], 0),
        )
    } == {rest: f"{own}{rest}" for rest in (MOTION, LINE_CROSSING, TAMPER)}


@pytest.mark.usefixtures("own_id")
async def test_a_device_of_several_setups_keeps_no_setup_for_the_rest(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a device that holds the identifiers of several setups keeps none.

    It is of neither: the copies of one would be kept without asking.
    """
    earlier = _register_ties(hass, freezer, mock_config_entry, (MOTION,))
    other = str(uuid.uuid4())
    device_registry.async_update_device(
        earlier.devices[1].id,
        new_identifiers={*earlier.devices[1].identifiers, (DOMAIN, other)},
    )
    # Each of its setups has a copy to keep for the rest.
    entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{other}{MOTION}",
        config_entry=mock_config_entry,
        device_id=earlier.devices[1].id,
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client()

    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    assert data["step_id"] == "choose_device"
    data = await process_repair_fix_flow(
        client,
        data["flow_id"],
        json={"keep": earlier.devices[1].id, "same_for_the_rest": True},
    )

    assert data["type"] == "form"
    assert data["step_id"] == "choose_entity"


@pytest.mark.usefixtures("own_id")
async def test_a_device_of_several_setups_ends_the_same_for_the_rest(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test choosing a device of several setups for the rest ends an earlier choice.

    The user chose this answer for the rest: the setup chosen before would keep
    the copies of the next questions without asking.
    """
    earlier = _register_ties(hass, freezer, mock_config_entry)
    # Channel copies: of the first setup, and of it and another.
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{earlier.made_up[0]}_1")},
        model="NVR channel",
    )
    several = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={
            (DOMAIN, f"{earlier.made_up[0]}_2"),
            (DOMAIN, f"{uuid.uuid4()}_1"),
        },
        model="NVR channel",
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client()

    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    data = await process_repair_fix_flow(
        client,
        data["flow_id"],
        json={"keep": earlier.devices[1].id, "same_for_the_rest": True},
    )
    # The second setup has no channel copy: asked about.
    assert data["step_id"] == "choose_earlier_device"
    data = await process_repair_fix_flow(
        client,
        data["flow_id"],
        json={"keep": several.id, "same_for_the_rest": True},
    )

    # Not kept by the second setup's copy without asking.
    assert data["type"] == "form"
    assert data["step_id"] == "choose_entity"


@pytest.mark.usefixtures("own_id")
async def test_a_current_device_of_several_setups_keeps_none_for_the_rest(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the current device, holding identifiers of other setups, keeps none.

    As one that took over a copy holding several: choosing it for the rest would
    keep the current copies without asking.
    """
    await _set_up_with_ties(hass, freezer, mock_config_entry)
    current = _current_device(hass, mock_config_entry)
    device_registry.async_update_device(
        current.id,
        new_identifiers={*current.identifiers, (DOMAIN, str(uuid.uuid4()))},
    )
    client = await hass_client()

    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    assert data["step_id"] == "choose_device"
    data = await process_repair_fix_flow(
        client,
        data["flow_id"],
        json={"keep": current.id, "same_for_the_rest": True},
    )

    assert data["type"] == "form"
    assert data["step_id"] == "choose_entity"


@pytest.mark.usefixtures("own_id")
async def test_a_copy_found_meanwhile_is_asked_about_despite_the_same_for_the_rest(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a question answered by "the same for the rest" is asked if it changed.

    The choice covered the copies seen then: kept again by it, a copy found while
    the repair is open would be declined without being seen.
    """
    earlier = await _set_up_with_ties(
        hass, freezer, mock_config_entry, rests=(MOTION, LINE_CROSSING, TAMPER)
    )
    # Of another setup than the second one: asked about.
    entity_registry.async_remove(earlier.entities[TAMPER][1].entity_id)
    entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{uuid.uuid4()}{TAMPER}",
        config_entry=mock_config_entry,
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    data = await process_repair_fix_flow(
        client,
        data["flow_id"],
        json={"keep": earlier.devices[1].id, "same_for_the_rest": True},
    )
    found = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{uuid.uuid4()}{LINE_CROSSING}",
        config_entry=mock_config_entry,
    )

    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"keep": earlier.entities[TAMPER][0].id}
    )

    assert data["type"] == "form"
    [field, _] = data["data_schema"]
    assert found.id in {
        option["value"] for option in field["selector"]["select"]["options"]
    }


@pytest.mark.usefixtures("own_id")
async def test_a_device_asked_again_for_another_setup_decides_the_rest_anew(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the copies "the same for the rest" kept follow a choice made again.

    The device is asked again, as a setup found a copy of it: chosen for another
    setup, the copies of the first are no longer the ones the user chose.
    """
    earlier = await _set_up_with_ties(
        hass, freezer, mock_config_entry, rests=(MOTION, TAMPER)
    )
    # The first setup has no copy of this one: it is asked about.
    entity_registry.async_remove(earlier.entities[TAMPER][0].entity_id)
    entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{uuid.uuid4()}{TAMPER}",
        config_entry=mock_config_entry,
    )
    own = str(mock_config_entry.unique_id)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    data = await process_repair_fix_flow(
        client,
        flow_id,
        json={"keep": earlier.devices[0].id, "same_for_the_rest": True},
    )
    assert data["step_id"] == "choose_earlier_entity"
    # Found meanwhile: the device is asked again before finishing.
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, str(uuid.uuid4()))},
    )
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[TAMPER][1].id}
    )
    assert data["step_id"] == "choose_device"

    data = await process_repair_fix_flow(
        client,
        flow_id,
        json={"keep": earlier.devices[1].id, "same_for_the_rest": True},
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert (
        entity_registry.async_get(earlier.entities[MOTION][1].entity_id).unique_id
        == f"{own}{MOTION}"
    )


@pytest.mark.usefixtures("own_id")
async def test_a_device_of_several_setups_asked_again_decides_the_rest_anew(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the copies "the same for the rest" kept are asked again after none.

    Chosen again, for the rest, a device of several setups gives none: the copies
    the first choice kept are no longer the ones the user chose.
    """
    earlier = await _set_up_with_ties(
        hass, freezer, mock_config_entry, rests=(MOTION, TAMPER)
    )
    # The first setup has no copy of this one: it is asked about.
    entity_registry.async_remove(earlier.entities[TAMPER][0].entity_id)
    entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{uuid.uuid4()}{TAMPER}",
        config_entry=mock_config_entry,
    )
    device_registry.async_update_device(
        earlier.devices[1].id,
        new_identifiers={*earlier.devices[1].identifiers, (DOMAIN, str(uuid.uuid4()))},
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    data = await process_repair_fix_flow(
        client,
        flow_id,
        json={"keep": earlier.devices[0].id, "same_for_the_rest": True},
    )
    assert data["step_id"] == "choose_earlier_entity"
    # Found meanwhile: the device is asked again before finishing.
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, str(uuid.uuid4()))},
    )
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[TAMPER][1].id}
    )
    assert data["step_id"] == "choose_device"

    data = await process_repair_fix_flow(
        client,
        flow_id,
        json={"keep": earlier.devices[1].id, "same_for_the_rest": True},
    )

    assert data["type"] == "form"
    [field, _] = data["data_schema"]
    assert {option["value"] for option in field["selector"]["select"]["options"]} >= {
        entity.id for entity in earlier.entities[MOTION]
    }


@pytest.mark.usefixtures("own_id")
async def test_copies_of_a_device_are_told_apart(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    area_registry: ar.AreaRegistry,
) -> None:
    """Test each device to choose from has its own label: name, area, ID."""
    earlier = _register_ties(hass, freezer, mock_config_entry)
    area = area_registry.async_create("Garage")
    device_registry.async_update_device(
        earlier.devices[0].id, name_by_user="Driveway", area_id=area.id
    )
    device_registry.async_update_device(earlier.devices[1].id, name_by_user="Driveway")
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    # The one set up now has the same name, and no area either.
    current = _current_device(hass, mock_config_entry)
    device_registry.async_update_device(current.id, name_by_user="Driveway")

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))

    (keep, _) = data["data_schema"]
    labels = {
        option["value"]: option["label"]
        for option in keep["selector"]["select"]["options"]
    }
    assert labels == {
        earlier.devices[0].id: "Driveway (Garage)",
        earlier.devices[1].id: f"Driveway [{earlier.devices[1].id[:8]}]",
        current.id: f"Driveway [{current.id[:8]}]",
    }


@pytest.mark.usefixtures("own_id")
async def test_only_what_still_has_copies_is_asked(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an entity whose earlier copies were deleted is not asked about."""
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    for entity in earlier.entities[MOTION]:
        entity_registry.async_remove(entity.entity_id)

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    assert data["step_id"] == "choose_device"
    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"keep": earlier.devices[0].id}
    )

    assert data["type"] == "create_entry"
    await hass.async_block_till_done()


@pytest.mark.usefixtures("own_id")
async def test_a_sole_earlier_copy_is_kept_without_asking(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a copy left alone, with nothing under the entry's ID, takes its place.

    The user removed the ones set up now and all but one earlier copy.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    own = str(mock_config_entry.unique_id)
    entity_registry.async_remove(_current_entity(hass, mock_config_entry, MOTION))
    entity_registry.async_remove(earlier.entities[MOTION][0].entity_id)
    device_registry.async_remove_device(_current_device(hass, mock_config_entry).id)
    device_registry.async_remove_device(earlier.devices[0].id)

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    assert data["type"] == "create_entry"
    await hass.async_block_till_done()

    survivor = earlier.entities[MOTION][1]
    assert entity_registry.async_get(survivor.entity_id).unique_id == f"{own}{MOTION}"
    assert device_registry.async_get(earlier.devices[1].id).identifiers == {
        (DOMAIN, own)
    }
    # Reloaded: the survivor is the camera's motion sensor again.
    assert hass.states.get(survivor.entity_id).state != STATE_UNAVAILABLE


@pytest.mark.usefixtures("own_id")
async def test_questions_added_while_the_repair_is_open_are_asked(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a setup that adds questions meanwhile does not have them dropped.

    Finishing the repair removes the issue, and the next setups do not ask again.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    added = _register_ties(
        hass, freezer, mock_config_entry, rests=(TAMPER,), with_devices=False
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await process_repair_fix_flow(client, flow_id, json={"keep": earlier.devices[0].id})
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
    )
    assert data["step_id"] == "choose_earlier_entity"
    options = {
        option["value"]
        for option in data["data_schema"][0]["selector"]["select"]["options"]
    }
    assert options == {entity.id for entity in added.entities[TAMPER]}
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": added.entities[TAMPER][0].id}
    )
    assert data["type"] == "create_entry"
    await hass.async_block_till_done()


@pytest.mark.usefixtures("own_id")
async def test_a_kept_entity_takes_the_device_of_the_one_it_replaces(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a kept entity is on the camera's device, though no setup moves it.

    The camera no longer has the sensor, so the reload does not set it up.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    current = entity_registry.async_get(
        _current_entity(hass, mock_config_entry, MOTION)
    )
    mock_hikcamera.return_value.current_event_states = {"Line Crossing": [(False, 1)]}

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(
        client, flow_id, json={"keep": _current_device(hass, mock_config_entry).id}
    )
    await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
    )
    await hass.async_block_till_done()

    kept = entity_registry.async_get(earlier.entities[MOTION][0].entity_id)
    assert kept.device_id == current.device_id


@pytest.mark.usefixtures("own_id")
async def test_an_entity_disabled_by_the_replaced_device_stays_disabled(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test an entity of a disabled device that is replaced stays disabled.

    It moves to the chosen device, which is not disabled.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    current_device = _current_device(hass, mock_config_entry)
    device_registry.async_update_device(
        current_device.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    current = _current_entity(hass, mock_config_entry, MOTION)
    assert (
        entity_registry.async_get(current).disabled_by
        is er.RegistryEntryDisabler.DEVICE
    )

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": earlier.devices[0].id})
    data = await process_repair_fix_flow(
        client,
        flow_id,
        json={"keep": entity_registry.async_get(current).id},
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    kept = entity_registry.async_get(current)
    assert kept.device_id == earlier.devices[0].id
    assert kept.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.usefixtures("own_id")
async def test_another_integrations_entity_moved_is_tracked_by_this_entry(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a move of another integration's entity writes nothing to its entry.

    Its device disabled it, and it moves with the replaced device: the move is
    recorded by this entry, and given back from it.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    other_entry = MockConfigEntry(domain="other_integration", data={"kept": True})
    other_entry.add_to_hass(hass)
    current_device = _current_device(hass, mock_config_entry)
    other = entity_registry.async_get_or_create(
        Platform.SENSOR,
        "other_integration",
        "other-sensor",
        config_entry=other_entry,
        device_id=current_device.id,
    )
    device_registry.async_update_device(
        current_device.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    assert entity_registry.async_get(other.entity_id).disabled_by is (
        er.RegistryEntryDisabler.DEVICE
    )
    current = _current_entity(hass, mock_config_entry, MOTION)

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": earlier.devices[0].id})
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": entity_registry.async_get(current).id}
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert dict(other_entry.data) == {"kept": True}
    assert entity_registry.async_get(other.entity_id).device_id == (
        earlier.devices[0].id
    )


@pytest.mark.usefixtures("own_id")
async def test_a_chosen_entity_disabled_by_its_device_stays_disabled(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a chosen entity of a disabled earlier device stays disabled.

    It takes the device of the one it replaces, which is not disabled.
    """
    earlier = _register_ties(hass, freezer, mock_config_entry)
    device_registry.async_update_device(
        earlier.devices[0].id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    chosen = earlier.entities[MOTION][0]
    assert (
        entity_registry.async_get(chosen.entity_id).disabled_by
        is er.RegistryEntryDisabler.DEVICE
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    current_device = _current_device(hass, mock_config_entry)

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": current_device.id})
    data = await process_repair_fix_flow(client, flow_id, json={"keep": chosen.id})
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    kept = entity_registry.async_get(chosen.entity_id)
    assert kept.unique_id == f"{mock_config_entry.unique_id}{MOTION}"
    assert kept.device_id == current_device.id
    assert kept.disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def _set_up_an_unconfirmed_entry(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    entry: MockConfigEntry,
) -> er.RegistryEntry:
    """Set up an older entry whose ID may be the device's own, with a derived ID.

    Nothing shows its ID was made up. Return its motion sensor.
    """
    assert await async_setup_component(hass, "repairs", {})
    stored = str(uuid.uuid4())
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, unique_id=stored)
    motion = er.async_get(hass).async_get_or_create(
        Platform.BINARY_SENSOR, DOMAIN, f"{stored}{MOTION}", config_entry=entry
    )
    mock_hikcamera.return_value.get_id = DERIVED
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return motion


async def test_a_device_that_may_not_be_the_entrys_is_confirmed_first(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an older entry whose ID may be the device's own waits for a confirmation.

    A device that replaced the one it was for, giving a derived ID, would take its
    entities. Confirmed, the entry is set up, and keeps them.
    """
    motion = await _set_up_an_unconfirmed_entry(hass, mock_hikcamera, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    issue_id = f"unconfirmed_id_{mock_config_entry.entry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)
    assert data["step_id"] == "confirm"

    data = await process_repair_fix_flow(client, data["flow_id"], json={})
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert not issue_registry.async_get_issue(DOMAIN, issue_id)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.data[CONF_RANDOM_ID] is True
    # The derived ID, checked again at the next setup.
    assert mock_config_entry.data[CONF_CONFIRMED_ID] == str(DERIVED)
    kept = entity_registry.async_get(motion.entity_id)
    assert kept.unique_id == motion.unique_id

    # The device gives its own ID again, the entry's: it was not made up.
    mock_hikcamera.return_value.get_id = mock_config_entry.unique_id
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.data[CONF_RANDOM_ID] is False
    assert CONF_CONFIRMED_ID not in mock_config_entry.data
    assert entity_registry.async_get(motion.entity_id).unique_id == motion.unique_id


async def test_copies_under_the_derived_id_do_not_settle_a_confirmation(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test copies under the stable ID the device gives do not settle its origin.

    A setup with pyHik 0.5.1 registered them for the device at the address: a
    camera that replaced the entry's, whose own UUID the entry's ID can be, as well.
    """
    assert await async_setup_component(hass, "repairs", {})
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, unique_id=str(uuid.uuid4())
    )
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, str(DERIVED))},
    )
    mock_hikcamera.return_value.get_id = DERIVED

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert CONF_RANDOM_ID not in mock_config_entry.data
    assert issue_registry.async_get_issue(
        DOMAIN, f"unconfirmed_id_{mock_config_entry.entry_id}"
    )


async def test_another_derived_id_than_the_recorded_one_is_confirmed_first(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an entry with a made-up ID waits when the device gives another stable ID.

    Another device at its address would take its devices and entities. Confirmed,
    the entry is set up, keeps them, and records the stable ID given now.
    """
    assert await async_setup_component(hass, "repairs", {})
    own = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=own,
        data={
            **mock_config_entry.data,
            CONF_RANDOM_ID: True,
            CONF_STABLE_ID: str(uuid.uuid5(uuid.NAMESPACE_OID, "the-first-serial")),
        },
    )
    motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR, DOMAIN, f"{own}{MOTION}", config_entry=mock_config_entry
    )
    mock_hikcamera.return_value.get_id = DERIVED

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    issue_id = f"unconfirmed_id_{mock_config_entry.entry_id}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue.translation_key == "changed_device"
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)
    data = await process_repair_fix_flow(client, data["flow_id"], json={})
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.data[CONF_STABLE_ID] == str(DERIVED)
    assert entity_registry.async_get(motion.entity_id).unique_id == motion.unique_id


@pytest.mark.parametrize(
    ("camera_id", "state", "asked"),
    [
        pytest.param(
            uuid.uuid5(uuid.NAMESPACE_OID, "the-first-serial"),
            ConfigEntryState.LOADED,
            False,
            id="same",
        ),
        # From a device that gives neither a serial number nor a MAC address: not
        # the one recorded.
        pytest.param(uuid.uuid4(), ConfigEntryState.SETUP_ERROR, True, id="random"),
    ],
)
async def test_the_recorded_stable_id_needs_no_confirmation(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    camera_id: uuid.UUID,
    state: ConfigEntryState,
    asked: bool,
) -> None:
    """Test an entry with a made-up ID is set up with the stable ID it recorded.

    Not with a random one, which the user confirms first.
    """
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=str(uuid.uuid4()),
        data={
            **mock_config_entry.data,
            CONF_RANDOM_ID: True,
            CONF_STABLE_ID: str(uuid.uuid5(uuid.NAMESPACE_OID, "the-first-serial")),
        },
    )
    mock_hikcamera.return_value.get_id = camera_id

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is state
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"unconfirmed_id_{mock_config_entry.entry_id}"
        )
        is not None
    ) is asked


async def test_a_random_answer_does_not_settle_a_confirmation(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a random made-up ID does not show the entry's ID was made up.

    The entry's ID can be a device's own UUID, and a camera that replaced it, at
    its address, can give a random made-up one: it would take its devices and
    entities.
    """
    await _set_up_an_unconfirmed_entry(hass, mock_hikcamera, mock_config_entry)
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert CONF_RANDOM_ID not in mock_config_entry.data
    assert issue_registry.async_get_issue(
        DOMAIN, f"unconfirmed_id_{mock_config_entry.entry_id}"
    )


@pytest.mark.parametrize(
    ("answer", "recorded"),
    [
        # Its own ID: the entry records that its ID was not made up.
        pytest.param("stored", False, id="own_id"),
        # Another device's own ID: nothing to confirm, nor to record.
        pytest.param("DS-OTHER0000000000000", None, id="another_device"),
    ],
)
async def test_a_confirmation_left_open_while_a_setup_settles_it_ends(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    answer: str,
    recorded: bool | None,
) -> None:
    """Test a confirmation submitted after a setup had nothing to confirm ends.

    It must not record that the ID was made up: the reauthentication would then
    take any device.
    """
    await _set_up_an_unconfirmed_entry(hass, mock_hikcamera, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(
        client, DOMAIN, f"unconfirmed_id_{mock_config_entry.entry_id}"
    )
    mock_hikcamera.return_value.get_id = {"stored": mock_config_entry.unique_id}.get(
        answer, answer
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    data = await process_repair_fix_flow(client, data["flow_id"], json={})

    assert data["type"] == "abort"
    assert data["reason"] == "already_finished"
    assert mock_config_entry.data.get(CONF_RANDOM_ID) is recorded


async def test_a_confirmation_waits_for_a_setup_that_is_connecting(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a confirmation submitted while a setup connects waits for its end.

    The device can answer with the entry's ID as its own: recorded first, the
    confirmation would hide it, and the reauthentication would take any device.
    """
    await _set_up_an_unconfirmed_entry(hass, mock_hikcamera, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(
        client, DOMAIN, f"unconfirmed_id_{mock_config_entry.entry_id}"
    )
    camera = mock_hikcamera.return_value
    camera.get_id = mock_config_entry.unique_id
    started, release = threading.Event(), threading.Event()

    def _connect(*args: object) -> MagicMock:
        started.set()
        release.wait(5)
        return camera

    mock_hikcamera.side_effect = _connect
    reload = hass.async_create_task(
        hass.config_entries.async_reload(mock_config_entry.entry_id)
    )
    assert await hass.async_add_executor_job(started.wait, 5)
    submit = hass.async_create_task(
        process_repair_fix_flow(client, data["flow_id"], json={})
    )
    for _ in range(50):
        await asyncio.sleep(0.01)
        if submit.done():
            break
    release.set()
    await reload
    data = await submit

    assert data["type"] == "abort"
    assert data["reason"] == "already_finished"
    assert mock_config_entry.data[CONF_RANDOM_ID] is False
    assert mock_config_entry.state is ConfigEntryState.LOADED


async def test_a_confirmation_waiting_for_an_entry_removed_meanwhile_ends(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a confirmation that waited for a setup ends if the entry was removed."""
    await _set_up_an_unconfirmed_entry(hass, mock_hikcamera, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(
        client, DOMAIN, f"unconfirmed_id_{mock_config_entry.entry_id}"
    )
    camera = mock_hikcamera.return_value
    started, release = threading.Event(), threading.Event()

    def _connect(*args: object) -> MagicMock:
        started.set()
        release.wait(5)
        return camera

    mock_hikcamera.side_effect = _connect
    reload = hass.async_create_task(
        hass.config_entries.async_reload(mock_config_entry.entry_id)
    )
    assert await hass.async_add_executor_job(started.wait, 5)
    remove = hass.async_create_task(
        hass.config_entries.async_remove(mock_config_entry.entry_id)
    )
    await asyncio.sleep(0)
    submit = hass.async_create_task(
        process_repair_fix_flow(client, data["flow_id"], json={})
    )
    for _ in range(50):
        await asyncio.sleep(0.01)
        if submit.done():
            break
    release.set()
    await reload
    await remove
    data = await submit

    assert data["type"] == "abort"
    assert data["reason"] == "entry_removed"


@pytest.mark.parametrize(
    ("confirmed", "other", "recorded"),
    [
        pytest.param(
            str(DERIVED),
            _ANOTHER_DERIVED,
            str(_ANOTHER_DERIVED),
            id="another_derived_id",
        ),
        # Confirmed with a random ID, which nothing checks: the first derived one.
        pytest.param(
            True, _ANOTHER_DERIVED, str(_ANOTHER_DERIVED), id="first_derived_id"
        ),
        # pyHik derives one from any serial number or MAC address: a device that
        # reports neither is another one.
        pytest.param(str(DERIVED), uuid.uuid4(), True, id="random_id"),
    ],
)
async def test_a_device_with_another_derived_id_than_confirmed_is_confirmed_again(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    confirmed: str | bool,
    other: uuid.UUID,
    recorded: str | bool,
) -> None:
    """Test a setup that gets another derived ID than confirmed waits for the user.

    Another device at the address would give one: it would take the entities.
    Confirmed, the new ID is recorded, and the entry set up.
    """
    motion = await _set_up_an_unconfirmed_entry(hass, mock_hikcamera, mock_config_entry)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            CONF_RANDOM_ID: True,
            CONF_CONFIRMED_ID: confirmed,
        },
    )
    mock_hikcamera.return_value.get_id = other
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    issue_id = f"unconfirmed_id_{mock_config_entry.entry_id}"
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert issue_registry.async_get_issue(DOMAIN, issue_id).translation_key == (
        "changed_device"
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)

    data = await process_repair_fix_flow(client, data["flow_id"], json={})
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.data[CONF_CONFIRMED_ID] == recorded
    assert entity_registry.async_get(motion.entity_id).unique_id == motion.unique_id


async def test_a_random_id_entry_asks_once_its_device_gives_another_derived_id(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an entry known to have a random ID learns the first derived ID.

    Never confirmed by the user: another derived ID later is confirmed first, as
    for an entry the user confirmed, and the confirmation replaces what was learned.
    """
    await _set_up_an_unconfirmed_entry(hass, mock_hikcamera, mock_config_entry)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_RANDOM_ID: True}
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.data[CONF_STABLE_ID] == str(DERIVED)
    assert CONF_CONFIRMED_ID not in mock_config_entry.data
    other = uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:another")
    mock_hikcamera.return_value.get_id = other
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    issue_id = f"unconfirmed_id_{mock_config_entry.entry_id}"
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert issue_registry.async_get_issue(DOMAIN, issue_id).translation_key == (
        "changed_device"
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, issue_id)

    data = await process_repair_fix_flow(client, data["flow_id"], json={})
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.data[CONF_CONFIRMED_ID] == str(other)
    # Recorded again by the setup the confirmation started.
    assert mock_config_entry.data[CONF_STABLE_ID] == str(other)


async def test_a_confirmation_is_asked_again_for_another_device(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a confirmation is for the device it was asked for.

    A setup while the form is open can find another derived ID: confirming it
    unseen would let another device at the address take the entities.
    """
    await _set_up_an_unconfirmed_entry(hass, mock_hikcamera, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(
        client, DOMAIN, f"unconfirmed_id_{mock_config_entry.entry_id}"
    )
    other = uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:another")
    mock_hikcamera.return_value.get_id = other
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    data = await process_repair_fix_flow(client, data["flow_id"], json={})

    assert data["step_id"] == "confirm"
    assert data["errors"] == {"base": "device_changed"}
    assert CONF_RANDOM_ID not in mock_config_entry.data

    data = await process_repair_fix_flow(client, data["flow_id"], json={})
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert mock_config_entry.data[CONF_CONFIRMED_ID] == str(other)


async def test_a_confirmation_after_a_reauthentication_settled_it_ends(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a confirmation keeps where a reauthentication found the ID comes from.

    It records it without removing the issue: recording a made-up ID over it would
    let the next reauthentication take any device.
    """
    await _set_up_an_unconfirmed_entry(hass, mock_hikcamera, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(
        client, DOMAIN, f"unconfirmed_id_{mock_config_entry.entry_id}"
    )
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_RANDOM_ID: False}
    )

    data = await process_repair_fix_flow(client, data["flow_id"], json={})

    assert data["type"] == "abort"
    assert data["reason"] == "already_finished"
    assert mock_config_entry.data[CONF_RANDOM_ID] is False
    assert not issue_registry.async_get_issue(
        DOMAIN, f"unconfirmed_id_{mock_config_entry.entry_id}"
    )


async def test_a_confirmation_left_open_while_a_reauthentication_confirms_another(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a confirmation left open ends once a reauthentication confirmed a device.

    Submitted, it would record the device it was for over the one confirmed since,
    also when the reload that follows cannot connect to raise it again.
    """
    await _set_up_an_unconfirmed_entry(hass, mock_hikcamera, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(
        client, DOMAIN, f"unconfirmed_id_{mock_config_entry.entry_id}"
    )
    other = uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:sn4")
    mock_hikcamera.return_value.get_id = other
    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )
    assert result["step_id"] == "reauth_confirm_device"
    mock_hikcamera.side_effect = requests.exceptions.ConnectionError("unreachable")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"

    data = await process_repair_fix_flow(client, data["flow_id"], json={})

    assert data["type"] == "abort"
    assert data["reason"] == "already_finished"
    assert mock_config_entry.data[CONF_CONFIRMED_ID] == str(other)


async def test_a_confirmation_for_a_removed_entry_ends(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the confirmation stops when its entry was removed meanwhile."""
    await _set_up_an_unconfirmed_entry(hass, mock_hikcamera, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(
        client, DOMAIN, f"unconfirmed_id_{mock_config_entry.entry_id}"
    )
    await hass.config_entries.async_remove(mock_config_entry.entry_id)

    data = await process_repair_fix_flow(client, data["flow_id"], json={})

    assert data["type"] == "abort"
    assert data["reason"] == "entry_removed"


CONNECTION = (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:ff")
OTHER_IDENTIFIER = ("other", "camera")


def _with_a_connection(device: dr.DeviceEntry) -> dict[str, Any]:
    return {"new_connections": {CONNECTION}}


def _with_another_identifier(device: dr.DeviceEntry) -> dict[str, Any]:
    return {"new_identifiers": {*device.identifiers, OTHER_IDENTIFIER}}


@pytest.mark.usefixtures("own_id")
@pytest.mark.parametrize(
    ("also_identified_by", "identifiers_left", "connections_left"),
    [
        (_with_a_connection, set(), {CONNECTION}),
        (_with_another_identifier, {OTHER_IDENTIFIER}, set()),
    ],
    ids=["connection", "identifier"],
)
async def test_what_else_is_on_the_current_device_is_kept(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    also_identified_by: Callable[[dr.DeviceEntry], dict[str, Any]],
    identifiers_left: set[tuple[str, str]],
    connections_left: set[tuple[str, str]],
) -> None:
    """Test the current device gives up only the identifier of the entry's ID.

    It stays for what else identifies it, a connection or an identifier of another
    integration, with the entities of other entries; the entry's own entities, and
    the channel devices linked through it, move to the kept one.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    own = str(mock_config_entry.unique_id)
    current = _current_device(hass, mock_config_entry)
    # One the camera no longer has: no reload moves it.
    gone = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{own}_Gone_1",
        config_entry=mock_config_entry,
        device_id=current.id,
    )
    device_registry.async_update_device(current.id, **also_identified_by(current))
    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    others = entity_registry.async_get_or_create(
        "sensor", "other", "other", config_entry=other_entry, device_id=current.id
    )
    channel = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{own}_2")},
        via_device_id=current.id,
    )
    assert channel.via_device_id == current.id
    # Linked through it by another integration: it stays linked to it.
    linked = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        identifiers={("other", "linked")},
        via_device_id=current.id,
    )
    # A channel of an earlier setup, which the camera no longer has: it moves too.
    old_channel = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{earlier.made_up[1]}_3")},
        via_device_id=current.id,
    )

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": earlier.devices[0].id})
    await process_repair_fix_flow(
        client,
        flow_id,
        json={"keep": _current_entity_id(hass, mock_config_entry, MOTION)},
    )
    await hass.async_block_till_done()

    kept_current = device_registry.async_get(current.id)
    assert kept_current.identifiers == identifiers_left
    assert kept_current.connections == connections_left
    assert entity_registry.async_get(others.entity_id).device_id == current.id
    assert entity_registry.async_get(gone.entity_id).device_id == (
        earlier.devices[0].id
    )
    assert device_registry.async_get(channel.id).via_device_id == earlier.devices[0].id
    assert device_registry.async_get(linked.id).via_device_id == current.id
    assert device_registry.async_get(old_channel.id).via_device_id == (
        earlier.devices[0].id
    )


@pytest.mark.usefixtures("own_id")
async def test_a_choice_removed_before_it_is_kept_is_asked_again(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a device chosen, then removed before the answers apply, is asked again.

    Finishing would remove the issue, which no setup raises again. An entity
    that has nothing left to choose from is not asked again.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": earlier.devices[0].id})
    # Removing the device removes its entity too: one earlier entity is left.
    device_registry.async_remove_device(earlier.devices[0].id)
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[MOTION][1].id}
    )
    assert data["step_id"] == "choose_device"
    options = {
        option["value"]
        for option in data["data_schema"][0]["selector"]["select"]["options"]
    }
    assert options == {
        earlier.devices[1].id,
        _current_device(hass, mock_config_entry).id,
    }
    entity_registry.async_remove(earlier.entities[MOTION][1].entity_id)
    before = _registries(hass, mock_config_entry)
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": _current_device(hass, mock_config_entry).id}
    )
    assert data["type"] == "create_entry"
    await hass.async_block_till_done()

    assert _registries(hass, mock_config_entry) == before


@pytest.mark.usefixtures("own_id")
async def test_an_entity_of_another_entry_without_copies_left_does_not_stop_it(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test another entry's entity with the unique ID only stops a repair that moves.

    No copy is left to take its unique ID: nothing to ask about it.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    own = str(mock_config_entry.unique_id)
    entity_registry.async_remove(_current_entity(hass, mock_config_entry, MOTION))
    for copy in earlier.entities[MOTION]:
        entity_registry.async_remove(copy.entity_id)
    other_entry = MockConfigEntry(domain=DOMAIN, unique_id="other")
    other_entry.add_to_hass(hass)
    others = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR, DOMAIN, f"{own}{MOTION}", config_entry=other_entry
    )

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    data = await process_repair_fix_flow(
        client,
        data["flow_id"],
        json={"keep": _current_device(hass, mock_config_entry).id},
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert entity_registry.async_get(others.entity_id).config_entry_id == (
        other_entry.entry_id
    )
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry)) is None


@pytest.mark.usefixtures("own_id")
async def test_an_entity_of_another_entry_is_not_replaced(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the entity of another entry with the unique ID stops the repair.

    It is not this camera's to remove, and the kept one could not take its unique
    ID: the repair says which entity it is, and changes nothing until it is gone.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    own = str(mock_config_entry.unique_id)
    # The entry's own is gone, and another entry has its unique ID now.
    entity_registry.async_remove(_current_entity(hass, mock_config_entry, MOTION))
    other_entry = MockConfigEntry(domain=DOMAIN, unique_id="other")
    other_entry.add_to_hass(hass)
    others = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR, DOMAIN, f"{own}{MOTION}", config_entry=other_entry
    )
    before = _registries(hass, mock_config_entry)

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    data = await process_repair_fix_flow(
        client,
        data["flow_id"],
        json={"keep": _current_device(hass, mock_config_entry).id},
    )

    assert data["type"] == "abort"
    assert data["reason"] == "unique_id_taken"
    assert data["description_placeholders"] == {
        "name": mock_config_entry.title,
        "entity": others.entity_id,
    }
    assert _registries(hass, mock_config_entry) == before
    assert entity_registry.async_get(others.entity_id).config_entry_id == (
        other_entry.entry_id
    )
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))

    # Once it is gone, the repair can be finished.
    entity_registry.async_remove(others.entity_id)
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": _current_device(hass, mock_config_entry).id}
    )
    assert data["step_id"] == "choose_earlier_entity"
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
    )
    assert data["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entity_registry.async_get(
        earlier.entities[MOTION][0].entity_id
    ).unique_id == (f"{own}{MOTION}")


@pytest.mark.usefixtures("own_id")
async def test_the_issue_goes_with_its_entry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test removing the entry removes the issue about it."""
    await _set_up_with_ties(hass, freezer, mock_config_entry)
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry)) is None


@pytest.mark.usefixtures("own_id")
async def test_a_repair_whose_entry_is_removed_meanwhile_ends(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the repair says so when its entry is removed while it is open."""
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"keep": earlier.devices[0].id}
    )

    assert data["type"] == "abort"
    assert data["reason"] == "entry_removed"


@pytest.mark.usefixtures("own_id")
async def test_a_repair_whose_unload_fails_changes_nothing(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the answers are not applied when the entry cannot be unloaded first.

    The entities kept would not be set up: the issue stays, for after a restart.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    before = _registries(hass, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": earlier.devices[0].id})

    # Unloading a platform fails.
    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        side_effect=HomeAssistantError("Stuck"),
    ):
        data = await process_repair_fix_flow(
            client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
        )
        await hass.async_block_till_done()

    assert data["type"] == "abort"
    assert data["reason"] == "restart_required"
    assert mock_config_entry.state is ConfigEntryState.FAILED_UNLOAD
    assert _registries(hass, mock_config_entry) == before
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))
    mock_config_entry.mock_state(hass, ConfigEntryState.LOADED)


@pytest.mark.usefixtures("own_id")
async def test_a_repair_while_the_entry_cannot_be_unloaded_yet_waits(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the answers are not applied while another operation holds the entry.

    The issue stays, for another try.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    before = _registries(hass, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": earlier.devices[0].id})

    with patch.object(
        hass.config_entries,
        "async_unload",
        side_effect=OperationNotAllowed("busy"),
    ):
        data = await process_repair_fix_flow(
            client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
        )
    await hass.async_block_till_done()

    assert data["type"] == "abort"
    assert data["reason"] == "entry_busy"
    assert _registries(hass, mock_config_entry) == before
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))


@pytest.mark.usefixtures("own_id")
@pytest.mark.parametrize(
    ("state", "reason"),
    [
        pytest.param(ConfigEntryState.SETUP_IN_PROGRESS, "entry_busy", id="setting_up"),
        pytest.param(ConfigEntryState.UNLOAD_IN_PROGRESS, "entry_busy", id="unloading"),
        # Its entities still run, and it cannot be reloaded to load the ones kept.
        pytest.param(
            ConfigEntryState.FAILED_UNLOAD, "restart_required", id="failed_unload"
        ),
    ],
)
async def test_a_repair_while_the_entry_is_set_up_or_unloaded_waits(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    state: ConfigEntryState,
    reason: str,
) -> None:
    """Test the answers wait for a setup or an unload under way, or a restart.

    Nothing changes, and the issue stays.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    before = _registries(hass, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": earlier.devices[0].id})
    mock_config_entry.mock_state(hass, state)

    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
    )
    await hass.async_block_till_done()

    assert data["type"] == "abort"
    assert data["reason"] == reason
    assert _registries(hass, mock_config_entry) == before
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))
    mock_config_entry.mock_state(hass, ConfigEntryState.LOADED)


@pytest.mark.usefixtures("own_id")
async def test_a_choice_removed_while_the_entry_unloads_is_asked_again(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a device removed during the unload is not applied, but asked about again.

    The entry is set up again meanwhile, and the answers wait for the new choice.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": earlier.devices[0].id})
    unload = hass.config_entries.async_unload

    async def unload_and_remove(entry_id: str, **kwargs: Any) -> bool:
        unloaded = await unload(entry_id, **kwargs)
        if device_registry.async_get(earlier.devices[0].id) is not None:
            device_registry.async_remove_device(earlier.devices[0].id)
        return unloaded

    with patch.object(hass.config_entries, "async_unload", unload_and_remove):
        data = await process_repair_fix_flow(
            client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
        )
    await hass.async_block_till_done()

    assert data["step_id"] == "choose_device"
    assert mock_config_entry.state is ConfigEntryState.LOADED
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.devices[1].id}
    )
    # Its entity went with it.
    assert data["step_id"] == "choose_entity"
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[MOTION][1].id}
    )
    await hass.async_block_till_done()
    assert data["type"] == "create_entry"
    assert device_registry.async_get(earlier.devices[1].id).identifiers == {
        (DOMAIN, str(mock_config_entry.unique_id))
    }


@pytest.mark.usefixtures("own_id")
async def test_an_entry_removed_while_the_repair_unloads_it(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an entry removed while the repair waits for its unload is not reloaded."""
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": earlier.devices[0].id})
    unload = hass.config_entries.async_unload

    async def unload_and_remove(entry_id: str, **kwargs: Any) -> bool:
        unloaded = await unload(entry_id, **kwargs)
        # The removal unloads it too.
        with patch.object(hass.config_entries, "async_unload", unload):
            await hass.config_entries.async_remove(entry_id)
        return unloaded

    with patch.object(hass.config_entries, "async_unload", unload_and_remove):
        data = await process_repair_fix_flow(
            client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
        )
    await hass.async_block_till_done()

    assert data["type"] == "abort"
    assert data["reason"] == "entry_removed"
    assert hass.config_entries.async_get_entry(mock_config_entry.entry_id) is None


@pytest.mark.usefixtures("own_id")
async def test_a_unique_id_taken_while_the_repair_unloads_stops_it(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an answered entity whose unique ID another entry took meanwhile.

    The repair stops before it changes anything, and names that entity. The entry
    stays stopped, as its setup would take that entity, until a repair finishes.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    own = str(mock_config_entry.unique_id)
    entity_registry.async_remove(_current_entity(hass, mock_config_entry, MOTION))
    other_entry = MockConfigEntry(domain=DOMAIN, unique_id="other")
    other_entry.add_to_hass(hass)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": earlier.devices[0].id})
    unload = hass.config_entries.async_unload
    others: list[er.RegistryEntry] = []

    async def unload_and_take(entry_id: str, **kwargs: Any) -> bool:
        unloaded = await unload(entry_id, **kwargs)
        others.append(
            entity_registry.async_get_or_create(
                Platform.BINARY_SENSOR,
                DOMAIN,
                f"{own}{MOTION}",
                config_entry=other_entry,
            )
        )
        return unloaded

    with patch.object(hass.config_entries, "async_unload", unload_and_take):
        data = await process_repair_fix_flow(
            client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
        )
    await hass.async_block_till_done()

    assert data["type"] == "abort"
    assert data["reason"] == "unique_id_taken_stopped"
    assert data["description_placeholders"] == {
        "name": mock_config_entry.title,
        "entity": others[0].entity_id,
    }
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert entity_registry.async_get(others[0].entity_id).config_entry_id == (
        other_entry.entry_id
    )
    # Nothing applied: the chosen copies keep their made-up IDs.
    assert device_registry.async_get(earlier.devices[0].id).identifiers == (
        earlier.devices[0].identifiers
    )
    assert entity_registry.async_get(
        earlier.entities[MOTION][0].entity_id
    ).unique_id == (earlier.entities[MOTION][0].unique_id)
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))

    # Once it is gone, a repair that keeps the current device sets the entry up.
    entity_registry.async_remove(others[0].entity_id)
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": _current_device(hass, mock_config_entry).id}
    )
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
    )
    await hass.async_block_till_done()
    assert data["type"] == "create_entry"
    assert mock_config_entry.state is ConfigEntryState.LOADED


async def _open_a_repair_of_a_confirmed_entry(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    entry: MockConfigEntry,
) -> tuple[TestClient, dict[str, Any]]:
    """Set up an entry confirmed with a made-up ID, with ties, and open its repair."""
    await _set_up_with_ties(hass, freezer, entry)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_RANDOM_ID: True, CONF_CONFIRMED_ID: True}
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(entry))
    assert data["step_id"] == "choose_device"
    return client, data


async def _assert_the_repair_ends(
    hass: HomeAssistant,
    client: TestClient,
    data: dict[str, Any],
    entry: MockConfigEntry,
) -> None:
    """Answer the open repair: it ends, and changes nothing."""
    before = _registries(hass, entry)

    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"keep": data["data_schema"][0]["default"]}
    )

    assert data["type"] == "abort"
    assert data["reason"] == "already_finished"
    assert _registries(hass, entry) == before
    assert ir.async_get(hass).async_get_issue(DOMAIN, _issue_id(entry)) is None


async def test_the_issue_ends_once_the_device_gives_the_entrys_id_as_its_own(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    own_id: str,
) -> None:
    """Test the setup that finds the entry's ID is the device's own ends the issue.

    A device confirmed with a made-up ID that gives the entry's ID as its own:
    the copies would replace its devices and entities.
    """
    client, data = await _open_a_repair_of_a_confirmed_entry(
        hass, hass_client, freezer, mock_config_entry
    )
    mock_hikcamera.return_value.get_id = own_id
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.data[CONF_RANDOM_ID] is False
    assert not issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))
    await _assert_the_repair_ends(hass, client, data, mock_config_entry)


@pytest.mark.usefixtures("own_id")
async def test_the_repair_of_a_stopped_entry_with_its_own_id_ends(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the copies are not offered for a stopped entry whose ID is its own.

    It is checked in the entry's data: a stopped entry has no runtime data.
    """
    client, data = await _open_a_repair_of_a_confirmed_entry(
        hass, hass_client, freezer, mock_config_entry
    )
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_RANDOM_ID: False}
    )
    await hass.async_block_till_done()

    await _assert_the_repair_ends(hass, client, data, mock_config_entry)


@pytest.mark.usefixtures("own_id")
async def test_the_issue_waits_while_a_device_gives_its_own_id(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the questions wait while a device that gives its own ID is set up.

    Its devices and entities are under that ID: the copies are not its own. A
    repair open meanwhile stops, and nothing changes. The device of the made-up ID
    back, they are asked about again: no setup would ask again, as the current
    copies hold the entry's ID.
    """
    await _set_up_with_ties(hass, freezer, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    assert data["step_id"] == "choose_device"
    made_up = mock_hikcamera.return_value.get_id
    mock_hikcamera.return_value.get_id = "a-device-with-its-own-id"
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    before = _registries(hass, mock_config_entry)

    assert issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))
    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"keep": data["data_schema"][0]["default"]}
    )
    assert data["type"] == "abort"
    assert data["reason"] == "own_id_given"
    assert _registries(hass, mock_config_entry) == before

    mock_hikcamera.return_value.get_id = made_up
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    assert data["step_id"] == "choose_device"


@pytest.mark.usefixtures("own_id")
async def test_a_failed_setup_of_a_device_giving_its_own_id_does_not_hold_the_repair(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the runtime data a failed setup leaves behind is not taken as running.

    Home Assistant keeps it after a failed setup: no device is set up then.
    """
    await _set_up_with_ties(hass, freezer, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    mock_hikcamera.return_value.get_id = "a-device-with-its-own-id"
    with patch.object(
        hass.config_entries,
        "async_forward_entry_setups",
        side_effect=ConfigEntryNotReady("not ready"),
    ):
        await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.runtime_data.device_id == "a-device-with-its-own-id"

    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"keep": data["data_schema"][0]["default"]}
    )

    assert data.get("reason") != "own_id_given"


async def test_an_entry_that_kept_a_uuid_object_is_repaired(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    own_id: str,
) -> None:
    """Test an entry whose ID is pyHik's UUID object is not taken as changed.

    The setup registers under its ID as text.
    """
    await _set_up_with_ties(hass, freezer, mock_config_entry)
    hass.config_entries.async_update_entry(
        mock_config_entry, unique_id=uuid.UUID(own_id)
    )

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))

    assert data["step_id"] == "choose_device"


@pytest.mark.usefixtures("own_id")
async def test_a_pending_question_offers_the_copies_a_setup_found_since(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the question asked next offers a copy found while the repair was open."""
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    derived_motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{DERIVED}{MOTION}",
        config_entry=mock_config_entry,
    )
    mock_hikcamera.return_value.get_id = DERIVED
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.devices[0].id}
    )

    assert data["step_id"] == "choose_entity"
    options = {
        option["value"]
        for option in data["data_schema"][0]["selector"]["select"]["options"]
    }
    assert derived_motion.id in options


@pytest.mark.usefixtures("own_id")
async def test_a_setup_gives_the_issue_the_id_the_device_gives_now(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a setup with no new question still updates the IDs of the issue.

    The entry's ID has its copies already, so the setup asks nothing new, but the
    repair must offer the copies under the derived ID the device gives now.
    """
    await _set_up_with_ties(hass, freezer, mock_config_entry)
    mock_hikcamera.return_value.get_id = DERIVED

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))
    assert json.loads(issue.data["stream_ids"]) == [str(DERIVED)]
    assert json.loads(issue.data["devices"]) == [""]
    assert json.loads(issue.data["entities"]) == [[Platform.BINARY_SENSOR, MOTION]]


@pytest.mark.usefixtures("own_id")
async def test_a_derived_id_is_still_offered_once_pyhik_makes_one_up_again(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the copies under a derived ID stay offered after a random ID.

    pyHik makes one up again when it cannot read the serial number or the MAC
    address.
    """
    await _set_up_with_ties(hass, freezer, mock_config_entry)
    derived_motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{DERIVED}{MOTION}",
        config_entry=mock_config_entry,
    )
    random_id = uuid.uuid4()
    # The second confirmed by the user as the same device.
    for camera_id, confirmed in ((DERIVED, None), (random_id, True)):
        hass.config_entries.async_update_entry(
            mock_config_entry,
            data={**mock_config_entry.data, CONF_CONFIRMED_ID: confirmed},
        )
        mock_hikcamera.return_value.get_id = camera_id
        await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))
    assert json.loads(issue.data["stream_ids"]) == [str(random_id), str(DERIVED)]
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    data = await process_repair_fix_flow(
        client,
        data["flow_id"],
        json={"keep": _current_device(hass, mock_config_entry).id},
    )
    options = {
        option["value"]
        for option in data["data_schema"][0]["selector"]["select"]["options"]
    }
    assert derived_motion.id in options


@pytest.mark.usefixtures("own_id")
async def test_a_sole_current_copy_that_gets_another_is_asked(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a question skipped with only the current copy is asked once it has two.

    A setup found a copy under the derived ID while another question was open.
    """
    earlier = await _set_up_with_ties(
        hass, freezer, mock_config_entry, (MOTION, LINE_CROSSING, TAMPER)
    )
    for copy in earlier.entities[LINE_CROSSING]:
        entity_registry.async_remove(copy.entity_id)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.devices[0].id}
    )
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
    )
    # Past the line crossing sensor, which has only its current copy.
    assert data["step_id"] == "choose_earlier_entity"
    derived_copy = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{DERIVED}{LINE_CROSSING}",
        config_entry=mock_config_entry,
    )
    mock_hikcamera.return_value.get_id = DERIVED
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[TAMPER][0].id}
    )

    assert data["step_id"] == "choose_entity"
    options = {
        option["value"]
        for option in data["data_schema"][0]["selector"]["select"]["options"]
    }
    assert derived_copy.id in options


@pytest.mark.usefixtures("own_id")
async def test_an_answer_whose_copies_changed_is_asked_again(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a device chosen before a setup found a copy under the derived ID.

    The answer is still one of the copies, but not chosen with the new one in
    view: it is asked again, with it.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.devices[0].id}
    )
    assert data["step_id"] == "choose_entity"
    derived_copy = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, str(DERIVED))},
    )
    mock_hikcamera.return_value.get_id = DERIVED
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
    )

    assert data["step_id"] == "choose_device"
    options = {
        option["value"]
        for option in data["data_schema"][0]["selector"]["select"]["options"]
    }
    assert derived_copy.id in options


@pytest.mark.usefixtures("own_id")
async def test_a_copy_under_a_derived_id_a_setup_found_since_is_offered(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a repair that is open when a setup gives a derived ID offers its copies.

    The question that setup adds has a random copy and one under the derived ID:
    the random one is not kept without asking.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    assert data["step_id"] == "choose_device"
    derived = uuid.uuid5(uuid.NAMESPACE_OID, "DS-2CD2143G0-I20200101AAWR123456789")
    tamper = "_Tamper Detection_1"
    copies = [
        entity_registry.async_get_or_create(
            Platform.BINARY_SENSOR,
            DOMAIN,
            f"{old_id}{tamper}",
            config_entry=mock_config_entry,
        )
        for old_id in (str(uuid.uuid4()), str(derived))
    ]
    mock_hikcamera.return_value.get_id = derived
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.devices[0].id}
    )
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
    )

    assert data["step_id"] == "choose_earlier_entity"
    options = {
        option["value"]
        for option in data["data_schema"][0]["selector"]["select"]["options"]
    }
    assert options == {copy.id for copy in copies}


async def test_an_entity_on_a_derived_copy_follows_the_kept_device(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    own_id: str,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a kept entity on the copy under the derived ID moves to the kept device.

    The camera no longer reports it, so no setup moves it: left on the copy that was
    not kept, removing that copy would remove it too. The copy of an entity that was
    not kept stays where it is.
    """
    derived = uuid.uuid5(uuid.NAMESPACE_OID, "DS-2CD2143G0-I20200101AAWR123456789")
    mock_hikcamera.return_value.get_id = derived
    first_id = str(uuid.uuid4())
    first, derived_copy = (
        device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, old_id)}
        )
        for old_id in (first_id, str(derived))
    )
    first_motion, derived_motion = (
        entity_registry.async_get_or_create(
            Platform.BINARY_SENSOR,
            DOMAIN,
            f"{old_id}{MOTION}",
            config_entry=mock_config_entry,
            device_id=device.id,
        )
        for old_id, device in ((first_id, first), (str(derived), derived_copy))
    )
    gone = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{own_id}_a_setting_no_longer_reported",
        config_entry=mock_config_entry,
        device_id=derived_copy.id,
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    assert data["step_id"] == "choose_device"
    flow_id = data["flow_id"]
    data = await process_repair_fix_flow(client, flow_id, json={"keep": first.id})
    assert data["step_id"] == "choose_entity"
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": first_motion.id}
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert entity_registry.async_get(gone.entity_id).device_id == first.id
    assert entity_registry.async_get(derived_motion.entity_id).device_id == (
        derived_copy.id
    )
    device_registry.async_remove_device(derived_copy.id)
    assert entity_registry.async_get(gone.entity_id) is not None


async def test_a_setup_moves_an_entity_off_a_derived_copy_left_as_it_is(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    own_id: str,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a setup links an entity on a copy under the derived ID to the kept device.

    The entry's ID already has a device, so the copy is left as it is.
    """
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_RANDOM_ID: True}
    )
    derived = uuid.uuid5(uuid.NAMESPACE_OID, "DS-2CD2143G0-I20200101AAWR123456789")
    mock_hikcamera.return_value.get_id = derived
    own_device, derived_copy = (
        device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, old_id)}
        )
        for old_id in (own_id, str(derived))
    )
    gone = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{own_id}_a_setting_no_longer_reported",
        config_entry=mock_config_entry,
        device_id=derived_copy.id,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(gone.entity_id).device_id == own_device.id


@pytest.mark.usefixtures("own_id")
@pytest.mark.parametrize(
    ("keep_device", "keep_entity"),
    [
        (_keep_earlier_device, _keep_current_entity),
        (_keep_current_device, _keep_earlier_entity),
        # Nothing to replace: set up all the same.
        (_keep_current_device, _keep_current_entity),
    ],
    ids=["device", "entity", "neither"],
)
async def test_a_repair_of_an_entry_that_is_not_loaded_sets_it_up(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    keep_device: _Keep,
    keep_entity: _Keep,
) -> None:
    """Test the answers are applied at once, and the entry is set up with them."""
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    device_answer = keep_device(hass, mock_config_entry, earlier)
    entity_answer = keep_entity(hass, mock_config_entry, earlier)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": device_answer})

    data = await process_repair_fix_flow(client, flow_id, json={"keep": entity_answer})
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert mock_config_entry.state is ConfigEntryState.LOADED
    own = str(mock_config_entry.unique_id)
    assert _current_device(hass, mock_config_entry).id == device_answer
    kept = entity_registry.async_get(_current_entity(hass, mock_config_entry, MOTION))
    assert kept.id == entity_answer
    assert kept.unique_id == f"{own}{MOTION}"


@pytest.mark.usefixtures("own_id")
async def test_a_repair_finished_in_another_window_changes_nothing(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a second open repair stops at its next answer once the first finished.

    Its answers would undo what the first one kept, and its other questions are
    not asked.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    client = await hass_client()
    first = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    second = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    await process_repair_fix_flow(
        client, first["flow_id"], json={"keep": earlier.devices[0].id}
    )
    data = await process_repair_fix_flow(
        client, first["flow_id"], json={"keep": earlier.entities[MOTION][0].id}
    )
    await hass.async_block_till_done()
    assert data["type"] == "create_entry"
    kept = _registries(hass, mock_config_entry)

    data = await process_repair_fix_flow(
        client, second["flow_id"], json={"keep": earlier.devices[1].id}
    )
    await hass.async_block_till_done()

    assert data["type"] == "abort"
    assert data["reason"] == "already_finished"
    assert _registries(hass, mock_config_entry) == kept


@pytest.mark.usefixtures("own_id")
async def test_a_later_setup_adds_to_what_the_issue_asks(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a setup that finds other ties keeps what the issue already asks.

    The camera does not have this sensor, so nothing takes its place, and each
    setup finds it again: it is asked once.
    """
    await _set_up_with_ties(hass, freezer, mock_config_entry)
    _register_ties(
        hass, freezer, mock_config_entry, rests=(TAMPER,), with_devices=False
    )

    for _ in range(2):
        await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))
    assert issue.data["entities"] == (
        f'[["binary_sensor", "{MOTION}"], ["binary_sensor", "{TAMPER}"]]'
    )


@pytest.mark.usefixtures("own_id")
async def test_the_next_setup_does_not_ask_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a reload keeps what the issue asks, without asking it twice."""
    await _set_up_with_ties(hass, freezer, mock_config_entry)
    issue = issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry)) == issue


@pytest.mark.usefixtures("own_id")
async def test_a_removed_device_hands_over_what_other_entries_have_on_it(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the entities and devices of other entries move off a removed device.

    Removing a device would remove their entities and unlink their devices, so
    a helper the user put on the camera stays on the camera.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    current = _current_device(hass, mock_config_entry)
    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    helper = entity_registry.async_get_or_create(
        "sensor", "other", "helper", config_entry=other_entry, device_id=current.id
    )
    linked = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        identifiers={("other", "linked")},
        via_device_id=current.id,
    )

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": earlier.devices[0].id})
    await process_repair_fix_flow(
        client,
        flow_id,
        json={"keep": _current_entity_id(hass, mock_config_entry, MOTION)},
    )
    await hass.async_block_till_done()

    assert device_registry.async_get(current.id) is None
    assert (
        entity_registry.async_get(helper.entity_id).device_id == earlier.devices[0].id
    )
    assert device_registry.async_get(linked.id).via_device_id == earlier.devices[0].id


@pytest.mark.usefixtures("own_id")
async def test_an_answered_entity_with_no_copy_left_does_not_stop_the_repair(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test another entry's entity with its unique ID stops nothing once all are gone.

    Its copies were all deleted while a later question was open: nothing is left
    to take the unique ID.
    """
    earlier = await _set_up_with_ties(
        hass, freezer, mock_config_entry, rests=(MOTION, LINE_CROSSING)
    )
    own = str(mock_config_entry.unique_id)

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(
        client, flow_id, json={"keep": _current_device(hass, mock_config_entry).id}
    )
    await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
    )
    entity_registry.async_remove(_current_entity(hass, mock_config_entry, MOTION))
    for copy in earlier.entities[MOTION]:
        entity_registry.async_remove(copy.entity_id)
    other_entry = MockConfigEntry(domain=DOMAIN, unique_id="other")
    other_entry.add_to_hass(hass)
    others = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR, DOMAIN, f"{own}{MOTION}", config_entry=other_entry
    )
    data = await process_repair_fix_flow(
        client,
        flow_id,
        json={"keep": _current_entity_id(hass, mock_config_entry, LINE_CROSSING)},
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert entity_registry.async_get(others.entity_id).config_entry_id == (
        other_entry.entry_id
    )


@pytest.mark.usefixtures("own_id")
async def test_a_chosen_entity_renamed_meanwhile_is_kept(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a choice is kept by registry ID, which a rename does not change."""
    earlier = await _set_up_with_ties(
        hass, freezer, mock_config_entry, rests=(MOTION, LINE_CROSSING)
    )
    own = str(mock_config_entry.unique_id)
    chosen = earlier.entities[MOTION][0]

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(
        client, flow_id, json={"keep": _current_device(hass, mock_config_entry).id}
    )
    await process_repair_fix_flow(client, flow_id, json={"keep": chosen.id})
    entity_registry.async_update_entity(
        chosen.entity_id, new_entity_id="binary_sensor.driveway_motion"
    )
    data = await process_repair_fix_flow(
        client,
        flow_id,
        json={"keep": _current_entity_id(hass, mock_config_entry, LINE_CROSSING)},
    )
    assert data["type"] == "create_entry"
    await hass.async_block_till_done()

    renamed = entity_registry.async_get("binary_sensor.driveway_motion")
    assert renamed.id == chosen.id
    assert renamed.unique_id == f"{own}{MOTION}"


@pytest.mark.usefixtures("own_id")
async def test_a_kept_entity_without_a_current_one_moves_to_the_kept_device(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an entity kept from another setup than the kept device is put on it.

    The camera no longer has the sensor: no reload moves it, and removing the
    duplicate device it was on would remove it.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    entity_registry.async_remove(_current_entity(hass, mock_config_entry, MOTION))
    entity_registry.async_remove(earlier.entities[MOTION][0].entity_id)
    mock_hikcamera.return_value.current_event_states = {"Line Crossing": [(False, 1)]}

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    # Not left to the setup of the reload, which does it too.
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        data = await process_repair_fix_flow(
            client, data["flow_id"], json={"keep": earlier.devices[0].id}
        )
    assert data["type"] == "create_entry"
    reload.assert_called_once_with(mock_config_entry.entry_id)

    survivor = earlier.entities[MOTION][1]
    assert entity_registry.async_get(survivor.entity_id).device_id == (
        earlier.devices[0].id
    )
    device_registry.async_remove_device(earlier.devices[1].id)
    assert entity_registry.async_get(survivor.entity_id) is not None


async def test_finishing_applies_every_answer(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    own_id: str,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the answers to several questions are all applied when the repair ends."""
    earlier = await _set_up_with_ties(
        hass, freezer, mock_config_entry, rests=(MOTION, LINE_CROSSING, TAMPER)
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": earlier.devices[0].id})
    kept = {
        MOTION: earlier.entities[MOTION][0],
        LINE_CROSSING: earlier.entities[LINE_CROSSING][1],
        TAMPER: earlier.entities[TAMPER][0],
    }
    for rest in (MOTION, LINE_CROSSING, TAMPER):
        data = await process_repair_fix_flow(
            client, flow_id, json={"keep": kept[rest].id}
        )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    for rest, entity in kept.items():
        assert entity_registry.async_get(entity.entity_id).unique_id == (
            f"{own_id}{rest}"
        )
    assert issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry)) is None


async def test_a_channel_kept_before_its_nvr_is_not_linked_again(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    own_id: str,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a channel device removed by one answer is skipped by the next.

    Its copies were registered before the NVR's, so the channel is asked first:
    the channel device it replaces is gone when the NVR's devices move.
    """
    mock_hikcamera.return_value.get_type = "NVR"
    now = dt_util.utcnow()
    freezer.move_to("2024-01-01T00:00:00+00:00")
    made_up = [str(uuid.uuid4()) for _ in range(2)]
    channels = [
        device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, f"{earlier}_1")},
        )
        for earlier in made_up
    ]
    nvrs = [
        device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, earlier)},
        )
        for earlier in made_up
    ]
    freezer.move_to(now)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    nvr = _current_device(hass, mock_config_entry)
    # As the channel's entities register it.
    channel = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{own_id}_1")},
        via_device_id=nvr.id,
    )

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": channels[0].id})
    data = await process_repair_fix_flow(client, flow_id, json={"keep": nvrs[0].id})
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert device_registry.async_get(channel.id) is None
    assert device_registry.async_get(nvr.id) is None
    assert device_registry.async_get(channels[0].id).via_device_id == nvrs[0].id
    assert not issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))


async def test_a_kept_nvr_linked_through_its_channel_is_unlinked_from_it(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    own_id: str,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the channel asked first is not left in a loop with the NVR kept next.

    The earlier NVR kept was linked through the current channel, which the answer
    about the channel removes: its links move to the channel kept.
    """
    mock_hikcamera.return_value.get_type = "NVR"
    now = dt_util.utcnow()
    freezer.move_to("2024-01-01T00:00:00+00:00")
    made_up = [str(uuid.uuid4()) for _ in range(2)]
    channels = [
        device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, f"{earlier}_1")},
        )
        for earlier in made_up
    ]
    nvrs = [
        device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, earlier)},
        )
        for earlier in made_up
    ]
    freezer.move_to(now)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    channel = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{own_id}_1")},
        via_device_id=_current_device(hass, mock_config_entry).id,
    )
    device_registry.async_update_device(nvrs[0].id, via_device_id=channel.id)

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": channels[0].id})
    data = await process_repair_fix_flow(client, flow_id, json={"keep": nvrs[0].id})
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert device_registry.async_get(nvrs[0].id).via_device_id is None
    assert device_registry.async_get(channels[0].id).via_device_id == nvrs[0].id


@pytest.mark.usefixtures("own_id")
async def test_an_adopted_nvr_linked_through_its_channel_is_unlinked_from_it(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test an earlier NVR taken without asking is not left linked through its channel.

    The channel is linked through it: the two would make a loop.
    """
    mock_hikcamera.return_value.get_type = "NVR"
    made_up = str(uuid.uuid4())
    channel = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{made_up}_1")},
    )
    nvr = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, made_up)},
        via_device_id=channel.id,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert device_registry.async_get(nvr.id).via_device_id is None
    assert device_registry.async_get(channel.id).via_device_id == nvr.id


@pytest.mark.usefixtures("own_id")
async def test_a_device_under_two_earlier_ids_is_one_copy(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a device with two earlier identifiers for the camera is taken.

    As two copies, they would share their date, and the repair would ask.
    """
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, str(uuid.uuid4())), (DOMAIN, str(uuid.uuid4()))},
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert not issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))
    assert _current_device(hass, mock_config_entry).id == device.id


async def test_a_device_under_a_random_and_a_derived_id_is_offered(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    own_id: str,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a copy that is also under the derived ID counts as one under it.

    The entry's ID has a device: a copy under an ID the device gave, which no
    repair offered, is asked about.
    """
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_RANDOM_ID: True}
    )
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, own_id)}
    )
    # Sorted after the derived ID.
    random_id = str(uuid.UUID("ffffffff-ffff-4fff-bfff-ffffffffffff"))
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, random_id), (DOMAIN, str(DERIVED))},
    )
    mock_hikcamera.return_value.get_id = DERIVED

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))


async def _set_up_before_the_derived_id(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    entry: MockConfigEntry,
    own_id: str,
) -> tuple[dr.DeviceEntry, er.RegistryEntry]:
    """Set up with a random ID, then register copies under the derived ID.

    As a setup with pyHik 0.5.1 did before the entry kept its ID: the derived ID
    was not known when the entry's ID got its copies.
    """
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_RANDOM_ID: True}
    )
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert not ir.async_get(hass).async_get_issue(DOMAIN, _issue_id(entry))
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, str(DERIVED))}
    )
    motion = er.async_get(hass).async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{DERIVED}{MOTION}",
        config_entry=entry,
        device_id=device.id,
    )
    return device, motion


async def test_copies_under_a_derived_id_found_later_are_offered(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    own_id: str,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test copies under a derived ID are asked about once the device gives it.

    The entry's ID has its copies already, from a setup that got a random ID: the
    ones under the derived ID, which automations may use, would be left unused.
    Those the user does not keep are not asked about again.
    """
    device, motion = await _set_up_before_the_derived_id(
        hass, mock_hikcamera, mock_config_entry, own_id
    )
    mock_hikcamera.return_value.get_id = DERIVED

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))
    assert issue is not None
    assert json.loads(issue.data["devices"]) == [""]
    assert json.loads(issue.data["entities"]) == [[Platform.BINARY_SENSOR, MOTION]]
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    assert data["step_id"] == "choose_device"
    data = await process_repair_fix_flow(
        client,
        flow_id,
        json={"keep": _current_device(hass, mock_config_entry).id},
    )
    assert data["step_id"] == "choose_entity"
    data = await process_repair_fix_flow(
        client,
        flow_id,
        json={"keep": _current_entity_id(hass, mock_config_entry, MOTION)},
    )
    assert data["type"] == "create_entry"
    await hass.async_block_till_done()
    assert set(mock_config_entry.data[CONF_DECLINED]) == {device.id, motion.id}

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert not issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))


@pytest.mark.parametrize(
    ("answer", "kept_under", "declined", "stopped"),
    [
        # Nothing changes: the camera is not stopped for it.
        pytest.param(LEAVE_UNCHANGED, "derived", True, False, id="left"),
        pytest.param("copy", "entry", False, True, id="kept"),
    ],
)
async def test_a_sole_copy_under_a_derived_id_no_longer_given_can_be_left(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    answer: str,
    kept_under: str,
    declined: bool,
    stopped: bool,
) -> None:
    """Test a sole copy under a derived ID the device does not give is asked about.

    It may be another device's: kept without asking, it would be the entry's.
    Left as it is, it is not asked about again.
    """
    assert await async_setup_component(hass, "repairs", {})
    # Of a sensor the camera does not have now.
    gone = "_Field Detection_7"
    mock_config_entry.add_to_hass(hass)
    entry_id = str(uuid.uuid4())
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=entry_id,
        data={**mock_config_entry.data, CONF_RANDOM_ID: True},
    )
    copy = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{DERIVED}{gone}",
        config_entry=mock_config_entry,
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))

    assert data["step_id"] == "choose_earlier_entity"
    choices = [
        option["value"]
        for option in data["data_schema"][0]["selector"]["select"]["options"]
    ]
    assert choices == [copy.id, LEAVE_UNCHANGED]
    disconnect = mock_hikcamera.return_value.disconnect
    stops = disconnect.call_count
    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"keep": {"copy": copy.id}.get(answer, answer)}
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    prefix = {"derived": str(DERIVED), "entry": entry_id}[kept_under]
    assert entity_registry.async_get(copy.entity_id).unique_id == prefix + gone
    assert (copy.id in mock_config_entry.data.get(CONF_DECLINED, [])) is declined
    assert (disconnect.call_count > stops) is stopped


@pytest.mark.parametrize(
    ("answer", "result"),
    [
        pytest.param(LEAVE_UNCHANGED, "create_entry", id="left"),
        pytest.param("copy", "abort", id="kept"),
    ],
)
async def test_a_copy_left_as_it_is_needs_no_unique_id_another_entry_has(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    answer: str,
    result: str,
) -> None:
    """Test another entry's entity with the unique ID only stops a copy that moves.

    A copy under a derived ID no longer given can be left as it is: it takes
    nothing then. Kept, it would take the other entry's unique ID.
    """
    assert await async_setup_component(hass, "repairs", {})
    gone = "_Field Detection_7"
    mock_config_entry.add_to_hass(hass)
    entry_id = str(uuid.uuid4())
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=entry_id,
        data={**mock_config_entry.data, CONF_RANDOM_ID: True},
    )
    copy = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{DERIVED}{gone}",
        config_entry=mock_config_entry,
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    # Taken since by another entry.
    other_entry = MockConfigEntry(domain=DOMAIN, unique_id="other")
    other_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR, DOMAIN, f"{entry_id}{gone}", config_entry=other_entry
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    assert data["step_id"] == "choose_earlier_entity"

    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"keep": {"copy": copy.id}.get(answer, answer)}
    )
    await hass.async_block_till_done()

    assert data["type"] == result
    assert entity_registry.async_get(copy.entity_id).unique_id == f"{DERIVED}{gone}"


@pytest.mark.usefixtures("own_id")
async def test_declined_copies_are_not_offered_by_a_later_repair(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the copies a repair did not keep are not offered by the next one.

    A setup that finds a copy under a derived ID raises the issue again.
    """
    await _set_up_with_ties(hass, freezer, mock_config_entry)
    current = _current_device(hass, mock_config_entry)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": current.id})
    data = await process_repair_fix_flow(
        client,
        flow_id,
        json={"keep": _current_entity_id(hass, mock_config_entry, MOTION)},
    )
    assert data["type"] == "create_entry"
    await hass.async_block_till_done()
    derived_copy = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, str(DERIVED))},
    )
    derived_motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{DERIVED}{MOTION}",
        config_entry=mock_config_entry,
        device_id=derived_copy.id,
    )
    mock_hikcamera.return_value.get_id = DERIVED
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))

    assert data["step_id"] == "choose_device"
    options = {
        option["value"]
        for option in data["data_schema"][0]["selector"]["select"]["options"]
    }
    assert options == {current.id, derived_copy.id}
    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"keep": current.id}
    )
    assert data["step_id"] == "choose_entity"
    options = {
        option["value"]
        for option in data["data_schema"][0]["selector"]["select"]["options"]
    }
    assert options == {
        _current_entity_id(hass, mock_config_entry, MOTION),
        derived_motion.id,
    }


async def test_a_device_with_the_entrys_id_is_not_its_own_copy(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    own_id: str,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a device that has the entry's ID and the one the device gives is kept.

    Offered as a copy of itself, keeping it would change nothing, and each setup
    would ask again.
    """
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_RANDOM_ID: True}
    )
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, own_id), (DOMAIN, str(DERIVED))},
    )
    mock_hikcamera.return_value.get_id = DERIVED

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert _current_device(hass, mock_config_entry).id == device.id
    assert not issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))


async def test_an_entity_left_on_a_derived_copy_follows_after_a_random_id(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    own_id: str,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a setup that gets a random ID again still knows the derived copies.

    The camera no longer reports the entity, so no setup moves it: left on the
    copy under the derived ID, removing that copy would remove it too.
    """
    device, _ = await _set_up_before_the_derived_id(
        hass, mock_hikcamera, mock_config_entry, own_id
    )
    mock_hikcamera.return_value.get_id = DERIVED
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    gone = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{own_id}_a_setting_no_longer_reported",
        config_entry=mock_config_entry,
        device_id=device.id,
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    # Confirmed by the user as the same device.
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_CONFIRMED_ID: True}
    )

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(gone.entity_id).device_id == (
        _current_device(hass, mock_config_entry).id
    )


@pytest.mark.usefixtures("own_id")
async def test_the_copies_of_every_derived_id_stay_offered(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a setup that gives another derived ID keeps those of earlier ones.

    pyHik derives it from the serial number, or from the MAC address when it cannot
    read that: automations may use the copies of either.
    """
    await _set_up_with_ties(hass, freezer, mock_config_entry)
    other = uuid.uuid5(uuid.NAMESPACE_OID, "aa:bb:cc:dd:ee:ff")
    copies = []
    for derived in (DERIVED, other):
        copies.append(
            entity_registry.async_get_or_create(
                Platform.BINARY_SENSOR,
                DOMAIN,
                f"{derived}{MOTION}",
                config_entry=mock_config_entry,
            )
        )
        mock_hikcamera.return_value.get_id = derived
        await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    # Another stable ID than the one the entry recorded: confirmed first.
    client = await hass_client()
    data = await start_repair_fix_flow(
        client, DOMAIN, f"unconfirmed_id_{mock_config_entry.entry_id}"
    )
    data = await process_repair_fix_flow(client, data["flow_id"], json={})
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    issue = issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))
    assert json.loads(issue.data["stream_ids"]) == [str(other), str(DERIVED)]
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    data = await process_repair_fix_flow(
        client,
        data["flow_id"],
        json={"keep": _current_device(hass, mock_config_entry).id},
    )
    assert data["step_id"] == "choose_entity"
    options = {
        option["value"]
        for option in data["data_schema"][0]["selector"]["select"]["options"]
    }
    assert {copy.id for copy in copies} <= options


@pytest.mark.usefixtures("own_id")
async def test_a_question_with_no_copies_that_gets_some_is_asked(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a question skipped with nothing to choose is asked once it has copies.

    A setup found them while another question was open.
    """
    earlier = await _set_up_with_ties(
        hass, freezer, mock_config_entry, (MOTION, TAMPER, LINE_CROSSING)
    )
    # The camera has no tamper detection: nothing took the place of these.
    for copy in earlier.entities[TAMPER]:
        entity_registry.async_remove(copy.entity_id)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.devices[0].id}
    )
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
    )
    # Past the tamper detection, which has no copy left.
    assert data["step_id"] == "choose_entity"
    assert data["description_placeholders"]["current"].endswith(
        f"({_current_entity(hass, mock_config_entry, LINE_CROSSING)})"
    )
    copies = [
        entity_registry.async_get_or_create(
            Platform.BINARY_SENSOR,
            DOMAIN,
            f"{old_id}{TAMPER}",
            config_entry=mock_config_entry,
        )
        for old_id in (str(uuid.uuid4()), str(DERIVED))
    ]
    mock_hikcamera.return_value.get_id = DERIVED
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[LINE_CROSSING][0].id}
    )

    assert data["step_id"] == "choose_earlier_entity"
    options = {
        option["value"]
        for option in data["data_schema"][0]["selector"]["select"]["options"]
    }
    assert options == {copy.id for copy in copies}


async def test_an_entity_disabled_by_a_derived_copy_asked_about_stays(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    own_id: str,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an entity disabled by a derived copy the setup asks about is asked too.

    Moved to the entry's ID, it would go to the entry's device, and be enabled
    there if the user kept the copy that disabled it.
    """
    device, _ = await _set_up_before_the_derived_id(
        hass, mock_hikcamera, mock_config_entry, own_id
    )
    device_registry.async_update_device(
        device.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    gone = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{DERIVED}_a_setting_no_longer_reported",
        config_entry=mock_config_entry,
        device_id=device.id,
        disabled_by=er.RegistryEntryDisabler.DEVICE,
    )
    mock_hikcamera.return_value.get_id = DERIVED

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(gone.entity_id).unique_id == gone.unique_id
    issue = issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))
    assert [
        Platform.BINARY_SENSOR,
        "_a_setting_no_longer_reported",
    ] in json.loads(issue.data["entities"])


@pytest.mark.usefixtures("own_id", "mock_hik_nvr")
async def test_an_entity_of_a_disabled_nvr_stays_disabled_by_it_after_a_repair(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a repair that keeps the current ones leaves an entity to its NVR.

    The entity names a channel that has no device: the linking keeps it disabled for
    the platforms, which do not run after this repair. Enabling the NVR must still
    enable it.
    """
    # Only devices to choose from: keeping the current one needs no reload.
    await _set_up_with_ties(hass, freezer, mock_config_entry, rests=())
    nvr = _current_device(hass, mock_config_entry)
    gone = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{mock_config_entry.unique_id}_Line Crossing_3",
        config_entry=mock_config_entry,
        device_id=nvr.id,
    )
    device_registry.async_update_device(nvr.id, disabled_by=dr.DeviceEntryDisabler.USER)
    assert entity_registry.async_get(gone.entity_id).disabled_by is (
        er.RegistryEntryDisabler.DEVICE
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]

    data = await process_repair_fix_flow(client, flow_id, json={"keep": nvr.id})
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    left = entity_registry.async_get(gone.entity_id)
    assert left.device_id == nvr.id
    assert left.disabled_by is er.RegistryEntryDisabler.DEVICE


@pytest.mark.usefixtures("own_id", "mock_hik_nvr")
async def test_an_entity_of_no_channel_left_on_a_disabled_channel_goes_to_its_nvr(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a repair that keeps the current ones moves it off another channel.

    It names a channel that has no device, and is on a disabled one: no setup
    follows to move it, so it goes to the NVR now, still disabled.
    """
    await _set_up_with_ties(hass, freezer, mock_config_entry, rests=())
    nvr = _current_device(hass, mock_config_entry)
    channel = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_config_entry.unique_id}_1"), mock_config_entry.entry_id
    )
    assert channel is not None
    stray = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{mock_config_entry.unique_id}_Line Crossing_3",
        config_entry=mock_config_entry,
        device_id=channel.id,
    )
    device_registry.async_update_device(
        channel.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    assert entity_registry.async_get(stray.entity_id).disabled_by is (
        er.RegistryEntryDisabler.DEVICE
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))

    data = await process_repair_fix_flow(client, data["flow_id"], json={"keep": nvr.id})
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    moved = entity_registry.async_get(stray.entity_id)
    assert moved.device_id == nvr.id
    assert moved.disabled_by is not None


@pytest.mark.usefixtures("own_id", "mock_hik_nvr")
async def test_a_channel_entity_moved_back_to_its_disabled_device_stays_disabled_by_it(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an entity of a channel the replaced NVR stays the device of.

    Its entities move to the kept NVR, enabled, then those of the channel back to
    it, disabled: enabling it must enable them again.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    # As an earlier setup of the NVR registered it.
    device_registry.async_update_device(earlier.devices[0].id, model="NVR")
    current = _current_device(hass, mock_config_entry)
    device_registry.async_update_device(
        current.id,
        new_identifiers={
            *current.identifiers,
            (DOMAIN, f"{mock_config_entry.unique_id}_2"),
        },
    )
    channel = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{mock_config_entry.unique_id}_Line Crossing_2",
        config_entry=mock_config_entry,
        device_id=current.id,
    )
    device_registry.async_update_device(
        current.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    assert entity_registry.async_get(channel.entity_id).disabled_by is (
        er.RegistryEntryDisabler.DEVICE
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    assert data["step_id"] == "choose_device"

    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.devices[0].id}
    )
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    left = entity_registry.async_get(channel.entity_id)
    assert left.device_id == current.id
    assert left.disabled_by is er.RegistryEntryDisabler.DEVICE


@pytest.mark.usefixtures("own_id", "mock_hik_nvr")
async def test_a_channel_entity_of_a_replaced_nvr_stays_enabled_with_a_disabled_one(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an entity of a channel the replaced NVR stays the device of.

    Kept on it: moved to the kept NVR, disabled, then back, it would stay disabled.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    kept = earlier.devices[0]
    # As an earlier setup of the NVR registered it, then the user disabled it.
    device_registry.async_update_device(
        kept.id, model="NVR", disabled_by=dr.DeviceEntryDisabler.USER
    )
    current = _current_device(hass, mock_config_entry)
    device_registry.async_update_device(
        current.id,
        new_identifiers={
            *current.identifiers,
            (DOMAIN, f"{mock_config_entry.unique_id}_2"),
        },
    )
    channel = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{mock_config_entry.unique_id}_Line Crossing_2",
        config_entry=mock_config_entry,
        device_id=current.id,
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    assert data["step_id"] == "choose_device"

    data = await process_repair_fix_flow(client, flow_id, json={"keep": kept.id})
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    left = entity_registry.async_get(channel.entity_id)
    assert left.device_id == current.id
    assert left.disabled_by is None


@pytest.mark.parametrize(
    ("domain", "rest"),
    [
        (Platform.SWITCH, "_alarm_output_201"),
        (Platform.SWITCH, "_alarm_input_201"),
        (Platform.BINARY_SENSOR, "_alarm_input_state_201"),
    ],
)
@pytest.mark.usefixtures("own_id", "mock_hik_nvr")
async def test_a_port_of_a_channel_of_a_replaced_nvr_stays_on_its_channel(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    domain: Platform,
    rest: str,
) -> None:
    """Test an alarm port of a camera behind the NVR stays on its channel's device.

    Its ID, channel x 100 + port, names the channel: moved to the kept NVR, no
    setup that no longer finds the port would move it back.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    kept = earlier.devices[0]
    device_registry.async_update_device(kept.id, model="NVR")
    current = _current_device(hass, mock_config_entry)
    device_registry.async_update_device(
        current.id,
        new_identifiers={
            *current.identifiers,
            (DOMAIN, f"{mock_config_entry.unique_id}_2"),
        },
    )
    port = entity_registry.async_get_or_create(
        domain,
        DOMAIN,
        f"{mock_config_entry.unique_id}{rest}",
        config_entry=mock_config_entry,
        device_id=current.id,
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]

    data = await process_repair_fix_flow(client, flow_id, json={"keep": kept.id})
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert entity_registry.async_get(port.entity_id).device_id == current.id


@pytest.mark.parametrize(
    ("rest", "channel"),
    [
        ("_alarm_output_201", "_2"),
        ("_alarm_input_state_1203", "_12"),
        # The NVR's own.
        ("_alarm_output_1", None),
        ("_alarm_input_16", None),
    ],
)
def test_the_channel_an_alarm_port_names(rest: str, channel: str | None) -> None:
    """Test a port of an attached camera names its channel, the NVR's own none."""
    assert _channel_in(rest) == channel


@pytest.mark.usefixtures("own_id", "mock_hik_nvr")
async def test_a_kept_channel_entity_of_a_disabled_nvr_moves_to_the_kept_one(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a chosen channel entity on a disabled earlier NVR goes to the kept one.

    Its channel has no device: left on the earlier NVR, which no setup links again
    while the recorder is away, deleting that copy would delete the entity too.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    kept, other = earlier.devices
    for device in (kept, other):
        # As an earlier setup of the NVR registered it.
        device_registry.async_update_device(device.id, model="NVR")
    device_registry.async_update_device(
        other.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    chosen = earlier.entities[MOTION][1]
    # Its channel has no device, as when the NVR did not report it.
    channel = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_config_entry.unique_id}_1"), mock_config_entry.entry_id
    )
    assert channel is not None
    device_registry.async_remove_device(channel.id)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]

    data = await process_repair_fix_flow(client, flow_id, json={"keep": kept.id})
    # Away: the reload that follows registers no channel device.
    mock_hikcamera.side_effect = requests.exceptions.ConnectionError("away")
    data = await process_repair_fix_flow(client, flow_id, json={"keep": chosen.id})
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    left = entity_registry.async_get(chosen.entity_id)
    assert left.unique_id == f"{mock_config_entry.unique_id}{MOTION}"
    assert left.device_id == kept.id
    # Disabled by the device it was chosen on, as any chosen copy.
    assert left.disabled_by is not None


@pytest.mark.usefixtures("own_id", "mock_hik_nvr")
async def test_a_chosen_channel_entity_keeps_its_state_through_a_disabled_nvr(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an enabled channel entity chosen from a replaced NVR stays enabled.

    Keeping the disabled NVR moves it there first, then the answer for it moves it
    to its enabled channel: not disabled for good on the way.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    kept, other = earlier.devices
    for device in (kept, other):
        # As an earlier setup of the NVR registered it.
        device_registry.async_update_device(device.id, model="NVR")
    device_registry.async_update_device(
        kept.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    # On the NVR the repair replaces, as an earlier setup can leave it.
    replaced = _current_device(hass, mock_config_entry)
    chosen = entity_registry.async_update_entity(
        earlier.entities[MOTION][1].entity_id, device_id=replaced.id
    )
    assert chosen.disabled_by is None
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]

    data = await process_repair_fix_flow(client, flow_id, json={"keep": kept.id})
    data = await process_repair_fix_flow(client, flow_id, json={"keep": chosen.id})
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    left = entity_registry.async_get(chosen.entity_id)
    assert left.unique_id == f"{mock_config_entry.unique_id}{MOTION}"
    assert left.disabled_by is None


@pytest.mark.usefixtures("own_id")
async def test_another_integrations_entity_keeps_a_later_user_disable(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test what a repair noted of another integration's entity ends with it.

    Moved, enabled, onto the disabled NVR kept: a later move must not enable it
    again once the user disabled it.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    current = _current_entity(hass, mock_config_entry, MOTION)
    kept = earlier.devices[0]
    device_registry.async_update_device(
        kept.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    other_entry = MockConfigEntry(domain="other_integration")
    other_entry.add_to_hass(hass)
    foreign = entity_registry.async_get_or_create(
        Platform.SENSOR,
        "other_integration",
        "other-sensor",
        config_entry=other_entry,
        device_id=_current_device(hass, mock_config_entry).id,
    )
    assert foreign.disabled_by is None
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": kept.id})
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": entity_registry.async_get(current).id}
    )
    await hass.async_block_till_done()
    assert data["type"] == "create_entry"
    entity_registry.async_update_entity(
        foreign.entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    device_registry.async_update_device(kept.id, disabled_by=None)

    # Moved again, by a later repair or setup, to a device that is enabled.
    async_link_entity(
        hass,
        mock_config_entry,
        entity_registry.async_get(foreign.entity_id),
        earlier.devices[1].id,
    )

    assert entity_registry.async_get(foreign.entity_id).disabled_by is (
        er.RegistryEntryDisabler.USER
    )


@pytest.mark.usefixtures("own_id", "mock_hik_nvr")
@pytest.mark.parametrize(
    "start",
    # Or on the NVR the repair replaces, as an earlier setup can leave it: moved
    # onto the kept one, disabled, before it waits.
    ["unchosen", "replaced"],
)
@pytest.mark.parametrize(
    ("model", "recorded"),
    [("NVR", {}), ("Camera", {CONF_RECORDER: True})],
    # A recorder that reports the type of a camera, recorded as one.
    ids=["nvr", "recorder"],
)
async def test_a_kept_channel_entity_is_not_disabled_by_a_disabled_kept_nvr(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    start: str,
    model: str,
    recorded: dict[str, bool],
) -> None:
    """Test an enabled channel entity waits for its channel, not on a disabled NVR.

    On the kept NVR, disabled, it would be disabled too, and the setup that
    registers its channel would keep it so.
    """
    mock_hikcamera.return_value.get_type = model
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, **recorded}
    )
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    kept, other = earlier.devices
    for device in (kept, other):
        # As an earlier setup of the NVR registered it.
        device_registry.async_update_device(device.id, model=model)
    device_registry.async_update_device(
        kept.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    starts = {
        "unchosen": other.id,
        "replaced": _current_device(hass, mock_config_entry).id,
    }
    chosen = entity_registry.async_update_entity(
        earlier.entities[MOTION][1].entity_id, device_id=starts[start]
    )
    assert chosen.disabled_by is None
    # Its channel has no device, as when the NVR did not report it.
    channel = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_config_entry.unique_id}_1"), mock_config_entry.entry_id
    )
    assert channel is not None
    device_registry.async_remove_device(channel.id)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]

    data = await process_repair_fix_flow(client, flow_id, json={"keep": kept.id})
    # Away: the reload that follows registers no channel device.
    mock_hikcamera.side_effect = requests.exceptions.ConnectionError("away")
    data = await process_repair_fix_flow(client, flow_id, json={"keep": chosen.id})
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    waiting = entity_registry.async_get(chosen.entity_id)
    assert waiting.disabled_by is None
    # Not on the copy that was not chosen: deleting it keeps the entity.
    assert waiting.device_id is None
    device_registry.async_remove_device(other.id)
    await hass.async_block_till_done()
    assert entity_registry.async_get(chosen.entity_id) is not None
    # Back: the setup registers its channel.
    mock_hikcamera.side_effect = None
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    left = entity_registry.async_get(chosen.entity_id)
    assert left.unique_id == f"{mock_config_entry.unique_id}{MOTION}"
    assert (
        left.device_id
        == device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{mock_config_entry.unique_id}_1"), mock_config_entry.entry_id
        ).id
    )
    assert left.disabled_by is None


@pytest.mark.usefixtures("own_id", "mock_hik_nvr")
async def test_an_entity_on_a_replaced_disabled_device_stays_disabled_on_an_enabled_one(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a kept entity of a removed device is moved as it is after the devices.

    A disabled device replaced by another disabled copy moves its entities to that
    copy, still disabled by it: one of them kept then takes the place of an entity
    on an enabled device, and stays disabled there.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    kept = earlier.devices[0]
    # As an earlier setup of the NVR registered it.
    device_registry.async_update_device(kept.id, model="NVR")
    current = _current_device(hass, mock_config_entry)
    chosen = earlier.entities[MOTION][0]
    entity_registry.async_update_entity(chosen.entity_id, device_id=current.id)
    for device in (kept, current):
        device_registry.async_update_device(
            device.id, disabled_by=dr.DeviceEntryDisabler.USER
        )
    channel = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{mock_config_entry.unique_id}_1")},
    )
    entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{mock_config_entry.unique_id}{MOTION}",
        config_entry=mock_config_entry,
        device_id=channel.id,
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    assert data["step_id"] == "choose_device"

    data = await process_repair_fix_flow(client, flow_id, json={"keep": kept.id})
    data = await process_repair_fix_flow(client, flow_id, json={"keep": chosen.id})
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    left = entity_registry.async_get(chosen.entity_id)
    assert left.unique_id == f"{mock_config_entry.unique_id}{MOTION}"
    assert left.device_id == channel.id
    assert left.disabled_by is not None


@pytest.mark.usefixtures("own_id")
async def test_an_entity_of_a_replaced_camera_moves_despite_a_channel_left_on_it(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a camera's entities all go to the kept device.

    A channel identifier left from when it was set up as an NVR names no device
    of its own: a camera's entities are all on its device.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    kept = earlier.devices[0]
    current = _current_device(hass, mock_config_entry)
    device_registry.async_update_device(
        current.id,
        new_identifiers={
            *current.identifiers,
            (DOMAIN, f"{mock_config_entry.unique_id}_1"),
        },
    )
    event = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{mock_config_entry.unique_id}_Line Crossing_1",
        config_entry=mock_config_entry,
        device_id=current.id,
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]

    data = await process_repair_fix_flow(client, flow_id, json={"keep": kept.id})
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert entity_registry.async_get(event.entity_id).device_id == kept.id


@pytest.mark.usefixtures("own_id", "mock_hik_nvr")
async def test_a_kept_nvr_that_is_also_a_kept_channel_is_not_linked_to_itself(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test keeping an earlier NVR that also holds a kept channel's identifier.

    The setup links it through the current NVR, as that channel: replacing the
    current NVR with it must not link it through itself.
    """
    earlier = _register_ties(hass, freezer, mock_config_entry)
    kept = earlier.devices[0]
    device_registry.async_update_device(
        kept.id,
        new_identifiers={
            *kept.identifiers,
            (DOMAIN, f"{mock_config_entry.unique_id}_1"),
        },
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert device_registry.async_get(kept.id).via_device_id == (
        _current_device(hass, mock_config_entry).id
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    assert data["step_id"] == "choose_device"

    data = await process_repair_fix_flow(client, flow_id, json={"keep": kept.id})
    assert data["step_id"] == "choose_earlier_entity"
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert device_registry.async_get(kept.id).via_device_id is None


@pytest.mark.usefixtures("own_id", "mock_hik_nvr")
async def test_a_kept_nvr_is_not_left_linked_through_a_current_one_that_stays(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test keeping an earlier NVR linked through a current one that stays.

    The current NVR stays as the device of a channel, which is linked through the
    kept one: the kept one linked through it would make a loop.
    """
    earlier = _register_ties(hass, freezer, mock_config_entry)
    kept = earlier.devices[0]
    device_registry.async_update_device(
        kept.id,
        new_identifiers={
            *kept.identifiers,
            (DOMAIN, f"{mock_config_entry.unique_id}_1"),
        },
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    current = _current_device(hass, mock_config_entry)
    assert device_registry.async_get(kept.id).via_device_id == current.id
    # The device of a channel that no setup registered on its own.
    device_registry.async_update_device(
        current.id,
        new_identifiers={
            *current.identifiers,
            (DOMAIN, f"{mock_config_entry.unique_id}_2"),
        },
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    assert data["step_id"] == "choose_device"

    data = await process_repair_fix_flow(client, flow_id, json={"keep": kept.id})
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert device_registry.async_get(kept.id).via_device_id is None
    assert device_registry.async_get(current.id).via_device_id == kept.id


@pytest.mark.usefixtures("own_id", "mock_hik_nvr")
async def test_a_kept_nvr_is_not_left_linked_through_a_bridge_to_a_channel(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test keeping an earlier NVR linked to a channel through another device.

    Not its parent, but its parent's: the channel linked through the kept NVR
    would still make a loop.
    """
    earlier = _register_ties(hass, freezer, mock_config_entry)
    kept = earlier.devices[0]
    device_registry.async_update_device(
        kept.id,
        new_identifiers={
            *kept.identifiers,
            (DOMAIN, f"{mock_config_entry.unique_id}_1"),
        },
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    current = _current_device(hass, mock_config_entry)
    assert device_registry.async_get(kept.id).via_device_id == current.id
    bridge = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={("bridge", "between")},
        via_device_id=current.id,
    )
    device_registry.async_update_device(kept.id, via_device_id=bridge.id)
    # The device of a channel that no setup registered on its own.
    device_registry.async_update_device(
        current.id,
        new_identifiers={
            *current.identifiers,
            (DOMAIN, f"{mock_config_entry.unique_id}_2"),
        },
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    assert data["step_id"] == "choose_device"

    data = await process_repair_fix_flow(client, flow_id, json={"keep": kept.id})
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": earlier.entities[MOTION][0].id}
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert device_registry.async_get(kept.id).via_device_id is None
    assert device_registry.async_get(current.id).via_device_id == kept.id


@pytest.mark.usefixtures("own_id")
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
async def test_a_device_of_another_entry_stays_linked_through_two_answers(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a device linked through one that two answers replace stays linked.

    The current device is the recorder and a channel at once: the first answer
    leaves it, as it stays for the other, and the second removes it.
    """
    camera = mock_hikcamera.return_value
    camera.get_type = "NVR"
    camera.current_event_states = {}
    camera.get_event_triggers.return_value = {}
    now = dt_util.utcnow()
    freezer.move_to("2024-01-01T00:00:00+00:00")
    made_up = [str(uuid.uuid4()) for _ in range(2)]
    for rest in ("", "_2"):
        for earlier in made_up:
            device_registry.async_get_or_create(
                config_entry_id=mock_config_entry.entry_id,
                identifiers={(DOMAIN, earlier + rest)},
            )
    freezer.move_to(now)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    current = _current_device(hass, mock_config_entry)
    device_registry.async_update_device(
        current.id,
        new_identifiers={
            *current.identifiers,
            (DOMAIN, f"{mock_config_entry.unique_id}_2"),
        },
    )
    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    other = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        identifiers={("other", "device")},
        via_device_id=current.id,
    )
    assert other.via_device_id == current.id
    nvrs, channels = (
        [
            device_registry.async_get_device_by_identifier(
                (DOMAIN, earlier + rest), mock_config_entry.entry_id
            )
            for earlier in made_up
        ]
        for rest in ("", "_2")
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    assert data["step_id"] == "choose_device"
    data = await process_repair_fix_flow(client, flow_id, json={"keep": nvrs[0].id})
    assert data["step_id"] == "choose_device"
    data = await process_repair_fix_flow(client, flow_id, json={"keep": channels[0].id})
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert device_registry.async_get(current.id) is None
    # Removed by the answer about the channel: linked through the channel kept.
    assert device_registry.async_get(other.id).via_device_id == channels[0].id


@pytest.mark.usefixtures("own_id")
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
async def test_a_replaced_channel_takes_only_its_own_entities_off_the_nvr(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test replacing a channel of the device that stays the NVR moves its own only.

    The NVR's entities, and those of a channel no longer reported, stay on it: no
    setup would move them back. So do those of a camera whose complete ID only
    starts like the channel's, and an earlier channel linked through it.
    """
    camera = mock_hikcamera.return_value
    camera.get_type = "NVR"
    camera.current_event_states = {}
    camera.get_event_triggers.return_value = {}
    now = dt_util.utcnow()
    freezer.move_to("2024-01-01T00:00:00+00:00")
    made_up = [str(uuid.uuid4()) for _ in range(2)]
    for earlier in made_up:
        device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, f"{earlier}_2")},
            model="NVR channel",
        )
    freezer.move_to(now)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    own = mock_config_entry.unique_id
    current = _current_device(hass, mock_config_entry)
    device_registry.async_update_device(
        current.id, new_identifiers={*current.identifiers, (DOMAIN, f"{own}_2")}
    )
    channels = [
        device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{earlier}_2"), mock_config_entry.entry_id
        )
        for earlier in made_up
    ]
    entities = {
        rest: entity_registry.async_get_or_create(
            Platform.BINARY_SENSOR,
            DOMAIN,
            f"{own}{rest}",
            config_entry=mock_config_entry,
            device_id=current.id,
        )
        for rest in (
            "_Line Crossing_2",
            "_Line Crossing_3",
            "_Disk Full",
            "_2_camera_Motion_1",
            # Of a device whose ID only starts like the NVR's.
            "12_intrusion_detection",
            # An alarm input of the NVR, and one of the camera on channel 2.
            "_alarm_input_state_1",
            "_alarm_input_state_201",
        )
    }
    sibling = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{uuid.uuid4()}_4")},
        via_device_id=current.id,
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    assert data["step_id"] == "choose_device"
    data = await process_repair_fix_flow(client, flow_id, json={"keep": channels[0].id})
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert {
        rest: entity_registry.async_get(entity.entity_id).device_id
        for rest, entity in entities.items()
    } == {
        "_Line Crossing_2": channels[0].id,
        "_Line Crossing_3": current.id,
        "_Disk Full": current.id,
        "_2_camera_Motion_1": current.id,
        "12_intrusion_detection": current.id,
        "_alarm_input_state_1": current.id,
        "_alarm_input_state_201": channels[0].id,
    }
    assert device_registry.async_get(sibling.id).via_device_id == current.id


@pytest.mark.usefixtures("own_id")
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.parametrize(
    "other_form",
    # The other's complete ID can start with this one's, as a device's own.
    ["DS-OTHER", "{own}_camera"],
    ids=["another", "longer"],
)
async def test_a_replaced_nvr_leaves_the_entities_of_another_id_it_stays(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    other_form: str,
) -> None:
    """Test replacing the NVR moves only the entities of the entry's ID.

    The device stays that of another ID: its entities stay on it.
    """
    camera = mock_hikcamera.return_value
    camera.get_type = "NVR"
    camera.current_event_states = {}
    camera.get_event_triggers.return_value = {}
    now = dt_util.utcnow()
    freezer.move_to("2024-01-01T00:00:00+00:00")
    made_up = [str(uuid.uuid4()) for _ in range(2)]
    for earlier in made_up:
        device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, earlier)},
        )
    freezer.move_to(now)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    own = mock_config_entry.unique_id
    other = other_form.format(own=own)
    current = _current_device(hass, mock_config_entry)
    device_registry.async_update_device(
        current.id, new_identifiers={*current.identifiers, (DOMAIN, other)}
    )
    entities = {
        unique_id: entity_registry.async_get_or_create(
            Platform.BINARY_SENSOR,
            DOMAIN,
            unique_id,
            config_entry=mock_config_entry,
            device_id=current.id,
        )
        for unique_id in (f"{own}_Disk Full", f"{other}_Disk Full")
    }
    kept = device_registry.async_get_device_by_identifier(
        (DOMAIN, made_up[0]), mock_config_entry.entry_id
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    assert data["step_id"] == "choose_device"
    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"keep": kept.id}
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert {
        unique_id: entity_registry.async_get(entity.entity_id).device_id
        for unique_id, entity in entities.items()
    } == {f"{own}_Disk Full": kept.id, f"{other}_Disk Full": current.id}


@pytest.mark.usefixtures("own_id")
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.parametrize(
    "other_form",
    # The other's complete ID can start with this one's, as a device's own.
    ["DS-OTHER", "{own}_camera"],
    ids=["another", "longer"],
)
async def test_a_replaced_nvr_leaves_the_channels_of_another_id_it_stays(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    other_form: str,
) -> None:
    """Test replacing the NVR relinks only the channels of the entry's ID.

    The device stays that of another recorder: its channels stay linked to it.
    """
    camera = mock_hikcamera.return_value
    camera.get_type = "NVR"
    camera.current_event_states = {}
    camera.get_event_triggers.return_value = {}
    now = dt_util.utcnow()
    freezer.move_to("2024-01-01T00:00:00+00:00")
    made_up = [str(uuid.uuid4()) for _ in range(2)]
    for earlier in made_up:
        device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, earlier)},
        )
    freezer.move_to(now)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    own = mock_config_entry.unique_id
    other = other_form.format(own=own)
    current = _current_device(hass, mock_config_entry)
    device_registry.async_update_device(
        current.id, new_identifiers={*current.identifiers, (DOMAIN, other)}
    )
    channels = {
        identifier: device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, identifier)},
            via_device_id=current.id,
        )
        for identifier in (f"{own}_1", f"{other}_1")
    }
    kept = device_registry.async_get_device_by_identifier(
        (DOMAIN, made_up[0]), mock_config_entry.entry_id
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    assert data["step_id"] == "choose_device"
    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"keep": kept.id}
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert {
        identifier: device_registry.async_get(channel.id).via_device_id
        for identifier, channel in channels.items()
    } == {f"{own}_1": kept.id, f"{other}_1": current.id}


@pytest.mark.usefixtures("own_id")
@pytest.mark.parametrize(
    ("disabler", "stays_disabled"),
    [(dr.DeviceEntryDisabler.USER, True), (dr.DeviceEntryDisabler.CONFIG_ENTRY, False)],
)
async def test_an_entity_of_a_disabled_entry_and_device_stays_disabled_on_a_move(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    disabler: dr.DeviceEntryDisabler,
    stays_disabled: bool,
) -> None:
    """Test an entity its entry disabled stays disabled if its device did too.

    The repair of a disabled entry moves it off the device it removes: on the kept
    one, enabling the entry would enable it.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    current = _current_device(hass, mock_config_entry)
    motion = _current_entity(hass, mock_config_entry, MOTION)
    await hass.config_entries.async_set_disabled_by(
        mock_config_entry.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()
    device_registry.async_update_device(current.id, disabled_by=disabler)
    assert entity_registry.async_get(motion).disabled_by is (
        er.RegistryEntryDisabler.CONFIG_ENTRY
    )

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": earlier.devices[0].id})
    data = await process_repair_fix_flow(
        client,
        flow_id,
        json={"keep": _current_entity_id(hass, mock_config_entry, MOTION)},
    )
    await hass.async_block_till_done()
    assert data["type"] == "create_entry"
    assert entity_registry.async_get(motion).device_id == earlier.devices[0].id

    await hass.config_entries.async_set_disabled_by(mock_config_entry.entry_id, None)
    await hass.async_block_till_done()

    assert entity_registry.async_get(motion).disabled is stays_disabled


@pytest.mark.usefixtures("own_id")
@pytest.mark.parametrize(
    ("disabler", "stays_disabled"),
    [(dr.DeviceEntryDisabler.USER, True), (None, False)],
)
async def test_another_entrys_entity_on_a_device_of_a_disabled_entry_is_moved(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    disabler: dr.DeviceEntryDisabler | None,
    stays_disabled: bool,
) -> None:
    """Test a helper the entry's devices disable is enabled with the entry again.

    It is disabled by its device, which only the entry disabled: kept disabled on
    the move, it would stay so once the entry is enabled.
    """
    earlier = await _set_up_with_ties(hass, freezer, mock_config_entry)
    current = _current_device(hass, mock_config_entry)
    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    helper = entity_registry.async_get_or_create(
        "sensor", "other", "helper", config_entry=other_entry, device_id=current.id
    )
    device_registry.async_update_device(current.id, disabled_by=disabler)
    await hass.config_entries.async_set_disabled_by(
        mock_config_entry.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert entity_registry.async_get(helper.entity_id).disabled_by is (
        er.RegistryEntryDisabler.DEVICE
    )

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    await process_repair_fix_flow(client, flow_id, json={"keep": earlier.devices[0].id})
    data = await process_repair_fix_flow(
        client,
        flow_id,
        json={"keep": _current_entity_id(hass, mock_config_entry, MOTION)},
    )
    await hass.async_block_till_done()
    assert data["type"] == "create_entry"
    assert (
        entity_registry.async_get(helper.entity_id).device_id == earlier.devices[0].id
    )

    await hass.config_entries.async_set_disabled_by(mock_config_entry.entry_id, None)
    await hass.async_block_till_done()

    assert entity_registry.async_get(helper.entity_id).disabled is stays_disabled


@pytest.mark.usefixtures("own_id", "mock_hik_nvr")
async def test_an_entity_of_a_channel_not_kept_goes_to_the_nvr(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the setup routes an NVR's entities by their unique ID.

    Not by the device they are on: a kept channel would keep an entity of a channel
    no longer reported, or of the NVR, and no setup moves it again.
    """
    own = str(mock_config_entry.unique_id)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_RANDOM_ID: True}
    )
    channel = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{own}_1")},
    )
    entities = {
        rest: entity_registry.async_get_or_create(
            Platform.BINARY_SENSOR,
            DOMAIN,
            f"{own}{rest}",
            config_entry=mock_config_entry,
            device_id=channel.id,
        )
        for rest in ("_Line Crossing_1", "_Line Crossing_3", "_Disk Full")
    }

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    nvr = _current_device(hass, mock_config_entry)
    assert {
        rest: entity_registry.async_get(entity.entity_id).device_id
        for rest, entity in entities.items()
    } == {
        "_Line Crossing_1": channel.id,
        "_Line Crossing_3": nvr.id,
        "_Disk Full": nvr.id,
    }


@pytest.mark.usefixtures("own_id", "mock_hik_nvr")
async def test_an_entity_of_a_channel_registered_later_stays_enabled(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an entity of a channel the platforms register is not left disabled.

    Linked to the disabled NVR before they ran, it would be disabled by it, and
    then by the integration on its enabled channel.
    """
    own = str(mock_config_entry.unique_id)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_RANDOM_ID: True}
    )
    nvr = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, own)},
        model="NVR",
    )
    device_registry.async_update_device(nvr.id, disabled_by=dr.DeviceEntryDisabler.USER)
    entity = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{own}_Line Crossing_1",
        config_entry=mock_config_entry,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    linked = entity_registry.async_get(entity.entity_id)
    channel = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{own}_1"), mock_config_entry.entry_id
    )
    assert channel is not None
    assert linked.device_id == channel.id
    assert linked.disabled_by is None


@pytest.mark.usefixtures("own_id")
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
async def test_a_kept_nvr_registered_as_a_channel_takes_the_replaced_ones_model(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the channels' entities stay on their devices with such an NVR kept.

    The linking pass tells an NVR by its model: a copy registered as a channel,
    as one that was both, would take the channels' entities onto the recorder.
    """
    camera = mock_hikcamera.return_value
    camera.get_type = "NVR"
    camera.current_event_states = {}
    camera.get_event_triggers.return_value = {}
    now = dt_util.utcnow()
    freezer.move_to("2024-01-01T00:00:00+00:00")
    made_up = [str(uuid.uuid4()) for _ in range(2)]
    mock_config_entry.add_to_hass(hass)
    copies = [
        device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, earlier)},
            model="NVR channel",
            # Disabled by the user: what moves on it is disabled with it.
            disabled_by=dr.DeviceEntryDisabler.USER,
        )
        for earlier in made_up
    ]
    freezer.move_to(now)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    own = mock_config_entry.unique_id
    current = _current_device(hass, mock_config_entry)
    channel = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{own}_2")},
        via_device_id=current.id,
    )
    event = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{own}_Line Crossing_2",
        config_entry=mock_config_entry,
        device_id=channel.id,
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    assert data["step_id"] == "choose_device"
    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"keep": copies[0].id}
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    assert device_registry.async_get(copies[0].id).model == current.model == "NVR"
    left = entity_registry.async_get(event.entity_id)
    assert left.device_id == channel.id
    assert left.disabled_by is None


@pytest.mark.usefixtures("own_id")
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
async def test_a_device_declined_as_the_nvr_is_still_adopted_as_a_channel(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a copy declined for one identity is still one for its others.

    One device can be the recorder and a channel: declining it as the recorder
    says nothing of the channel.
    """
    camera = mock_hikcamera.return_value
    camera.get_type = "NVR"
    camera.current_event_states = {}
    camera.get_event_triggers.return_value = {}
    made_up = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, made_up), (DOMAIN, f"{made_up}_2")},
    )
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, CONF_DECLINED: [declined_copy(device.id)]},
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    own = mock_config_entry.unique_id
    identifiers = device_registry.async_get(device.id).identifiers
    assert (DOMAIN, made_up) in identifiers
    assert (DOMAIN, f"{own}_2") in identifiers


@pytest.mark.usefixtures("own_id")
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
async def test_a_device_declined_as_the_nvr_is_still_offered_as_a_channel(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a repair offers a copy declined for another identity of it."""
    camera = mock_hikcamera.return_value
    camera.get_type = "NVR"
    camera.current_event_states = {}
    camera.get_event_triggers.return_value = {}
    now = dt_util.utcnow()
    freezer.move_to("2024-01-01T00:00:00+00:00")
    made_up = [str(uuid.uuid4()) for _ in range(2)]
    mock_config_entry.add_to_hass(hass)
    both = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, made_up[0]), (DOMAIN, f"{made_up[0]}_2")},
    )
    other = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{made_up[1]}_2")},
        model="NVR channel",
    )
    freezer.move_to(now)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, CONF_DECLINED: [declined_copy(both.id)]},
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))

    assert data["step_id"] == "choose_earlier_device"
    assert {
        option["value"]
        for option in data["data_schema"][0]["selector"]["select"]["options"]
    } == {both.id, other.id}


@pytest.mark.usefixtures("own_id")
async def test_the_identity_a_device_was_declined_for_is_recorded(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a device not kept for a channel is declined for that channel only."""
    camera = mock_hikcamera.return_value
    camera.get_type = "NVR"
    camera.current_event_states = {}
    camera.get_event_triggers.return_value = {}
    now = dt_util.utcnow()
    freezer.move_to("2024-01-01T00:00:00+00:00")
    made_up = [str(uuid.uuid4()) for _ in range(2)]
    for earlier in made_up:
        device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, f"{earlier}_2")},
            model="NVR channel",
        )
    freezer.move_to(now)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    channels = [
        device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{earlier}_2"), mock_config_entry.entry_id
        )
        for earlier in made_up
    ]
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    data = await process_repair_fix_flow(
        client, data["flow_id"], json={"keep": channels[0].id}
    )
    await hass.async_block_till_done()

    assert data["type"] == "create_entry"
    declined = mock_config_entry.data[CONF_DECLINED]
    assert declined_copy(channels[1].id, "_2") in declined
    assert channels[1].id not in declined


async def test_declined_copies_are_not_adopted_once_the_kept_ones_are_gone(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    own_id: str,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test copies the user did not keep stay as they are after the kept ones go.

    A setup would otherwise take them as the first copies, bringing back what the
    user chose not to keep.
    """
    device, motion = await _set_up_before_the_derived_id(
        hass, mock_hikcamera, mock_config_entry, own_id
    )
    mock_hikcamera.return_value.get_id = DERIVED
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, _issue_id(mock_config_entry))
    flow_id = data["flow_id"]
    data = await process_repair_fix_flow(
        client, flow_id, json={"keep": _current_device(hass, mock_config_entry).id}
    )
    data = await process_repair_fix_flow(
        client,
        flow_id,
        json={"keep": _current_entity_id(hass, mock_config_entry, MOTION)},
    )
    assert data["type"] == "create_entry"
    await hass.async_block_till_done()
    entity_registry.async_remove(_current_entity(hass, mock_config_entry, MOTION))
    device_registry.async_remove_device(_current_device(hass, mock_config_entry).id)

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert device_registry.async_get(device.id).identifiers == {(DOMAIN, str(DERIVED))}
    assert entity_registry.async_get(motion.entity_id).unique_id == motion.unique_id
    assert not issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry))
