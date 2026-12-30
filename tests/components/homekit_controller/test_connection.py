"""Tests for HKDevice."""

from collections.abc import Callable, Generator
import dataclasses
from typing import Any
from unittest import mock

from aiohomekit.controller import TransportType
from aiohomekit.exceptions import (
    AccessoryDisconnectedError,
    AccessoryNotFoundError,
    EncryptionError,
)
from aiohomekit.hkjson import loads as hkloads
from aiohomekit.model import Accessories, Accessory
from aiohomekit.model.characteristics import CharacteristicsTypes
from aiohomekit.model.services import Service, ServicesTypes
from aiohomekit.testing import FakeController
import attr
from bleak.exc import BleakError
import pytest
from pytest_homeassistant.common import MockConfigEntry, load_fixture

from homeassistant.components.climate import ClimateEntityStateAttribute
from homeassistant.components.homekit_controller.connection import (
    IDENTIFIER_SERVICE_ID,
    MAX_CHARACTERISTICS_PER_REQUEST,
    HKDevice,
)
from homeassistant.components.homekit_controller.const import (
    DEBOUNCE_COOLDOWN,
    DOMAIN,
    IDENTIFIER_ACCESSORY_ID,
    IDENTIFIER_LEGACY_ACCESSORY_ID,
    IDENTIFIER_LEGACY_SERIAL_NUMBER,
)
from homeassistant.components.thread import async_add_dataset, dataset_store
from homeassistant.const import STATE_OFF, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.entity_component import async_update_entity

from .common import (
    device_config_changed,
    setup_accessories_from_file,
    setup_platform,
    setup_test_accessories,
    setup_test_component,
    time_changed,
)


@dataclasses.dataclass
class DeviceMigrationTest:
    """Holds expected state before and after device identifier migration."""

    fixture: str
    manufacturer: str
    before: set[tuple[str, str, str]]
    after: set[tuple[str, str]]


DEVICE_MIGRATION_TESTS = [
    # 0401.3521.0679 was incorrectly treated as a serial number, it should be stripped
    # out during migration
    DeviceMigrationTest(
        fixture="ryse_smart_bridge_four_shades.json",
        manufacturer="RYSE Inc.",
        before={
            (DOMAIN, IDENTIFIER_LEGACY_ACCESSORY_ID, "00:00:00:00:00:00"),
        },
        after={(IDENTIFIER_ACCESSORY_ID, "00:00:00:00:00:00:aid:1")},
    ),
    # This shade has a serial of 1.0.0, which we should already ignore. Make sure it
    # gets migrated to a 2-tuple
    DeviceMigrationTest(
        fixture="ryse_smart_bridge_four_shades.json",
        manufacturer="RYSE Inc.",
        before={
            (DOMAIN, IDENTIFIER_LEGACY_ACCESSORY_ID, "00:00:00:00:00:00_3"),
        },
        after={(IDENTIFIER_ACCESSORY_ID, "00:00:00:00:00:00:aid:3")},
    ),
    # Test migrating a Hue bridge - it has a valid serial number and has an accessory id
    DeviceMigrationTest(
        fixture="hue_bridge.json",
        manufacturer="Philips Lighting",
        before={
            (DOMAIN, IDENTIFIER_LEGACY_ACCESSORY_ID, "00:00:00:00:00:00"),
        },
        after={
            (IDENTIFIER_ACCESSORY_ID, "00:00:00:00:00:00:aid:1"),
        },
    ),
    # Test migrating a Hue remote - it has a valid serial number
    # Originally as a non-hub non-broken device it wouldn't have had an accessory id
    DeviceMigrationTest(
        fixture="hue_bridge.json",
        manufacturer="Philips",
        before={
            (DOMAIN, IDENTIFIER_LEGACY_SERIAL_NUMBER, "6623462389072572"),
        },
        after={
            (IDENTIFIER_ACCESSORY_ID, "00:00:00:00:00:00:aid:6623462389072572"),
        },
    ),
    # Test migrating a Koogeek LS1. This is just for completeness (testing hub and
    # hub-less devices)
    DeviceMigrationTest(
        fixture="koogeek_ls1.json",
        manufacturer="Koogeek",
        before={
            (DOMAIN, IDENTIFIER_LEGACY_ACCESSORY_ID, "00:00:00:00:00:00"),
            (DOMAIN, IDENTIFIER_LEGACY_SERIAL_NUMBER, "AAAA011111111111"),
        },
        after={
            (IDENTIFIER_ACCESSORY_ID, "00:00:00:00:00:00:aid:1"),
        },
    ),
]


