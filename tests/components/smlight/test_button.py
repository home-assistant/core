"""Tests for SMLIGHT SLZB-06 button entities."""

from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
from pysmlight import Info, Radio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_object_fixture,
)

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.smlight.const import DOMAIN, SCAN_INTERVAL
from homeassistant.const import STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import setup_integration


@pytest.fixture
def platforms() -> Platform | list[Platform]:
    """Platforms, which should be loaded during the test."""
    return [Platform.BUTTON]


MOCK_ROUTER = Info(MAC="AA:BB:CC:DD:EE:FF", radios=[Radio(zb_type=1)])


@pytest.mark.parametrize(
    ("key", "entity_id", "method"),
    [
        ("core_restart", "core_restart", "reboot"),
        ("zigbee_flash_mode", "radio_1_flash_mode", "zb_bootloader"),
        ("zigbee_restart", "radio_1_restart", "zb_restart"),
        ("reconnect_zigbee_router", "radio_1_reconnect_router", "zb_router"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_buttons(
    hass: HomeAssistant,
    key: str,
    entity_id: str,
    entity_registry: er.EntityRegistry,
    method: str,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
) -> None:
    """Test creation and command routing of button entities."""
    mock_smlight_client.get_info.side_effect = None
    mock_smlight_client.get_info.return_value = MOCK_ROUTER
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(f"button.mock_title_{entity_id}")
    assert state is not None
    assert state.state == STATE_UNKNOWN

    entry = entity_registry.async_get(f"button.mock_title_{entity_id}")
    assert entry is not None
    assert entry.unique_id == f"aa:bb:cc:dd:ee:ff-{key}"

    mock_method = getattr(mock_smlight_client.cmds, method)
    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: f"button.mock_title_{entity_id}"},
        blocking=True,
    )
    mock_method.assert_called_once()


@pytest.mark.parametrize(
    "entity_id", ["radio_1_flash_mode", "radio_1_reconnect_router"]
)
async def test_disabled_by_default_buttons(
    hass: HomeAssistant,
    entity_id: str,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
) -> None:
    """Test the disabled by default SMLIGHT buttons."""
    mock_smlight_client.get_info.side_effect = None
    mock_smlight_client.get_info.return_value = MOCK_ROUTER
    await setup_integration(hass, mock_config_entry)

    assert not hass.states.get(f"button.mock_title_{entity_id}")
    assert (entry := entity_registry.async_get(f"button.mock_title_{entity_id}"))
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_zigbee2_router_button(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
) -> None:
    """Test creation of second radio router button (if available)."""
    mock_smlight_client.get_info.side_effect = None
    mock_smlight_client.get_info.return_value = Info.from_dict(
        await async_load_json_object_fixture(hass, "info-MR1.json", DOMAIN)
    )
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("button.mock_title_radio_2_reconnect_router")
    assert state is not None
    assert state.state == STATE_UNKNOWN

    entry = entity_registry.async_get("button.mock_title_radio_2_reconnect_router")
    assert entry is not None
    assert entry.unique_id == "aa:bb:cc:dd:ee:ff-reconnect_zigbee_router_1"


async def test_remove_router_reconnect(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
) -> None:
    """Test removal of orphaned router reconnect button."""
    save_mock = mock_smlight_client.get_info.side_effect
    mock_smlight_client.get_info.side_effect = None
    mock_smlight_client.get_info.return_value = MOCK_ROUTER
    mock_config_entry = await setup_integration(hass, mock_config_entry)

    entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert len(entities) == 4
    assert entities[3].unique_id == "aa:bb:cc:dd:ee:ff-reconnect_zigbee_router"

    mock_smlight_client.get_info.side_effect = save_mock

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)

    await hass.async_block_till_done()

    entity = entity_registry.async_get("button.mock_title_radio_1_reconnect_router")
    assert entity is None


