"""The tests for the event integration."""

from collections.abc import Generator
from datetime import timedelta
from enum import StrEnum
from types import ModuleType
from typing import Any

from freezegun import freeze_time
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    MockPlatform,
    async_mock_restore_state_shutdown_restart,
    import_and_test_deprecated_constant,
    import_and_test_deprecated_constant_enum,
    mock_config_flow,
    mock_integration,
    mock_platform,
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
    setup_test_component_platform,
)

from homeassistant.components import event
from homeassistant.components.event import (
    DOMAIN,
    DoorbellEventType,
    EventDeviceClass,
    EventEntity,
    EventEntityCapabilityAttribute,
    EventEntityDescription,
    EventEntityStateAttribute,
    const as event_const,
)
from homeassistant.config_entries import ConfigEntry, ConfigFlow
from homeassistant.const import CONF_PLATFORM, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    async_get_platforms,
)
from homeassistant.helpers.restore_state import STORAGE_KEY as RESTORE_STATE_KEY
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .const import TEST_DOMAIN


async def test_event() -> None:
    """Test the event entity."""
    event = EventEntity()
    event.entity_id = "event.doorbell"
    # Test event with no data at all
    assert event.state is None
    assert event.state_attributes == {EventEntityStateAttribute.EVENT_TYPE: None}
    assert not event.extra_state_attributes
    assert event.device_class is None

    # No event types defined, should raise
    with pytest.raises(AttributeError):
        _ = event.event_types

    # Test retrieving data from entity description
    event.entity_description = EventEntityDescription(
        key="test_event",
        event_types=["short_press", "long_press"],
        device_class=EventDeviceClass.DOORBELL,
    )
    # Delete the cache since we changed the entity description
    # at run time
    del event.device_class
    assert event.event_types == ["short_press", "long_press"]
    assert event.device_class == EventDeviceClass.DOORBELL

    # Test attrs win over entity description
    event._attr_event_types = ["short_press", "long_press", "double_press"]
    assert event.event_types == ["short_press", "long_press", "double_press"]
    event._attr_device_class = EventDeviceClass.BUTTON
    assert event.device_class == EventDeviceClass.BUTTON

    # Test triggering an event
    now = dt_util.utcnow()
    with freeze_time(now):
        event._trigger_event("long_press")

        assert event.state == now.isoformat(timespec="milliseconds")
        assert event.state_attributes == {
            EventEntityStateAttribute.EVENT_TYPE: "long_press"
        }
        assert not event.extra_state_attributes

    # Test triggering an event, with extra attribute data. Use a later time so
    # the assertion is not affected by the strictly-increasing timestamp
    # guarantee (which only kicks in within the same millisecond).
    later = now + timedelta(seconds=1)
    with freeze_time(later):
        event._trigger_event("short_press", {"hello": "world"})

        assert event.state == later.isoformat(timespec="milliseconds")
        assert event.state_attributes == {
            EventEntityStateAttribute.EVENT_TYPE: "short_press",
            "hello": "world",
        }

    # Test triggering an unknown event
    with pytest.raises(
        ValueError, match="^Invalid event type unknown_event for event.doorbell$"
    ):
        event._trigger_event("unknown_event")


async def test_trigger_event_strictly_increasing_timestamp() -> None:
    """Test events within the same millisecond get strictly increasing states.

    The event state is a millisecond timestamp; state triggers such as
    event.received detect a new event by the state value changing. Multiple
    events fired within one millisecond (e.g. several items handled in a single
    coordinator poll) must therefore not collapse onto one timestamp.
    """
    event = EventEntity()
    event.entity_id = "event.test"
    event._attr_event_types = ["ping"]

    states: list[str | None] = []
    with freeze_time("2026-01-01T00:00:00+00:00"):
        for _ in range(3):
            event._trigger_event("ping")
            states.append(event.state)

    assert states == [
        "2026-01-01T00:00:00.000+00:00",
        "2026-01-01T00:00:00.001+00:00",
        "2026-01-01T00:00:00.002+00:00",
    ]

    # A later real event keeps its true timestamp rather than an artificial bump.
    with freeze_time("2026-01-01T00:00:05+00:00"):
        event._trigger_event("ping")
    assert event.state == "2026-01-01T00:00:05.000+00:00"


