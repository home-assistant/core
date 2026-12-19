"""Test ViCare binary sensors."""

from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import async_update_entity

from . import MODULE, setup_integration
from .conftest import Fixture, MockPyViCare


@pytest.mark.parametrize(
    "entity_id",
    [
        "burner",
        "heating_circuit_0_circulation_pump",
        "heating_circuit_0_frost_protection",
    ],
)
async def test_binary_sensors(
    hass: HomeAssistant,
    mock_vicare_gas_boiler: MagicMock,
    snapshot: SnapshotAssertion,
    entity_id: str,
) -> None:
    """Test the ViCare binary sensor."""
    assert hass.states.get(f"binary_sensor.model0_{entity_id}") == snapshot


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    fixtures: list[Fixture] = [
        Fixture({"type:boiler"}, "vicare/Vitodens300W.json"),
        Fixture({"type:radiator"}, "vicare/ZigbeeTRV.json"),
        Fixture({"type:repeater"}, "vicare/ZigbeeRepeater.json"),
        # FHT main and channel are the same physical zigbee node, so they share
        # a gateway; this lets the channel link to the main via via_device.
        Fixture({"type:fhtMain"}, "vicare/FHTMain.json", gateway_id="fht_gateway"),
        Fixture(
            {"type:fhtChannel"},
            "vicare/FHTChannel.json",
            gateway_id="fht_gateway",
            device_id="zigbee-################-2",
        ),
        Fixture({"type:virtual;smartRoomControl"}, "vicare/RoomControl.json"),
    ]
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=MockPyViCare(fixtures)),
        patch(f"{MODULE}.PLATFORMS", [Platform.BINARY_SENSOR]),
    ):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_holiday(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the holiday program while it is scheduled."""
    vicare = MockPyViCare([Fixture({"type:heatpump"}, "vicare/Vitocal250A.json")])
    for feature in vicare.services["gateway0"]._features["deviceId0"]:
        if feature["feature"] == "heating.operating.programs.holiday":
            feature["properties"]["active"]["value"] = True
            feature["properties"]["start"]["value"] = "2026-11-02"
            feature["properties"]["end"]["value"] = "2026-11-15"
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=vicare),
        patch(f"{MODULE}.PLATFORMS", [Platform.BINARY_SENSOR, Platform.SENSOR]),
    ):
        await setup_integration(hass, mock_config_entry)

    for entity_id in (
        "binary_sensor.model0_holiday",
        "binary_sensor.model0_holiday_at_home",
    ):
        await async_update_entity(hass, entity_id)

    assert hass.states.get("binary_sensor.model0_holiday").state == STATE_ON
    assert hass.states.get("sensor.model0_holiday_start").state == "2026-11-02"
    assert hass.states.get("sensor.model0_holiday_end").state == "2026-11-15"
    # the device reports 2000-01-01 for a holiday at home that is not scheduled
    assert hass.states.get("binary_sensor.model0_holiday_at_home").state == STATE_OFF
    assert hass.states.get("sensor.model0_holiday_at_home_start").state == STATE_UNKNOWN


async def test_boiler_internal_pump(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the internal pump of the boiler while it runs."""
    vicare = MockPyViCare([Fixture({"type:heatpump"}, "vicare/Vitocal250A.json")])
    pump = next(
        feature
        for feature in vicare.services["gateway0"]._features["deviceId0"]
        if feature["feature"] == "heating.boiler.pumps.internal"
    )
    pump["properties"]["status"]["value"] = "on"
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=vicare),
        patch(f"{MODULE}.PLATFORMS", [Platform.BINARY_SENSOR]),
    ):
        await setup_integration(hass, mock_config_entry)

    entity_id = "binary_sensor.model0_internal_pump"
    await async_update_entity(hass, entity_id)

    assert hass.states.get(entity_id).state == STATE_ON


