"""Test the Happy Hours entities of the ENGIE Belgium integration."""

from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import MagicMock

from aioengiebelgium import EngieBeAuthenticationError, EngieBeCommunicationError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.engie_be.const import (
    BRUSSELS_TIME_ZONE,
    DOMAIN,
    HAPPY_HOURS_SCAN_INTERVAL,
    RELATIONS_SCAN_INTERVAL,
)
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import (
    BAN,
    BAN_2,
    advance_time,
    build_happy_hour_event,
    build_happy_hours_flag,
    build_relations,
    get_entity_id,
    get_state,
    make_mocks_ban_aware,
    setup_entry,
)

HAPPY_HOURS_PLATFORM_KEYS = (
    (Platform.BINARY_SENSOR, "happy_hours_active"),
    (Platform.SENSOR, "happy_hours_next_start"),
    (Platform.SENSOR, "happy_hours_next_end"),
)
HAPPY_HOURS_KEYS = {key for _, key in HAPPY_HOURS_PLATFORM_KEYS}
HAPPY_HOURS_ENTITIES = tuple(
    (platform, f"{BAN}_{key}") for platform, key in HAPPY_HOURS_PLATFORM_KEYS
)
HAPPY_HOURS_ACTIVE = (Platform.BINARY_SENSOR, f"{BAN}_happy_hours_active")
TODAY_START = datetime(2026, 10, 3, 14, 30, tzinfo=BRUSSELS_TIME_ZONE)
TODAY_END = datetime(2026, 10, 3, 14, 45, tzinfo=BRUSSELS_TIME_ZONE)
TOMORROW_START = datetime(2026, 10, 4, 13, 0, tzinfo=BRUSSELS_TIME_ZONE)
TOMORROW_END = datetime(2026, 10, 4, 16, 0, tzinfo=BRUSSELS_TIME_ZONE)


def _enroll(client: MagicMock) -> None:
    """Make the household enrolled with a window today and one tomorrow."""
    client.async_get_feature_flag.return_value = build_happy_hours_flag(enrolled=True)
    client.async_get_happy_hour_event.return_value = build_happy_hour_event(
        (TODAY_START, TODAY_END), (TOMORROW_START, TOMORROW_END)
    )


def _registered_keys(entity_registry: er.EntityRegistry, ban: str = BAN) -> set[str]:
    """Return the keys of the Happy Hours entities of a household in the registry."""
    return {
        key
        for platform, key in HAPPY_HOURS_PLATFORM_KEYS
        if entity_registry.async_get_entity_id(platform, DOMAIN, f"{ban}_{key}")
    }