@pytest.mark.usefixtures("enable_custom_integrations", "mock_event_platform")
async def test_restore_state(hass: HomeAssistant) -> None:
    """Test we restore state integration."""
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State(
                    "event.doorbell",
                    "2021-01-01T23:59:59.123+00:00",
                    attributes={
                        EventEntityStateAttribute.EVENT_TYPE: "ignored",
                        EventEntityCapabilityAttribute.EVENT_TYPES: [
                            "single_press",
                            "double_press",
                            "do",
                            "not",
                            "restore",
                        ],
                        "hello": "worm",
                    },
                ),
                {
                    "last_event_type": "double_press",
                    "last_event_attributes": {
                        "hello": "world",
                    },
                },
            ),
        ),
    )

    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {CONF_PLATFORM: "test"}})
    await hass.async_block_till_done()

    state = hass.states.get("event.doorbell")
    assert state
    assert state.state == "2021-01-01T23:59:59.123+00:00"
    assert state.attributes[EventEntityCapabilityAttribute.EVENT_TYPES] == [
        "short_press",
        "long_press",
    ]
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "double_press"
    assert state.attributes["hello"] == "world"


@pytest.mark.usefixtures("enable_custom_integrations", "mock_event_platform")
async def test_restore_state_naive_timestamp(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a restored naive timestamp is discarded instead of breaking events."""
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State(
                    "event.doorbell",
                    "2021-01-01T23:59:59.123",
                ),
                {
                    "last_event_type": "double_press",
                    "last_event_attributes": {
                        "hello": "world",
                    },
                },
            ),
        ),
    )

    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {CONF_PLATFORM: "test"}})
    await hass.async_block_till_done()

    assert "restored timestamp without timezone" in caplog.text

    state = hass.states.get("event.doorbell")
    assert state
    assert state.state == STATE_UNKNOWN
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "double_press"

    platform = async_get_platforms(hass, DOMAIN)[0]
    entity = platform.domain_entities["event.doorbell"]
    entity._trigger_event("short_press")
    entity.async_write_ha_state()
    await hass.async_block_till_done()

    state = hass.states.get("event.doorbell")
    assert state
    assert dt_util.parse_datetime(state.state) is not None


@pytest.mark.usefixtures("enable_custom_integrations", "mock_event_platform")
async def test_invalid_extra_restore_state(hass: HomeAssistant) -> None:
    """Test we restore state integration."""
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State(
                    "event.doorbell",
                    "2021-01-01T23:59:59.123+00:00",
                ),
                {
                    "invalid_unexpected_key": "double_press",
                    "last_event_attributes": {
                        "hello": "world",
                    },
                },
            ),
        ),
    )

    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {CONF_PLATFORM: "test"}})
    await hass.async_block_till_done()

    state = hass.states.get("event.doorbell")
    assert state
    assert state.state == STATE_UNKNOWN
    assert state.attributes[EventEntityCapabilityAttribute.EVENT_TYPES] == [
        "short_press",
        "long_press",
    ]
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] is None
    assert "hello" not in state.attributes


@pytest.mark.usefixtures("enable_custom_integrations", "mock_event_platform")
async def test_no_extra_restore_state(hass: HomeAssistant) -> None:
    """Test we restore state integration."""
    mock_restore_cache(
        hass,
        (
            State(
                "event.doorbell",
                "2021-01-01T23:59:59.123+00:00",
                attributes={
                    EventEntityCapabilityAttribute.EVENT_TYPES: [
                        "single_press",
                        "double_press",
                    ],
                    EventEntityStateAttribute.EVENT_TYPE: "double_press",
                    "hello": "world",
                },
            ),
        ),
    )

    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {CONF_PLATFORM: "test"}})
    await hass.async_block_till_done()

    state = hass.states.get("event.doorbell")
    assert state
    assert state.state == STATE_UNKNOWN
    assert state.attributes[EventEntityCapabilityAttribute.EVENT_TYPES] == [
        "short_press",
        "long_press",
    ]
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] is None
    assert "hello" not in state.attributes


@pytest.mark.usefixtures("enable_custom_integrations", "mock_event_platform")
async def test_saving_state(hass: HomeAssistant, hass_storage: dict[str, Any]) -> None:
    """Test we restore state integration."""
    restore_data = {"last_event_type": "double_press", "last_event_attributes": None}

    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State(
                    "event.doorbell",
                    "2021-01-01T23:59:59.123+00:00",
                ),
                restore_data,
            ),
        ),
    )

    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {CONF_PLATFORM: "test"}})
    await hass.async_block_till_done()

    await async_mock_restore_state_shutdown_restart(hass)

    assert len(hass_storage[RESTORE_STATE_KEY]["data"]) == 1
    state = hass_storage[RESTORE_STATE_KEY]["data"][0]["state"]
    assert state["entity_id"] == "event.doorbell"
    extra_data = hass_storage[RESTORE_STATE_KEY]["data"][0]["extra_data"]
    assert extra_data == restore_data


class MockFlow(ConfigFlow):
    """Test flow."""


@pytest.fixture
def config_flow_fixture(hass: HomeAssistant) -> Generator[None]:
    """Mock config flow."""
    mock_platform(hass, f"{TEST_DOMAIN}.config_flow")

    with mock_config_flow(TEST_DOMAIN, MockFlow):
        yield


@pytest.mark.usefixtures("config_flow_fixture")
async def test_name(hass: HomeAssistant) -> None:
    """Test event name."""

    async def async_setup_entry_init(
        hass: HomeAssistant, config_entry: ConfigEntry
    ) -> None:
        """Set up test config entry."""
        await hass.config_entries.async_forward_entry_setups(
            config_entry, [Platform.EVENT]
        )

    mock_platform(hass, f"{TEST_DOMAIN}.config_flow")
    mock_integration(
        hass,
        MockModule(
            TEST_DOMAIN,
            async_setup_entry=async_setup_entry_init,
        ),
    )

    # Unnamed event without device class -> no name
    entity1 = EventEntity()
    entity1._attr_event_types = ["ding"]
    entity1.entity_id = "event.test1"

    # Unnamed event with device class but has_entity_name False -> no name
    entity2 = EventEntity()
    entity2._attr_event_types = ["ding"]
    entity2.entity_id = "event.test2"
    entity2._attr_device_class = EventDeviceClass.DOORBELL

    # Unnamed event with device class and has_entity_name True -> named
    entity3 = EventEntity()
    entity3._attr_event_types = ["ding"]
    entity3.entity_id = "event.test3"
    entity3._attr_device_class = EventDeviceClass.DOORBELL
    entity3._attr_has_entity_name = True

    # Unnamed event with device class and has_entity_name True -> named
    entity4 = EventEntity()
    entity4._attr_event_types = ["ding"]
    entity4.entity_id = "event.test4"
    entity4.entity_description = EventEntityDescription(
        "test",
        EventDeviceClass.DOORBELL,
        has_entity_name=True,
    )

    async def async_setup_entry_platform(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Set up test event platform via config entry."""
        async_add_entities([entity1, entity2, entity3, entity4])

    mock_platform(
        hass,
        f"{TEST_DOMAIN}.{DOMAIN}",
        MockPlatform(async_setup_entry=async_setup_entry_platform),
    )

    config_entry = MockConfigEntry(domain=TEST_DOMAIN)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity1.entity_id)
    assert state
    assert state.attributes == {"event_types": ["ding"], "event_type": None}

    state = hass.states.get(entity2.entity_id)
    assert state
    assert state.attributes == {
        "event_types": ["ding"],
        "event_type": None,
        "device_class": "doorbell",
    }

    state = hass.states.get(entity3.entity_id)
    assert state
    assert state.attributes == {
        "event_types": ["ding"],
        "event_type": None,
        "device_class": "doorbell",
        "friendly_name": "Doorbell",
    }

    state = hass.states.get(entity4.entity_id)
    assert state
    assert state.attributes == {
        "event_types": ["ding"],
        "event_type": None,
        "device_class": "doorbell",
        "friendly_name": "Doorbell",
    }