@pytest.mark.parametrize(
    ("properties", "expected_state"),
    [
        pytest.param({"enabled": False}, STATE_OFF, id="disabled"),
        pytest.param({"enabled": True, "active": False}, STATE_OFF, id="idle"),
        pytest.param({"enabled": True, "active": True}, STATE_ON, id="running"),
    ],
)
async def test_dhw_hygiene(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    properties: dict[str, bool],
    expected_state: str,
) -> None:
    """Test the legionella protection of the domestic hot water."""
    vicare = MockPyViCare([Fixture({"type:heatpump"}, "vicare/Vitocal250A.json")])
    hygiene = next(
        feature
        for feature in vicare.services["gateway0"]._features["deviceId0"]
        if feature["feature"] == "heating.dhw.hygiene"
    )
    hygiene["properties"] = {
        name: {"type": "boolean", "value": value} for name, value in properties.items()
    }
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=vicare),
        patch(f"{MODULE}.PLATFORMS", [Platform.BINARY_SENSOR]),
    ):
        await setup_integration(hass, mock_config_entry)

    entity_id = "binary_sensor.model0_dhw_legionella_protection"
    await async_update_entity(hass, entity_id)

    assert hass.states.get(entity_id).state == expected_state


@pytest.mark.parametrize(
    ("active", "expected_state"),
    [
        pytest.param(False, STATE_OFF, id="inactive"),
        pytest.param(True, STATE_ON, id="active"),
    ],
)
@pytest.mark.parametrize(
    ("feature_name", "entity_id"),
    [
        pytest.param(
            "device.lock.malfunction",
            "binary_sensor.model0_malfunction_lock",
            id="malfunction_lock",
        ),
        pytest.param(
            "device.lock.external",
            "binary_sensor.model0_external_lock",
            id="external_lock",
        ),
    ],
)
async def test_locks(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    feature_name: str,
    entity_id: str,
    active: bool,
    expected_state: str,
) -> None:
    """Test the malfunction and external lock of the device."""
    vicare = MockPyViCare([Fixture({"type:heatpump"}, "vicare/Vitocal250A.json")])
    lock = next(
        feature
        for feature in vicare.services["gateway0"]._features["deviceId0"]
        if feature["feature"] == feature_name
    )
    lock["properties"]["active"]["value"] = active
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=vicare),
        patch(f"{MODULE}.PLATFORMS", [Platform.BINARY_SENSOR]),
    ):
        await setup_integration(hass, mock_config_entry)

    await async_update_entity(hass, entity_id)

    assert hass.states.get(entity_id).state == expected_state


@pytest.mark.parametrize(
    ("entries", "expected_state"),
    [
        pytest.param([], STATE_OFF, id="none"),
        pytest.param(
            [{"errorCode": "S.123", "timestamp": "2026-11-01T10:00:00.000Z"}],
            STATE_ON,
            id="pending",
        ),
    ],
)
async def test_service_message(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entries: list[dict[str, str]],
    expected_state: str,
) -> None:
    """Test the service message sensor."""
    vicare = MockPyViCare([Fixture({"type:heatpump"}, "vicare/Vitocal250A.json")])
    messages = next(
        feature
        for feature in vicare.services["gateway0"]._features["deviceId0"]
        if feature["feature"] == "device.messages.service.raw"
    )
    messages["properties"]["entries"]["value"] = entries
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=vicare),
        patch(f"{MODULE}.PLATFORMS", [Platform.BINARY_SENSOR]),
    ):
        await setup_integration(hass, mock_config_entry)

    entity_id = "binary_sensor.model0_service_message"
    await async_update_entity(hass, entity_id)

    assert hass.states.get(entity_id).state == expected_state


async def test_room_window_and_condensation_risk(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the open window and condensation risk of each room."""
    vicare = MockPyViCare(
        [Fixture({"type:virtual;smartRoomControl"}, "vicare/RoomControl.json")]
    )
    for feature in vicare.services["gateway0"]._features["deviceId0"]:
        if feature["feature"] in (
            "rooms.1.sensors.openWindow",
            "rooms.0.condensationRisk",
        ):
            feature["properties"]["value"]["value"] = True
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=vicare),
        patch(f"{MODULE}.PLATFORMS", [Platform.BINARY_SENSOR]),
    ):
        await setup_integration(hass, mock_config_entry)

    for entity_id, state in (
        ("binary_sensor.model0_room_0_window", STATE_OFF),
        ("binary_sensor.model0_room_0_condensation_risk", STATE_ON),
        ("binary_sensor.model0_room_1_window", STATE_ON),
        ("binary_sensor.model0_room_1_condensation_risk", STATE_OFF),
    ):
        await async_update_entity(hass, entity_id)
        assert hass.states.get(entity_id).state == state