@pytest.mark.parametrize("variant", DEVICE_MIGRATION_TESTS)
async def test_migrate_device_id_no_serial_skip_if_other_owner(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    variant: DeviceMigrationTest,
) -> None:
    """Don't migrate unrelated devices.

    Create a device registry entry that needs migrate, but belongs to a different
    config entry. It should be ignored.
    """
    entry = MockConfigEntry()
    entry.add_to_hass(hass)

    bridge = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers=variant.before,
        manufacturer="RYSE Inc.",
        model="RYSE SmartBridge",
        name="Wiring Closet",
        sw_version="1.3.0",
        hw_version="0101.2136.0344",
    )

    accessories = await setup_accessories_from_file(hass, variant.fixture)
    await setup_test_accessories(hass, accessories)

    bridge = device_registry.async_get(bridge.id)

    assert bridge.identifiers == variant.before
    assert bridge.config_entry_id == entry.entry_id


@pytest.mark.parametrize("variant", DEVICE_MIGRATION_TESTS)
async def test_migrate_device_id_no_serial(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    variant: DeviceMigrationTest,
) -> None:
    """Test Ryse smart bridge with four shades can be migrated in HA."""
    accessories = await setup_accessories_from_file(hass, variant.fixture)

    fake_controller = await setup_platform(hass)
    await fake_controller.add_paired_device(accessories, "00:00:00:00:00:00")
    config_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        entry_id="TestData",
        data={"AccessoryPairingID": "00:00:00:00:00:00"},
        title="test",
    )
    config_entry.add_to_hass(hass)

    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers=variant.before,
        manufacturer="Dummy Manufacturer",
        model="Dummy Model",
        name="Dummy Name",
        sw_version="99999999991",
        hw_version="99999999999",
    )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get(device.id)

    assert device.identifiers == variant.after
    assert device.manufacturer == variant.manufacturer


@pytest.fixture
def allow_deprecated_device_registry_apis() -> Generator[None]:
    """Allow tests to call the deprecated device registry APIs without raising.

    A restored composite device can only be retrieved with async_get_device, so tests
    exercising composite devices keep calling it; downgrade the deprecation report to a
    log instead of raising.
    """
    real_report_usage = dr.report_usage

    def _log_only(what: str, **kwargs: Any) -> None:
        kwargs["core_behavior"] = dr.ReportBehavior.LOG
        kwargs["core_integration_behavior"] = dr.ReportBehavior.LOG
        kwargs["custom_integration_behavior"] = dr.ReportBehavior.LOG
        real_report_usage(what, **kwargs)

    with mock.patch.object(dr, "report_usage", _log_only):
        yield