@pytest.mark.usefixtures("config_flow_fixture")
async def test_doorbell_missing_ring_event_type(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test warning when doorbell entity lacks the ring event type."""

    async def async_setup_entry_init(
        hass: HomeAssistant, config_entry: ConfigEntry
    ) -> None:
        """Set up test config entry."""
        await hass.config_entries.async_forward_entry_setups(
            config_entry, [Platform.EVENT]
        )

    mock_platform(hass, f"{TEST_DOMAIN}.config_flow")
    mock_integration(
        hass,
        MockModule(
            TEST_DOMAIN,
            async_setup_entry=async_setup_entry_init,
        ),
    )

    # Doorbell entity WITHOUT the standard "ring" event type
    entity_without_ring = EventEntity()
    entity_without_ring._attr_event_types = ["ding"]
    entity_without_ring._attr_device_class = EventDeviceClass.DOORBELL
    entity_without_ring._attr_has_entity_name = True
    entity_without_ring.entity_id = "event.doorbell_without_ring"

    # Doorbell entity WITH the standard "ring" event type
    entity_with_ring = EventEntity()
    entity_with_ring._attr_event_types = [DoorbellEventType.RING, "ding"]
    entity_with_ring._attr_device_class = EventDeviceClass.DOORBELL
    entity_with_ring._attr_has_entity_name = True
    entity_with_ring.entity_id = "event.doorbell_with_ring"

    # Non-doorbell entity should not warn
    entity_button = EventEntity()
    entity_button._attr_event_types = ["press"]
    entity_button._attr_device_class = EventDeviceClass.BUTTON
    entity_button._attr_has_entity_name = True
    entity_button.entity_id = "event.button"

    setup_test_component_platform(
        hass,
        DOMAIN,
        [entity_without_ring, entity_with_ring, entity_button],
        from_config_entry=True,
    )
    config_entry = MockConfigEntry(domain=TEST_DOMAIN)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    def get_error_message(entity_id: str) -> str:
        return (
            f"Entity {entity_id} is a doorbell event entity but does not support "
            "the 'ring' event type"
        )

    assert get_error_message("event.doorbell_without_ring") in caplog.text
    assert get_error_message("event.doorbell_with_ring") not in caplog.text
    assert get_error_message("event.button") not in caplog.text


@pytest.mark.parametrize("module", [event, event_const])
def test_deprecated_attr_multi_press_count(
    caplog: pytest.LogCaptureFixture, module: ModuleType
) -> None:
    """Test ATTR_MULTI_PRESS_COUNT deprecation."""
    import_and_test_deprecated_constant(
        caplog,
        module,
        "ATTR_MULTI_PRESS_COUNT",
        "EventEntityStateAttribute.PRESS_COUNT",
        "multi_press_count",
        "2027.5.0",
    )


@pytest.mark.parametrize("module", [event, event_const])
@pytest.mark.parametrize(
    "replacement",
    [
        pytest.param(EventEntityStateAttribute.EVENT_TYPE, id="ATTR_EVENT_TYPE"),
        pytest.param(EventEntityCapabilityAttribute.EVENT_TYPES, id="ATTR_EVENT_TYPES"),
        pytest.param(EventEntityStateAttribute.PRESS_COUNT, id="ATTR_PRESS_COUNT"),
    ],
)
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture, module: ModuleType, replacement: StrEnum
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, module, replacement, "ATTR_", "2028.2.0"
    )
