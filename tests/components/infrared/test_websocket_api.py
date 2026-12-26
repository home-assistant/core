"""Tests for the Infrared websocket API."""

import pytest
from pytest_homeassistant.common import MockConfigEntry, MockModule, mock_integration
from pytest_homeassistant.components.infrared import (
    EMITTER_ENTITY_ID,
    RECEIVER_ENTITY_ID,
)
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.config_entries import SOURCE_IGNORE, ConfigEntryDisabler
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er


@pytest.mark.usefixtures(
    "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
)
async def test_list_consumers(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test listing the config entries that use infrared entities."""
    mock_integration(hass, MockModule("ir_consumer", dependencies=["infrared"]))
    mock_integration(
        hass,
        MockModule("ir_after", partial_manifest={"after_dependencies": ["infrared"]}),
    )
    mock_integration(hass, MockModule("unrelated"))
    emitter_uuid = entity_registry.async_get(EMITTER_ENTITY_ID).id

    both = MockConfigEntry(
        domain="ir_consumer",
        data={
            "infrared_entity_id": EMITTER_ENTITY_ID,
            "infrared_receiver_entity_id": RECEIVER_ENTITY_ID,
            "name": "LG TV",
            "channel": 3,
        },
    )
    by_uuid_in_options = MockConfigEntry(
        domain="ir_consumer", options={"emitter": emitter_uuid}
    )
    after = MockConfigEntry(
        domain="ir_after",
        data={"emitter": EMITTER_ENTITY_ID},
        options={"emitter": EMITTER_ENTITY_ID},
    )
    disabled = MockConfigEntry(
        domain="ir_consumer",
        disabled_by=ConfigEntryDisabler.USER,
        data={"emitter": EMITTER_ENTITY_ID},
    )
    for entry in (
        both,
        by_uuid_in_options,
        after,
        disabled,
        MockConfigEntry(domain="unrelated", data={"emitter": EMITTER_ENTITY_ID}),
        MockConfigEntry(domain="missing", data={"emitter": EMITTER_ENTITY_ID}),
        MockConfigEntry(
            domain="ir_consumer",
            data={"light": "light.kitchen", "nested": {"emitter": EMITTER_ENTITY_ID}},
        ),
        MockConfigEntry(
            domain="ir_consumer",
            source=SOURCE_IGNORE,
            data={"emitter": EMITTER_ENTITY_ID},
        ),
    ):
        entry.add_to_hass(hass)

    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "infrared/list_consumers"})
    response = await client.receive_json()

    assert response["success"]
    assert response["result"] == {
        "consumers": [
            {
                "config_entry_id": both.entry_id,
                "entity_ids": [EMITTER_ENTITY_ID, RECEIVER_ENTITY_ID],
            },
            {
                "config_entry_id": by_uuid_in_options.entry_id,
                "entity_ids": [EMITTER_ENTITY_ID],
            },
            {"config_entry_id": after.entry_id, "entity_ids": [EMITTER_ENTITY_ID]},
            {"config_entry_id": disabled.entry_id, "entity_ids": [EMITTER_ENTITY_ID]},
        ]
    }


@pytest.mark.usefixtures("init_infrared")
async def test_list_consumers_empty(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test listing consumers when no config entry uses infrared."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "infrared/list_consumers"})
    response = await client.receive_json()

    assert response["success"]
    assert response["result"] == {"consumers": []}


@pytest.mark.usefixtures("init_infrared")
async def test_list_consumers_requires_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    """Test listing consumers is only allowed for admins."""
    client = await hass_ws_client(hass, hass_read_only_access_token)
    await client.send_json_auto_id({"type": "infrared/list_consumers"})
    response = await client.receive_json()

    assert not response["success"]
    assert response["error"]["code"] == "unauthorized"