def _states(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> tuple[str, str, str]:
    """Return the states of the active, next start and next end entities."""
    active, next_start, next_end = (
        get_state(hass, entity_registry, platform, unique_id).state
        for platform, unique_id in HAPPY_HOURS_ENTITIES
    )
    return active, next_start, next_end


@pytest.mark.usefixtures("frozen_afternoon")
async def test_happy_hours_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the Happy Hours entities of an enrolled household."""
    _enroll(mock_engie_client.return_value)
    await setup_entry(hass, mock_config_entry)
    household_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, BAN), mock_config_entry.entry_id
    )
    assert household_device is not None

    for platform, unique_id in HAPPY_HOURS_ENTITIES:
        entity_id = get_entity_id(entity_registry, platform, unique_id)
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry is not None
        assert entity_entry.device_id == household_device.id
        assert entity_entry == snapshot(name=f"{unique_id}-entry")
        assert hass.states.get(entity_id) == snapshot(name=f"{unique_id}-state")


@pytest.mark.usefixtures("frozen_afternoon")
async def test_happy_hours_window_boundaries(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the entities follow the window boundaries between two fetches."""
    client = mock_engie_client.return_value
    _enroll(client)
    await setup_entry(hass, mock_config_entry)
    call_count = client.async_get_happy_hour_event.call_count

    assert _states(hass, entity_registry) == (
        STATE_OFF,
        "2026-10-03T12:30:00+00:00",
        "2026-10-03T12:45:00+00:00",
    )

    await advance_time(hass, freezer, timedelta(minutes=30))
    assert _states(hass, entity_registry) == (
        STATE_ON,
        "2026-10-03T12:30:00+00:00",
        "2026-10-03T12:45:00+00:00",
    )

    await advance_time(hass, freezer, timedelta(minutes=15))
    assert _states(hass, entity_registry) == (
        STATE_OFF,
        "2026-10-04T11:00:00+00:00",
        "2026-10-04T14:00:00+00:00",
    )
    assert client.async_get_happy_hour_event.call_count == call_count


@pytest.mark.usefixtures("frozen_afternoon")
async def test_happy_hours_without_windows(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an enrolled household without announced windows."""
    mock_engie_client.return_value.async_get_feature_flag.return_value = (
        build_happy_hours_flag(enrolled=True)
    )
    await setup_entry(hass, mock_config_entry)

    assert _states(hass, entity_registry) == (STATE_OFF, STATE_UNKNOWN, STATE_UNKNOWN)


@pytest.mark.usefixtures("frozen_afternoon")
async def test_happy_hours_not_enrolled(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a household that is not enrolled gets no entities and no window fetch."""
    await setup_entry(hass, mock_config_entry)

    assert _registered_keys(entity_registry) == set()
    mock_engie_client.return_value.async_get_happy_hour_event.assert_not_called()


@pytest.mark.usefixtures("frozen_afternoon")
async def test_happy_hours_enroll_and_leave(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the entities are added on enrollment and removed when the household leaves."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)
    assert _registered_keys(entity_registry) == set()

    _enroll(client)
    await advance_time(hass, freezer, HAPPY_HOURS_SCAN_INTERVAL)
    assert _registered_keys(entity_registry) == HAPPY_HOURS_KEYS

    entity_ids = [
        get_entity_id(entity_registry, platform, unique_id)
        for platform, unique_id in HAPPY_HOURS_ENTITIES
    ]

    client.async_get_feature_flag.return_value = build_happy_hours_flag()
    await advance_time(hass, freezer, HAPPY_HOURS_SCAN_INTERVAL)
    assert _registered_keys(entity_registry) == set()
    assert [hass.states.get(entity_id) for entity_id in entity_ids] == [
        None,
        None,
        None,
    ]

    _enroll(client)
    await advance_time(hass, freezer, HAPPY_HOURS_SCAN_INTERVAL)
    assert _registered_keys(entity_registry) == HAPPY_HOURS_KEYS


@pytest.mark.usefixtures("frozen_afternoon", "mock_engie_client")
async def test_happy_hours_stale_entities_removed_at_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test stale Happy Hours entities are removed at setup."""
    mock_config_entry.add_to_hass(hass)
    for platform, unique_id in HAPPY_HOURS_ENTITIES:
        entity_registry.async_get_or_create(
            platform, DOMAIN, unique_id, config_entry=mock_config_entry
        )

    await setup_entry(hass, mock_config_entry)

    assert _registered_keys(entity_registry) == set()


@pytest.mark.usefixtures("frozen_afternoon")
@pytest.mark.parametrize(
    "failing_method",
    [
        pytest.param("async_get_feature_flag", id="feature_flag"),
        pytest.param("async_get_happy_hour_event", id="event"),
    ],
)
async def test_happy_hours_fetch_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    failing_method: str,
) -> None:
    """Test a failed fetch makes the entities unavailable without removing them."""
    client = mock_engie_client.return_value
    _enroll(client)
    await setup_entry(hass, mock_config_entry)

    getattr(client, failing_method).side_effect = EngieBeCommunicationError("boom")
    await advance_time(hass, freezer, HAPPY_HOURS_SCAN_INTERVAL)

    assert _states(hass, entity_registry) == (
        STATE_UNAVAILABLE,
        STATE_UNAVAILABLE,
        STATE_UNAVAILABLE,
    )

    getattr(client, failing_method).side_effect = None
    await advance_time(hass, freezer, HAPPY_HOURS_SCAN_INTERVAL)

    assert _states(hass, entity_registry) == (
        STATE_OFF,
        "2026-10-04T11:00:00+00:00",
        "2026-10-04T14:00:00+00:00",
    )


@pytest.mark.usefixtures("frozen_afternoon")
async def test_happy_hours_added_after_failed_setup_fetch(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the entities are added once the first successful fetch shows enrollment."""
    client = mock_engie_client.return_value
    _enroll(client)
    client.async_get_feature_flag.side_effect = EngieBeCommunicationError("boom")
    await setup_entry(hass, mock_config_entry)
    assert _registered_keys(entity_registry) == set()

    client.async_get_feature_flag.side_effect = None
    await advance_time(hass, freezer, HAPPY_HOURS_SCAN_INTERVAL)

    assert _registered_keys(entity_registry) == HAPPY_HOURS_KEYS


@pytest.mark.usefixtures("frozen_afternoon")
async def test_happy_hours_auth_failure_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an authentication error while fetching Happy Hours starts a reauth flow."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)

    client.async_get_feature_flag.side_effect = EngieBeAuthenticationError("expired")
    await advance_time(hass, freezer, HAPPY_HOURS_SCAN_INTERVAL)

    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


@pytest.mark.usefixtures("frozen_afternoon")
async def test_happy_hours_per_household(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test only the enrolled household of an account gets Happy Hours entities."""
    client = mock_engie_client.return_value
    make_mocks_ban_aware(client)
    client.async_get_customer_account_relations.return_value = build_relations(
        BAN, BAN_2
    )
    client.async_get_feature_flag.side_effect = lambda ban, _flag: (
        build_happy_hours_flag(enrolled=ban == BAN_2)
    )
    await setup_entry(hass, mock_config_entry)

    assert _registered_keys(entity_registry) == set()
    assert _registered_keys(entity_registry, BAN_2) == HAPPY_HOURS_KEYS


@pytest.mark.usefixtures("frozen_afternoon")
async def test_happy_hours_household_removed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the entities are removed when the account no longer has the household."""
    client = mock_engie_client.return_value
    make_mocks_ban_aware(client)
    _enroll(client)
    client.async_get_customer_account_relations.return_value = build_relations(
        BAN, BAN_2
    )
    await setup_entry(hass, mock_config_entry)
    assert _registered_keys(entity_registry, BAN_2) == HAPPY_HOURS_KEYS

    client.async_get_customer_account_relations.return_value = build_relations(BAN)
    await advance_time(hass, freezer, RELATIONS_SCAN_INTERVAL)

    assert _registered_keys(entity_registry, BAN_2) == set()
    assert _registered_keys(entity_registry) == HAPPY_HOURS_KEYS


async def test_happy_hours_window_across_dst_change(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a window from 02:30 summer time to 02:30 winter time lasts one hour."""
    freezer.move_to(datetime(2026, 10, 25, 0, 0, tzinfo=UTC))
    client = mock_engie_client.return_value
    client.async_get_feature_flag.return_value = build_happy_hours_flag(enrolled=True)
    client.async_get_happy_hour_event.return_value = build_happy_hour_event(
        (
            datetime(2026, 10, 25, 2, 30, tzinfo=timezone(timedelta(hours=2))),
            datetime(2026, 10, 25, 2, 30, tzinfo=timezone(timedelta(hours=1))),
        )
    )
    await setup_entry(hass, mock_config_entry)

    assert get_state(hass, entity_registry, *HAPPY_HOURS_ACTIVE).state == STATE_OFF

    await advance_time(hass, freezer, timedelta(minutes=30))
    assert get_state(hass, entity_registry, *HAPPY_HOURS_ACTIVE).state == STATE_ON

    await advance_time(hass, freezer, timedelta(minutes=59))
    assert get_state(hass, entity_registry, *HAPPY_HOURS_ACTIVE).state == STATE_ON

    await advance_time(hass, freezer, timedelta(minutes=1))
    assert get_state(hass, entity_registry, *HAPPY_HOURS_ACTIVE).state == STATE_OFF


@pytest.mark.usefixtures("frozen_afternoon", "mock_engie_client")
async def test_happy_hours_leave_keeps_entities_of_other_entries(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test leaving Happy Hours only removes the entities of this config entry."""
    other_entry = MockConfigEntry(domain=DOMAIN, unique_id="other-account")
    other_entry.add_to_hass(hass)
    for platform, unique_id in HAPPY_HOURS_ENTITIES:
        entity_registry.async_get_or_create(
            platform, DOMAIN, unique_id, config_entry=other_entry
        )

    await setup_entry(hass, mock_config_entry)

    assert _registered_keys(entity_registry) == HAPPY_HOURS_KEYS