@pytest.mark.usefixtures("allow_deprecated_device_registry_apis")
async def test_migrate_device_id_shared_identifier_only_migrates_own(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Migrate this config entry's own split when the legacy identifier is shared.

    When several homekit config entries own a device with the same legacy identifier the
    registry resolves the identifier to a read-only composite. The migration must still
    rename this config entry's own device and leave the other entry's device untouched.
    """
    before = {(DOMAIN, IDENTIFIER_LEGACY_ACCESSORY_ID, "00:00:00:00:00:00")}
    after = {(IDENTIFIER_ACCESSORY_ID, "00:00:00:00:00:00:aid:1")}

    accessories = await setup_accessories_from_file(
        hass, "ryse_smart_bridge_four_shades.json"
    )
    fake_controller = await setup_platform(hass)
    await fake_controller.add_paired_device(accessories, "00:00:00:00:00:00")
    config_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        entry_id="TestData",
        data={"AccessoryPairingID": "00:00:00:00:00:00"},
        title="test",
    )
    config_entry.add_to_hass(hass)

    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers=before,
        manufacturer="Dummy Manufacturer",
        model="Dummy Model",
        name="Dummy Name",
    )
    # A second homekit config entry owns a device with the same legacy identifier; both
    # are splits of one pre-migration composite.
    other_entry = MockConfigEntry(domain=DOMAIN)
    other_entry.add_to_hass(hass)
    other_device = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        identifiers=before,
        manufacturer="Other",
        model="Other",
        name="Other",
    )
    old_id = "composite00000000000000000000ab"
    device_registry._devices[device.id] = attr.evolve(
        device, composite_device_id=old_id
    )
    device_registry._devices[other_device.id] = attr.evolve(
        other_device, composite_device_id=old_id
    )
    # The shared identifier now resolves to the read-only composite
    resolved = device_registry.async_get_device(identifiers=before)  # type: ignore[arg-type]
    assert resolved is not None
    assert resolved.id == old_id

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    # This entry's own device was migrated; the other entry's device was left untouched.
    assert device_registry.async_get(device.id).identifiers == after
    assert device_registry.async_get(other_device.id).identifiers == before


async def test_migrate_ble_unique_id(hass: HomeAssistant) -> None:
    """Test that a config entry with incorrect unique_id is repaired."""
    accessories = await setup_accessories_from_file(hass, "anker_eufycam.json")

    fake_controller = await setup_platform(hass)
    await fake_controller.add_paired_device(accessories, "02:03:EF:02:03:EF")
    config_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        entry_id="TestData",
        data={"AccessoryPairingID": "02:03:EF:02:03:EF"},
        title="test",
        unique_id="01:02:AB:01:02:AB",
    )
    config_entry.add_to_hass(hass)

    assert config_entry.unique_id == "01:02:AB:01:02:AB"

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.unique_id == "02:03:ef:02:03:ef"


async def test_thread_provision_no_creds(hass: HomeAssistant) -> None:
    """Test that we don't migrate to thread when there are no creds available."""
    accessories = await setup_accessories_from_file(hass, "nanoleaf_strip_nl55.json")

    fake_controller = await setup_platform(hass)
    await fake_controller.add_paired_device(accessories, "02:03:EF:02:03:EF")
    config_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        entry_id="TestData",
        data={"AccessoryPairingID": "02:03:EF:02:03:EF"},
        title="test",
        unique_id="02:03:ef:02:03:ef",
    )
    config_entry.add_to_hass(hass)

    fake_controller.transport_type = TransportType.BLE

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "button",
            "press",
            {
                "entity_id": (
                    "button.nanoleaf_strip_3b32_provision_preferred_thread_credentials"
                )
            },
            blocking=True,
        )


