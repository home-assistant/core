"""Test Enphase Envoy switch platform."""

import logging
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from pyenphase.exceptions import EnvoyError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.enphase_envoy.const import Platform
from homeassistant.components.enphase_envoy.coordinator import SCAN_INTERVAL
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import setup_integration

_LOGGER = logging.getLogger(__name__)

GENERATOR_CHARGE_ENTITY = "switch.generator_1234_charge_from_generator"


@pytest.mark.parametrize(
    ("mock_envoy"),
    ["envoy_metered_batt_relay", "envoy_eu_batt"],
    indirect=["mock_envoy"],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_switch(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test switch platform entities against snapshot."""
    with patch("homeassistant.components.enphase_envoy.PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry)
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.parametrize(
    ("mock_envoy"),
    [
        "envoy",
        "envoy_1p_metered",
        "envoy_nobatt_metered_3p",
        "envoy_tot_cons_metered",
    ],
    indirect=["mock_envoy"],
)
async def test_no_switch(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test switch platform entities are not created."""
    with patch("homeassistant.components.enphase_envoy.PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry)
    assert not er.async_entries_for_config_entry(entity_registry, config_entry.entry_id)


@pytest.mark.parametrize(
    ("mock_envoy"), ["envoy_metered_batt_relay"], indirect=["mock_envoy"]
)
async def test_switch_grid_operation(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
) -> None:
    """Test switch platform operation for grid switches."""
    with patch("homeassistant.components.enphase_envoy.PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry)

    sn = mock_envoy.data.enpower.serial_number
    test_entity = f"{Platform.SWITCH}.enpower_{sn}_grid_enabled"

    # validate envoy value is reflected in entity
    assert (entity_state := hass.states.get(test_entity))
    assert entity_state.state == STATE_ON

    # test grid status switch operation
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: test_entity},
        blocking=True,
    )
    mock_envoy.go_off_grid.assert_awaited_once_with()
    mock_envoy.go_off_grid.reset_mock()

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: test_entity},
        blocking=True,
    )
    mock_envoy.go_on_grid.assert_awaited_once_with()
    mock_envoy.go_on_grid.reset_mock()

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TOGGLE,
        {TargetKey.ENTITY_ID: test_entity},
        blocking=True,
    )
    mock_envoy.go_off_grid.assert_awaited_once_with()
    mock_envoy.go_off_grid.reset_mock()


@pytest.mark.parametrize("mock_envoy", ["envoy_metered_batt_relay"], indirect=True)
async def test_switch_grid_operation_with_error(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
) -> None:
    """Test switch platform operation for grid switches when error occurs."""
    with patch("homeassistant.components.enphase_envoy.PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry)

    sn = mock_envoy.data.enpower.serial_number
    test_entity = f"{Platform.SWITCH}.enpower_{sn}_grid_enabled"

    mock_envoy.go_off_grid.side_effect = EnvoyError("Test")
    mock_envoy.go_on_grid.side_effect = EnvoyError("Test")

    with pytest.raises(
        HomeAssistantError,
        match=f"Failed to execute async_turn_off for {test_entity}, host",
    ):
        # test grid status switch operation
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: test_entity},
            blocking=True,
        )

    with pytest.raises(
        HomeAssistantError,
        match=f"Failed to execute async_turn_on for {test_entity}, host",
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: test_entity},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("mock_envoy", "use_serial"),
    [
        ("envoy_metered_batt_relay", "enpower_654321"),
        ("envoy_eu_batt", "envoy_1234"),
    ],
    indirect=["mock_envoy"],
)
async def test_switch_charge_from_grid_operation(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
    use_serial: str,
) -> None:
    """Test switch platform operation for charge from grid switches."""
    with patch("homeassistant.components.enphase_envoy.PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry)

    test_entity = f"{Platform.SWITCH}.{use_serial}_charge_from_grid"

    # validate envoy value is reflected in entity
    assert (entity_state := hass.states.get(test_entity))
    assert entity_state.state == STATE_ON

    # test grid status switch operation
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: test_entity},
        blocking=True,
    )
    mock_envoy.disable_charge_from_grid.assert_awaited_once_with()
    mock_envoy.disable_charge_from_grid.reset_mock()

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: test_entity},
        blocking=True,
    )
    mock_envoy.enable_charge_from_grid.assert_awaited_once_with()
    mock_envoy.enable_charge_from_grid.reset_mock()

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TOGGLE,
        {TargetKey.ENTITY_ID: test_entity},
        blocking=True,
    )
    mock_envoy.disable_charge_from_grid.assert_awaited_once_with()
    mock_envoy.disable_charge_from_grid.reset_mock()