@pytest.mark.parametrize(
    ("key", "idx"),
    [
        ("zigbee_restart", 0),
        ("zigbee_flash_mode", 0),
        ("zigbee_restart", 1),
        ("zigbee_flash_mode", 1),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_ultima_client")
async def test_multi_radio_buttons_u_device(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    key: str,
    idx: int,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test per-radio restart and flash mode buttons on a u-device."""
    await setup_integration(hass, mock_config_entry)

    unique_id_suffix = f"_{idx}" if idx else ""
    unique_id = f"aa:bb:cc:dd:ee:ff-{key}{unique_id_suffix}"
    assert (
        entity_registry.async_get_entity_id(BUTTON_DOMAIN, DOMAIN, unique_id)
        is not None
    )


@pytest.mark.parametrize(
    ("key", "method", "idx"),
    [
        ("zigbee_restart", "zb_restart", 0),
        ("zigbee_restart", "zb_restart", 1),
        ("zigbee_flash_mode", "zb_bootloader", 0),
        ("zigbee_flash_mode", "zb_bootloader", 1),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_multi_radio_press_calls_idx(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    key: str,
    method: str,
    idx: int,
    mock_config_entry: MockConfigEntry,
    mock_ultima_client: MagicMock,
) -> None:
    """Test pressing per-radio buttons passes the correct idx to the command."""
    await setup_integration(hass, mock_config_entry)

    unique_id_suffix = f"_{idx}" if idx else ""
    unique_id = f"aa:bb:cc:dd:ee:ff-{key}{unique_id_suffix}"
    entity_id = entity_registry.async_get_entity_id(BUTTON_DOMAIN, DOMAIN, unique_id)
    assert entity_id is not None

    mock_method = getattr(mock_ultima_client.cmds, method)

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    mock_method.assert_called_once_with(idx=idx)


@pytest.mark.parametrize("key", ["zigbee_restart", "zigbee_flash_mode"])
async def test_multi_radio_buttons_shared_non_u_device(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    key: str,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
) -> None:
    """Test that idx>0 radio buttons are not created for non-u-devices."""
    mock_smlight_client.get_info.side_effect = None
    mock_smlight_client.get_info.return_value = Info.from_dict(
        await async_load_json_object_fixture(hass, "info-MR1.json", DOMAIN)
    )
    await setup_integration(hass, mock_config_entry)

    assert not entity_registry.async_get_entity_id(
        BUTTON_DOMAIN, DOMAIN, f"aa:bb:cc:dd:ee:ff-{key}_1"
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_ultima_client")
async def test_router_button_with_3_radios(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test creation of router buttons for device with 3 radios."""
    await setup_integration(hass, mock_config_entry)

    entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    router_entities = [e for e in entities if "reconnect_zigbee_router" in e.unique_id]
    assert len(router_entities) == 1

    entity = entity_registry.async_get("button.mock_title_radio_2_reconnect_router")
    assert entity is not None
    assert entity.unique_id == "aa:bb:cc:dd:ee:ff-reconnect_zigbee_router_1"


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_ultima_client")
async def test_zwave_radio_naming(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test Z-Wave radio (index 2) button entity naming."""
    await setup_integration(hass, mock_config_entry)

    restart_btn = hass.states.get("button.mock_title_radio_3_restart")
    assert restart_btn is not None
    assert restart_btn.name == "Mock Title Radio 3 restart"

    flash_btn = hass.states.get("button.mock_title_radio_3_flash_mode")
    assert flash_btn is not None
    assert flash_btn.name == "Mock Title Radio 3 flash mode"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_zwave_radio_naming_mr10(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
) -> None:
    """Test Z-Wave radio (index 1) button entity naming for MR10/MRW10."""
    mock_smlight_client.get_info.side_effect = None
    mock_smlight_client.get_info.return_value = Info(
        MAC="AA:BB:CC:DD:EE:FF",
        model="SLZB-MRW10",
        u_device=True,
        radios=[
            Radio(zb_type=0, chip_index=0),
            Radio(zb_type=5, chip_index=1),
        ],
    )
    await setup_integration(hass, mock_config_entry)

    restart_btn = hass.states.get("button.mock_title_radio_2_restart")
    assert restart_btn is not None
    assert restart_btn.name == "Mock Title Radio 2 restart"

    flash_btn = hass.states.get("button.mock_title_radio_2_flash_mode")
    assert flash_btn is not None
    assert flash_btn.name == "Mock Title Radio 2 flash mode"


@pytest.mark.parametrize("radio_type", [2, 5, 6, 7, 8])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_single_non_zigbee_radio_buttons(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    entity_registry: er.EntityRegistry,
    radio_type: int,
) -> None:
    """Label controls for Thread and Z-Wave without changing their IDs."""
    mock_smlight_client.get_info.side_effect = None
    mock_smlight_client.get_info.return_value = Info(
        MAC="AA:BB:CC:DD:EE:FF", radios=[Radio(chip_index=0, zb_type=radio_type)]
    )
    restart = entity_registry.async_get_or_create(
        "button",
        DOMAIN,
        "aa:bb:cc:dd:ee:ff-zigbee_restart",
        suggested_object_id="old_restart",
    )
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(restart.entity_id).name == "Mock Title Radio 1 restart"
    assert hass.states.get("button.mock_title_radio_1_flash_mode") is not None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_single_radio_controls_keep_names_after_mode_change(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Keep old IDs and protocol-neutral labels after a mode change."""
    info = Info(MAC="AA:BB:CC:DD:EE:FF", radios=[Radio(chip_index=0, zb_type=0)])
    mock_smlight_client.get_info.side_effect = None
    mock_smlight_client.get_info.return_value = info
    restart = entity_registry.async_get_or_create(
        BUTTON_DOMAIN,
        DOMAIN,
        "aa:bb:cc:dd:ee:ff-zigbee_restart",
        suggested_object_id="existing_zigbee_restart",
    )
    flash = entity_registry.async_get_or_create(
        BUTTON_DOMAIN,
        DOMAIN,
        "aa:bb:cc:dd:ee:ff-zigbee_flash_mode",
        suggested_object_id="existing_zigbee_flash",
    )
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(restart.entity_id).name == "Mock Title Radio 1 restart"
    assert hass.states.get(flash.entity_id).name == "Mock Title Radio 1 flash mode"

    info.radios[0].zb_type = 2
    coordinator = mock_config_entry.runtime_data.data
    coordinator.async_set_updated_data(coordinator.data)
    await hass.async_block_till_done()

    assert hass.states.get(restart.entity_id).name == "Mock Title Radio 1 restart"
    assert hass.states.get(flash.entity_id).name == "Mock Title Radio 1 flash mode"
    assert entity_registry.async_get(restart.entity_id).unique_id == restart.unique_id
    assert entity_registry.async_get(flash.entity_id).unique_id == flash.unique_id


@pytest.mark.parametrize(
    ("key", "name", "translation_key"),
    [
        ("zigbee_restart", "Radio restart", "shared_radio_restart"),
        ("zigbee_flash_mode", "Radio flash mode", "shared_radio_flash_mode"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_shared_non_u_radio_buttons_have_neutral_names(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    entity_registry: er.EntityRegistry,
    key: str,
    name: str,
    translation_key: str,
) -> None:
    """Keep the old ID and do not imply that a shared control targets radio 1."""
    mock_smlight_client.get_info.side_effect = None
    mock_smlight_client.get_info.return_value = Info(
        MAC="AA:BB:CC:DD:EE:FF",
        u_device=False,
        radios=[Radio(chip_index=0, zb_type=0), Radio(chip_index=1, zb_type=1)],
    )
    entry = entity_registry.async_get_or_create(
        BUTTON_DOMAIN,
        DOMAIN,
        f"aa:bb:cc:dd:ee:ff-{key}",
        suggested_object_id=f"existing_{key}",
    )
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(entry.entity_id).name == f"Mock Title {name}"
    updated = entity_registry.async_get(entry.entity_id)
    assert updated.unique_id == entry.unique_id
    assert updated.translation_key == translation_key
    assert (
        entity_registry.async_get_entity_id(
            BUTTON_DOMAIN, DOMAIN, f"aa:bb:cc:dd:ee:ff-{key}_1"
        )
        is None
    )