async def test_thread_provision(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test that a when a thread provision works the config entry is updated."""
    await async_add_dataset(
        hass,
        "Tests",
        "0E080000000000010000000300000F35060004001FFFE0020811111111222222220708FDAD70BF"
        "E5AA15DD051000112233445566778899AABBCCDDEEFF030E4F70656E54687265616444656D6F01"
        "0212340410445F2B5CA6F2A93A55CE570A70EFEECB0C0402A0F7F8",
    )
    store = await dataset_store.async_get_store(hass)
    dataset_id = list(store.datasets.values())[0].id
    store.preferred_dataset = dataset_id

    accessories = await setup_accessories_from_file(hass, "nanoleaf_strip_nl55.json")

    fake_controller = await setup_platform(hass)
    await fake_controller.add_paired_device(accessories, "00:00:00:00:00:00")
    config_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        entry_id="TestData",
        data={"AccessoryPairingID": "00:00:00:00:00:00"},
        title="test",
        unique_id="00:00:00:00:00:00",
    )
    config_entry.add_to_hass(hass)

    fake_controller.transport_type = TransportType.BLE

    # Needs a COAP transport to do migration
    fake_controller.transports = {TransportType.COAP: fake_controller}

    # Fake discovery won't have an address/port - set one so the migration works
    discovery = fake_controller.discoveries["00:00:00:00:00:00"]
    discovery.description.address = "127.0.0.1"
    discovery.description.port = 53

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(
        "button.nanoleaf_strip_3b32_provision_preferred_thread_credentials"
    )
    assert entity_registry.async_get(
        "button.nanoleaf_strip_3b32_provision_preferred_thread_credentials"
    )

    await hass.services.async_call(
        "button",
        "press",
        {
            "entity_id": (
                "button.nanoleaf_strip_3b32_provision_preferred_thread_credentials"
            )
        },
        blocking=True,
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert config_entry.data["Connection"] == "CoAP"

    assert not hass.states.get(
        "button.nanoleaf_strip_3b32_provision_preferred_thread_credentials"
    )
    assert not entity_registry.async_get(
        "button.nanoleaf_strip_3b32_provision_preferred_thread_credentials"
    )


async def test_thread_provision_migration_failed(hass: HomeAssistant) -> None:
    """Test device remains in BLE mode when CoAP migration fails."""
    await async_add_dataset(
        hass,
        "Tests",
        "0E080000000000010000000300000F35060004001FFFE0020811111111222222220708FDAD70BF"
        "E5AA15DD051000112233445566778899AABBCCDDEEFF030E4F70656E54687265616444656D6F01"
        "0212340410445F2B5CA6F2A93A55CE570A70EFEECB0C0402A0F7F8",
    )

    accessories = await setup_accessories_from_file(hass, "nanoleaf_strip_nl55.json")

    fake_controller = await setup_platform(hass)
    await fake_controller.add_paired_device(accessories, "00:00:00:00:00:00")
    config_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        entry_id="TestData",
        data={"AccessoryPairingID": "00:00:00:00:00:00", "Connection": "BLE"},
        title="test",
        unique_id="00:00:00:00:00:00",
    )
    config_entry.add_to_hass(hass)

    fake_controller.transport_type = TransportType.BLE

    # Needs a COAP transport to do migration
    fake_controller.transports = {TransportType.COAP: fake_controller}

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    # Make sure not disoverable via CoAP
    del fake_controller.discoveries["00:00:00:00:00:00"]

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "button",
            "press",
            {
                "entity_id": (
                    "button.nanoleaf_strip_3b32_provision_preferred_thread_credentials"
                )
            },
            blocking=True,
        )

    assert config_entry.data["Connection"] == "BLE"


async def test_poll_firmware_version_only_all_watchable_accessory_mode(
    hass: HomeAssistant, get_next_aid: Callable[[], int]
) -> None:
    """Test firmware poll only when all chars are watchable."""

    def _create_accessory(accessory: Accessory) -> Service:
        service = accessory.add_service(ServicesTypes.LIGHTBULB, name="TestDevice")

        on_char = service.add_char(CharacteristicsTypes.ON)
        on_char.value = 0

        brightness = service.add_char(CharacteristicsTypes.BRIGHTNESS)
        brightness.value = 0

        return service

    helper = await setup_test_component(hass, get_next_aid(), _create_accessory)

    with mock.patch.object(
        helper.pairing,
        "get_characteristics",
        wraps=helper.pairing.get_characteristics,
    ) as mock_get_characteristics:
        # Initial state is that the light is off
        state = await helper.poll_and_get_state()
        assert state.state == STATE_OFF
        assert mock_get_characteristics.call_count == 2
        # Verify everything is polled (convert to set for comparison since batching
        # changes the type)
        assert set(mock_get_characteristics.call_args_list[0][0][0]) == {
            (1, 10),
            (1, 11),
        }
        assert set(mock_get_characteristics.call_args_list[1][0][0]) == {
            (1, 10),
            (1, 11),
        }

        # Test device goes offline
        helper.pairing.available = False
        with mock.patch.object(
            FakeController,
            "async_reachable",
            return_value=False,
        ):
            state = await helper.poll_and_get_state()
            assert state.state == STATE_UNAVAILABLE
            # Tries twice before declaring unavailable
            assert mock_get_characteristics.call_count == 4

        # Test device comes back online
        helper.pairing.available = True
        state = await helper.poll_and_get_state()
        assert state.state == STATE_OFF
        assert mock_get_characteristics.call_count == 6

        # Next poll should not happen because its a single
        # accessory, available, and all chars are watchable
        state = await helper.poll_and_get_state()
        assert state.state == STATE_OFF
        assert mock_get_characteristics.call_count == 8


async def test_manual_poll_all_chars(
    hass: HomeAssistant, get_next_aid: Callable[[], int]
) -> None:
    """Test that a manual poll will check all chars."""

    def _create_accessory(accessory: Accessory) -> Service:
        service = accessory.add_service(ServicesTypes.LIGHTBULB, name="TestDevice")

        on_char = service.add_char(CharacteristicsTypes.ON)
        on_char.value = 0

        brightness = service.add_char(CharacteristicsTypes.BRIGHTNESS)
        brightness.value = 0

        return service

    helper = await setup_test_component(hass, get_next_aid(), _create_accessory)

    with mock.patch.object(
        helper.pairing,
        "get_characteristics",
        wraps=helper.pairing.get_characteristics,
    ) as mock_get_characteristics:
        # Initial state is that the light is off
        await helper.poll_and_get_state()
        # Verify poll polls all chars
        assert len(mock_get_characteristics.call_args_list[0][0][0]) > 1

        # Now do a manual poll to ensure all chars are polled
        mock_get_characteristics.reset_mock()
        await async_update_entity(hass, helper.entity_id)
        await time_changed(hass, 60)
        await time_changed(hass, DEBOUNCE_COOLDOWN)
        await hass.async_block_till_done()
        assert len(mock_get_characteristics.call_args_list[0][0][0]) > 1


async def test_poll_all_on_startup_refreshes_stale_values(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test that entities get fresh values on startup instead of stale stored values."""
    # Load actual Ecobee accessory fixture
    accessories = await setup_accessories_from_file(hass, "ecobee3.json")

    # Pre-populate storage with the accessories data (already has stale values)
    hass_storage["homekit_controller-entity-map"] = {
        "version": 1,
        "minor_version": 1,
        "key": "homekit_controller-entity-map",
        "data": {
            "pairings": {
                "00:00:00:00:00:00": {
                    "config_num": 1,
                    "accessories": [
                        a.to_accessory_and_service_list() for a in accessories
                    ],
                }
            }
        },
    }

    # Track what gets polled during setup
    polled_chars: list[tuple[int, int]] = []

    # Set up the test accessories
    fake_controller = await setup_platform(hass)

    # Mock get_characteristics to track polling and return fresh temperature
    async def mock_get_characteristics(
        chars: set[tuple[int, int]], **kwargs: Any
    ) -> dict[tuple[int, int], dict[str, Any]]:
        """Return fresh temperature value when polled."""
        polled_chars.extend(chars)
        # Return fresh values for all characteristics
        result: dict[tuple[int, int], dict[str, Any]] = {}
        for aid, iid in chars:
            # Find the characteristic and return appropriate value
            for accessory in accessories:
                if accessory.aid != aid:
                    continue
                for service in accessory.services:
                    for char in service.characteristics:
                        if char.iid != iid:
                            continue
                        # Return fresh temperature instead of stale fixture value
                        if char.type == CharacteristicsTypes.TEMPERATURE_CURRENT:
                            result[(aid, iid)] = {"value": 22.5}  # Fresh value
                        else:
                            result[(aid, iid)] = {"value": char.value}
                        break
        return result

    # Add the paired device with our mock
    await fake_controller.add_paired_device(accessories, "00:00:00:00:00:00")
    config_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        entry_id="TestData",
        data={"AccessoryPairingID": "00:00:00:00:00:00"},
        title="test",
    )
    config_entry.add_to_hass(hass)

    # Get the pairing and patch its get_characteristics
    pairing = fake_controller.pairings["00:00:00:00:00:00"]

    with mock.patch.object(pairing, "get_characteristics", mock_get_characteristics):
        # Set up the config entry (this should trigger poll_all=True)
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    # Verify that polling happened during setup (poll_all=True was used)
    assert (
        len(polled_chars) == 79
    )  # The Ecobee fixture has exactly 79 readable characteristics

    # Check that the climate entity has the fresh temperature (22.5°C) not the stale
    # fixture value (21.8°C)
    state = hass.states.get("climate.homew")
    assert state is not None
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 22.5