@pytest.mark.parametrize(
    ("mock_envoy", "use_serial"),
    [
        ("envoy_metered_batt_relay", "enpower_654321"),
        ("envoy_eu_batt", "envoy_1234"),
    ],
    indirect=["mock_envoy"],
)
async def test_switch_charge_from_grid_operation_with_error(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
    use_serial: str,
) -> None:
    """Test switch platform operation for charge from grid switches."""
    with patch("homeassistant.components.enphase_envoy.PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry)

    test_entity = f"{Platform.SWITCH}.{use_serial}_charge_from_grid"

    mock_envoy.disable_charge_from_grid.side_effect = EnvoyError("Test")
    mock_envoy.enable_charge_from_grid.side_effect = EnvoyError("Test")

    with pytest.raises(
        HomeAssistantError,
        match=f"Failed to execute async_turn_off for {test_entity}, host",
    ):
        # test grid status switch operation
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: test_entity},
            blocking=True,
        )

    with pytest.raises(
        HomeAssistantError,
        match=f"Failed to execute async_turn_on for {test_entity}, host",
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: test_entity},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("mock_envoy", "entity_states"),
    [
        (
            "envoy_metered_batt_relay",
            {
                "NC1": (STATE_OFF, 0, 1),
                "NC2": (STATE_ON, 1, 0),
                "NC3": (STATE_OFF, 0, 1),
            },
        )
    ],
    indirect=["mock_envoy"],
)
async def test_switch_relay_operation(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
    entity_states: dict[str, tuple[str, int, int]],
) -> None:
    """Test enphase_envoy switch relay entities operation."""
    with patch("homeassistant.components.enphase_envoy.PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry)

    entity_base = f"{Platform.SWITCH}."

    for contact_id, dry_contact in mock_envoy.data.dry_contact_settings.items():
        name = dry_contact.load_name.lower().replace(" ", "_")
        test_entity = f"{entity_base}{name}"
        assert (entity_state := hass.states.get(test_entity))
        assert entity_state.state == entity_states[contact_id][0]
        open_count = entity_states[contact_id][1]
        close_count = entity_states[contact_id][2]

        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: test_entity},
            blocking=True,
        )

        mock_envoy.open_dry_contact.assert_awaited_once_with(contact_id)
        mock_envoy.close_dry_contact.assert_not_awaited()
        mock_envoy.open_dry_contact.reset_mock()

        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: test_entity},
            blocking=True,
        )

        mock_envoy.close_dry_contact.assert_awaited_once_with(contact_id)
        mock_envoy.open_dry_contact.assert_not_awaited()
        mock_envoy.close_dry_contact.reset_mock()

        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TOGGLE,
            {TargetKey.ENTITY_ID: test_entity},
            blocking=True,
        )

        assert mock_envoy.open_dry_contact.await_count == open_count
        assert mock_envoy.close_dry_contact.await_count == close_count
        mock_envoy.open_dry_contact.reset_mock()
        mock_envoy.close_dry_contact.reset_mock()


@pytest.mark.parametrize(
    ("mock_envoy", "relay"),
    [("envoy_metered_batt_relay", "NC1")],
    indirect=["mock_envoy"],
)
async def test_switch_relay_operation_with_error(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
    relay: str,
) -> None:
    """Test enphase_envoy switch relay entities operation."""
    with patch("homeassistant.components.enphase_envoy.PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry)

    entity_base = f"{Platform.SWITCH}."

    assert (dry_contact := mock_envoy.data.dry_contact_settings[relay])
    assert (name := dry_contact.load_name.lower().replace(" ", "_"))

    test_entity = f"{entity_base}{name}"

    mock_envoy.close_dry_contact.side_effect = EnvoyError("Test")
    mock_envoy.open_dry_contact.side_effect = EnvoyError("Test")

    with pytest.raises(
        HomeAssistantError,
        match=f"Failed to execute async_turn_off for {test_entity}, host",
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: test_entity},
            blocking=True,
        )

    with pytest.raises(
        HomeAssistantError,
        match=f"Failed to execute async_turn_on for {test_entity}, host",
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: test_entity},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("mock_envoy"), ["envoy_metered_batt_relay"], indirect=["mock_envoy"]
)
async def test_switch_generator_charge_operation(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the charge batteries from generator switch entity operation."""
    with patch("homeassistant.components.enphase_envoy.PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry)

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: GENERATOR_CHARGE_ENTITY},
        blocking=True,
    )
    mock_envoy.set_generator_charge_from_generator.assert_awaited_once_with(False, True)
    mock_envoy.set_generator_charge_from_generator.reset_mock()

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: GENERATOR_CHARGE_ENTITY},
        blocking=True,
    )
    mock_envoy.set_generator_charge_from_generator.assert_awaited_once_with(True, True)

    # verify value is unavailable if data is none
    mock_envoy.data.generator_config = None
    mock_envoy.data.raw = {"changed": "1"}
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (entity_state := hass.states.get(GENERATOR_CHARGE_ENTITY))
    assert entity_state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("mock_envoy"), ["envoy_metered_batt_relay"], indirect=["mock_envoy"]
)
@pytest.mark.parametrize(
    ("service", "action"),
    [
        pytest.param(SERVICE_TURN_OFF, "async_turn_off", id="turn_off"),
        pytest.param(SERVICE_TURN_ON, "async_turn_on", id="turn_on"),
    ],
)
async def test_switch_generator_charge_operation_with_error(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
    service: str,
    action: str,
) -> None:
    """Test the charge from generator switch entity with error returned."""
    with patch("homeassistant.components.enphase_envoy.PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry)

    mock_envoy.set_generator_charge_from_generator.side_effect = EnvoyError("Test")
    with pytest.raises(
        HomeAssistantError,
        match=f"Failed to execute {action} for {GENERATOR_CHARGE_ENTITY}, host",
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {ATTR_ENTITY_ID: GENERATOR_CHARGE_ENTITY},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("mock_envoy"), ["envoy_metered_batt_relay"], indirect=["mock_envoy"]
)
async def test_no_switch_generator_charge(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
) -> None:
    """Test the charge from generator switch is not created without a config."""
    mock_envoy.data.generator_config = None
    with patch("homeassistant.components.enphase_envoy.PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, config_entry)

    assert hass.states.get(GENERATOR_CHARGE_ENTITY) is None