async def test_characteristic_polling_batching(
    hass: HomeAssistant, get_next_aid: Callable[[], int]
) -> None:
    """Test characteristic polling is batched to max per request."""

    # Create a large accessory with many characteristics (more than 49)
    def create_large_accessory_with_many_chars(accessory: Accessory) -> None:
        """Create an accessory with many characteristics to test batching."""
        # Add multiple services with many characteristics each
        for service_num in range(10):  # 10 services
            service = accessory.add_service(
                ServicesTypes.LIGHTBULB, name=f"Light {service_num}"
            )
            # Each lightbulb service gets several characteristics
            service.add_char(CharacteristicsTypes.ON)
            service.add_char(CharacteristicsTypes.BRIGHTNESS)
            service.add_char(CharacteristicsTypes.HUE)
            service.add_char(CharacteristicsTypes.SATURATION)
            service.add_char(CharacteristicsTypes.COLOR_TEMPERATURE)
            # Set initial values
            for char in service.characteristics:
                if char.type != CharacteristicsTypes.IDENTIFY:
                    char.value = 0

    helper = await setup_test_component(
        hass, get_next_aid(), create_large_accessory_with_many_chars
    )

    # Track the get_characteristics calls
    get_chars_calls = []
    original_get_chars = helper.pairing.get_characteristics

    async def mock_get_characteristics(chars):
        """Mock get_characteristics to track batch sizes."""
        get_chars_calls.append(list(chars))
        return await original_get_chars(chars)

    # Clear any calls from setup
    get_chars_calls.clear()

    # Patch get_characteristics to track calls
    with mock.patch.object(
        helper.pairing, "get_characteristics", side_effect=mock_get_characteristics
    ):
        # Trigger an update through time_changed which simulates regular polling
        # time_changed expects seconds, not a datetime
        await time_changed(hass, 300)  # 5 minutes in seconds
        await hass.async_block_till_done()

    # We created 10 lightbulb services with 5 characteristics each = 50 total
    # Plus any base accessory characteristics that are pollable
    # This should result in exactly 2 batches
    assert len(get_chars_calls) == 2, (
        f"Should have made exactly 2 batched calls, got {len(get_chars_calls)}"
    )

    # Check that no batch exceeded MAX_CHARACTERISTICS_PER_REQUEST
    for i, batch in enumerate(get_chars_calls):
        assert len(batch) <= MAX_CHARACTERISTICS_PER_REQUEST, (
            f"Batch {i} size {len(batch)} exceeded maximum"
            f" {MAX_CHARACTERISTICS_PER_REQUEST}"
        )

    # Verify the total number of characteristics polled
    total_chars = sum(len(batch) for batch in get_chars_calls)
    # Each lightbulb has: ON, BRIGHTNESS, HUE, SATURATION, COLOR_TEMPERATURE = 5
    # 10 lightbulbs = 50 characteristics
    assert total_chars == 50, (
        f"Should have polled exactly 50 characteristics, got {total_chars}"
    )

    # The first batch should be full (49 characteristics)
    assert len(get_chars_calls[0]) == 49, (
        "First batch should have exactly 49 characteristics,"
        f" got {len(get_chars_calls[0])}"
    )

    # The second batch should have exactly 1 characteristic
    assert len(get_chars_calls[1]) == 1, (
        "Second batch should have exactly 1 characteristic,"
        f" got {len(get_chars_calls[1])}"
    )


async def test_async_setup_handles_unparsable_response(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that async_setup handles ValueError from unparsable accessory responses."""
    accessories = Accessories()
    accessory = Accessory.create_with_info(
        1, "TestDevice", "example.com", "Test", "0001", "0.1"
    )
    service = accessory.add_service(ServicesTypes.LIGHTBULB)
    on_char = service.add_char(CharacteristicsTypes.ON)
    on_char.value = False
    accessories.add_accessory(accessory)

    async def mock_get_characteristics(
        chars: set[tuple[int, int]], **kwargs: Any
    ) -> dict[tuple[int, int], dict[str, Any]]:
        """Mock that raises ValueError to simulate unparsable response."""
        raise ValueError(
            "Unable to parse text",
            ("Error processing token: filename. Filename missing or too long?"),
        )

    fake_controller = await setup_platform(hass)
    await fake_controller.add_paired_device(accessories, "00:00:00:00:00:00")

    config_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        entry_id="TestData",
        data={"AccessoryPairingID": "00:00:00:00:00:00"},
        title="test",
    )
    config_entry.add_to_hass(hass)

    pairing = fake_controller.pairings["00:00:00:00:00:00"]

    with (
        caplog.at_level("DEBUG", logger="homeassistant.components.homekit_controller"),
        mock.patch.object(pairing, "get_characteristics", mock_get_characteristics),
    ):
        # Set up the config entry - this will trigger async_setup
        # with poll_all=True
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    assert "responded with unparsable response, first update was skipped" in caplog.text
    assert "Error processing token: filename" in caplog.text

    # Verify that setup completed - entities were still created
    # despite the polling error. The light entity should exist even
    # though initial polling failed
    state = hass.states.get("light.testdevice")
    assert state is not None


async def test_device_via_device_links(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test bridged accessories link to the bridge via via_device_id."""
    accessories = await setup_accessories_from_file(
        hass, "ryse_smart_bridge_four_shades.json"
    )
    config_entry, _ = await setup_test_accessories(hass, accessories)

    bridge_device = device_registry.async_get_device_by_identifier(
        (IDENTIFIER_ACCESSORY_ID, "00:00:00:00:00:00:aid:1"), config_entry.entry_id
    )
    assert bridge_device is not None
    assert bridge_device.via_device_id is None

    for aid in (2, 3, 4, 5):
        shade_device = device_registry.async_get_device_by_identifier(
            (IDENTIFIER_ACCESSORY_ID, f"00:00:00:00:00:00:aid:{aid}"),
            config_entry.entry_id,
        )
        assert shade_device is not None
        assert shade_device.via_device_id == bridge_device.id


OUTLET_A_ENTITY_ID = "switch.inwall_outlet_0394de_outlet_a"


@pytest.mark.parametrize(
    ("user_name", "parent_friendly_name", "child_friendly_name"),
    [
        pytest.param(None, "InWall Outlet-0394DE Outlet A", "Outlet A", id="default"),
        pytest.param(
            "Kettle", "InWall Outlet-0394DE Kettle", "Outlet A Kettle", id="renamed"
        ),
    ],
)
async def test_child_devices_follow_service_changes(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    user_name: str | None,
    parent_friendly_name: str,
    child_friendly_name: str,
) -> None:
    """Test outlets move between the parent and child devices as services change."""
    accessories = await setup_accessories_from_file(hass, "connectsense.json")
    config_entry, _ = await setup_test_accessories(hass, accessories)
    parent_device = device_registry.async_get_device_by_identifier(
        (IDENTIFIER_ACCESSORY_ID, "00:00:00:00:00:00:aid:1"), config_entry.entry_id
    )
    assert parent_device is not None
    entity_registry.async_update_entity(OUTLET_A_ENTITY_ID, name=user_name)

    # Removing outlet B leaves a single outlet, which needs no child device
    accessories_json = hkloads(
        await hass.async_add_executor_job(
            load_fixture, "homekit_controller/connectsense.json"
        )
    )
    accessories_json[0]["services"] = [
        service for service in accessories_json[0]["services"] if service["iid"] != 25
    ]
    await device_config_changed(hass, Accessories.from_list(accessories_json))
    await hass.async_block_till_done()

    assert not dr.async_entries_for_parent_device(device_registry, parent_device.id)
    entity_entry = entity_registry.async_get(OUTLET_A_ENTITY_ID)
    assert entity_entry is not None
    assert entity_entry.device_id == parent_device.id
    assert entity_entry.name == user_name
    assert entity_entry.has_entity_name is False
    state = hass.states.get(OUTLET_A_ENTITY_ID)
    assert state is not None
    assert state.attributes["friendly_name"] == parent_friendly_name
    assert entity_registry.async_get("switch.inwall_outlet_0394de_outlet_b") is None

    accessories = await setup_accessories_from_file(hass, "connectsense.json")
    await device_config_changed(hass, accessories)
    await hass.async_block_till_done()

    child_device = device_registry.async_get_child_device_by_identifier(
        (IDENTIFIER_SERVICE_ID, "00:00:00:00:00:00:aid:1:iid:13"),
        config_entry.entry_id,
    )
    assert child_device is not None
    assert child_device.parent_device_id == parent_device.id
    entity_entry = entity_registry.async_get(OUTLET_A_ENTITY_ID)
    assert entity_entry is not None
    assert entity_entry.device_id == child_device.id
    assert entity_entry.name == user_name
    assert entity_entry.has_entity_name is True
    state = hass.states.get(OUTLET_A_ENTITY_ID)
    assert state is not None
    assert state.attributes["friendly_name"] == child_friendly_name


async def test_entity_area_moves_to_new_child_device(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the area of an existing outlet entity moves to its new child device."""
    area = area_registry.async_create("Kitchen")
    accessories = await setup_accessories_from_file(hass, "connectsense.json")
    # Set up without child devices, like before they were added
    with mock.patch.object(HKDevice, "child_device_services", return_value=[]):
        config_entry, _ = await setup_test_accessories(hass, accessories)
        entity_registry.async_update_entity(OUTLET_A_ENTITY_ID, area_id=area.id)
        await hass.config_entries.async_unload(config_entry.entry_id)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    child_device = device_registry.async_get_child_device_by_identifier(
        (IDENTIFIER_SERVICE_ID, "00:00:00:00:00:00:aid:1:iid:13"),
        config_entry.entry_id,
    )
    assert child_device is not None
    assert child_device.area_id == area.id
    entity_entry = entity_registry.async_get(OUTLET_A_ENTITY_ID)
    assert entity_entry is not None
    assert entity_entry.device_id == child_device.id
    assert entity_entry.area_id is None
    assert not issue_registry.issues


def create_lightbulbs(
    names: tuple[str | None, str | None], label_indexes: tuple[int | None, int | None]
) -> Callable[[Accessory], None]:
    """Return a function that defines two lightbulbs."""

    def _create_lightbulbs(accessory: Accessory) -> None:
        for name, label_index in zip(names, label_indexes, strict=True):
            service = accessory.add_service(ServicesTypes.LIGHTBULB)
            on_char = service.add_char(CharacteristicsTypes.ON)
            on_char.value = False
            if name is not None:
                name_char = service.add_char(CharacteristicsTypes.NAME)
                name_char.value = name
            if label_index is not None:
                label_char = service.add_char(CharacteristicsTypes.SERVICE_LABEL_INDEX)
                label_char.value = label_index

    return _create_lightbulbs


@pytest.mark.parametrize(
    ("names", "label_indexes", "expected_names"),
    [
        pytest.param((None, None), (None, None), ["Light 1", "Light 2"], id="position"),
        pytest.param((None, None), (3, 4), ["Light 3", "Light 4"], id="label_index"),
        pytest.param(
            ("Left", "TestDevice Right"),
            (None, None),
            ["Left", "Right"],
            id="service_name",
        ),
        pytest.param(
            ("TestDevice 3", "4"),
            (None, None),
            ["Light 3", "Light 4"],
            id="service_name_only_number",
        ),
        pytest.param(
            ("TestDevices A", "TestDevice"),
            (None, None),
            ["Light 2", "TestDevices A"],
            id="accessory_name_not_stripped_within_word",
        ),
    ],
)
async def test_child_device_names(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    get_next_aid: Callable[[], int],
    names: tuple[str | None, str | None],
    label_indexes: tuple[int | None, int | None],
    expected_names: list[str],
) -> None:
    """Test child devices are named after their service, its type or position."""
    helper = await setup_test_component(
        hass, get_next_aid(), create_lightbulbs(names, label_indexes)
    )

    child_devices = dr.async_child_entries_for_config_entry(
        device_registry, helper.config_entry.entry_id
    )
    assert sorted(device.name for device in child_devices) == expected_names
    states = hass.states.async_all("light")
    assert sorted(state.attributes["friendly_name"] for state in states) == (
        expected_names
    )


def create_two_switches(accessory: Accessory) -> None:
    """Define two switches."""
    for _ in range(2):
        service = accessory.add_service(ServicesTypes.SWITCH)
        on_char = service.add_char(CharacteristicsTypes.ON)
        on_char.value = False


def create_lightbulbs_with_linked_lightbulb(accessory: Accessory) -> None:
    """Define three lightbulbs, of which the first links to the last."""
    services = []
    for _ in range(3):
        service = accessory.add_service(ServicesTypes.LIGHTBULB)
        on_char = service.add_char(CharacteristicsTypes.ON)
        on_char.value = False
        services.append(service)
    services[0].add_linked_service(services[2])


@pytest.mark.parametrize(
    ("setup_accessory", "expected_names"),
    [
        pytest.param(create_two_switches, [], id="switches"),
        pytest.param(
            create_lightbulbs_with_linked_lightbulb,
            ["Light 1", "Light 2"],
            id="linked_lightbulb",
        ),
    ],
)
async def test_services_without_child_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    get_next_aid: Callable[[], int],
    setup_accessory: Callable[[Accessory], None],
    expected_names: list[str],
) -> None:
    """Test switches and linked services don't get a child device."""
    helper = await setup_test_component(hass, get_next_aid(), setup_accessory)

    child_devices = dr.async_child_entries_for_config_entry(
        device_registry, helper.config_entry.entry_id
    )
    assert sorted(device.name for device in child_devices) == expected_names


def _create_outlet(accessory: Accessory) -> None:
    """Define an outlet with a writable on characteristic."""
    service = accessory.add_service(ServicesTypes.OUTLET)
    service.add_char(CharacteristicsTypes.ON).value = False


@pytest.mark.parametrize(
    "exception",
    [
        AccessoryDisconnectedError("Timeout while waiting for response"),
        AccessoryNotFoundError("Accessory not found"),
        EncryptionError("Encryption failed"),
        TimeoutError(),
        BleakError("Write failed"),
    ],
)
async def test_write_communication_error(
    hass: HomeAssistant,
    get_next_aid: Callable[[], int],
    exception: Exception,
) -> None:
    """Test a failed write is reported as a Home Assistant error."""
    helper = await setup_test_component(hass, get_next_aid(), _create_outlet)

    with (
        mock.patch.object(helper.pairing, "put_characteristics", side_effect=exception),
        pytest.raises(HomeAssistantError) as error,
    ):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": helper.entity_id}, blocking=True
        )

    assert error.value.translation_domain == DOMAIN
    assert error.value.translation_key == "communication_error"
    assert str(error.value) == f"Error communicating with {helper.config_entry.title}"
    assert error.value.__cause__ is exception
