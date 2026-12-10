"""Tests for the SleepIQ integration."""

from collections.abc import Callable
from datetime import timedelta
from http import HTTPStatus
import logging
from unittest.mock import MagicMock, create_autospec

from asyncsleepiq import (
    Side,
    SleepData,
    SleepIQAPIException,
    SleepIQBed,
    SleepIQConnectionException,
    SleepIQFoundation,
    SleepIQLoginException,
    SleepIQSleeper,
    SleepIQTimeoutException,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    RegistryEntryWithDefaults,
    async_fire_time_changed,
    mock_registry,
)

from homeassistant.components.sleepiq import _deduplicate_sleepers
from homeassistant.components.sleepiq.const import DOMAIN, IS_IN_BED, SLEEP_NUMBER
from homeassistant.components.sleepiq.coordinator import (
    LONGER_UPDATE_INTERVAL,
    SLEEP_DATA_UPDATE_INTERVAL,
    UPDATE_INTERVAL,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_USERNAME, PRESSURE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util.dt import utcnow

from .conftest import (
    BED_ID,
    SLEEPER_L_ID,
    SLEEPER_L_NAME,
    SLEEPER_L_NAME_LOWER,
    SLEEPER_R_ID,
    SLEEPER_R_NAME,
    SLEEPIQ_CONFIG,
    setup_platform,
)

ENTITY_IS_IN_BED = f"sensor.sleepnumber_{BED_ID}_{SLEEPER_L_NAME_LOWER}_{IS_IN_BED}"
ENTITY_PRESSURE = f"sensor.sleepnumber_{BED_ID}_{SLEEPER_L_NAME_LOWER}_{PRESSURE}"
ENTITY_SLEEP_NUMBER = (
    f"sensor.sleepnumber_{BED_ID}_{SLEEPER_L_NAME_LOWER}_{SLEEP_NUMBER}"
)


async def test_unload_entry(hass: HomeAssistant, mock_asyncsleepiq) -> None:
    """Test unloading the SleepIQ entry."""
    entry = await setup_platform(hass, "sensor")
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED
    assert not hass.data.get(DOMAIN)


async def test_entry_setup_login_error(hass: HomeAssistant, mock_asyncsleepiq) -> None:
    """Test when sleepiq client is unable to login."""
    mock_asyncsleepiq.login.side_effect = SleepIQLoginException
    entry = await setup_platform(hass, None)
    assert not await hass.config_entries.async_setup(entry.entry_id)


async def test_entry_setup_timeout_error(
    hass: HomeAssistant, mock_asyncsleepiq
) -> None:
    """Test when sleepiq client timeout."""
    mock_asyncsleepiq.login.side_effect = SleepIQTimeoutException
    entry = await setup_platform(hass, None)
    assert not await hass.config_entries.async_setup(entry.entry_id)


async def test_entry_setup_connection_error(
    hass: HomeAssistant, mock_asyncsleepiq: MagicMock
) -> None:
    """Test that a transient connection failure retries instead of triggering reauth."""
    mock_asyncsleepiq.login.side_effect = SleepIQConnectionException(
        "Connection failure: DNS resolution failed"
    )
    entry = await setup_platform(hass, None)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_responsive_air_support_timeout(
    hass: HomeAssistant, mock_asyncsleepiq: MagicMock, mock_bed: MagicMock
) -> None:
    """Test a timeout while checking Responsive Air support retries setup."""
    mock_bed.sleepers[0].has_responsive_air.side_effect = SleepIQTimeoutException
    entry = await setup_platform(hass, None)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize(
    ("error", "state"),
    [
        (SleepIQTimeoutException("timed out"), ConfigEntryState.SETUP_RETRY),
        (
            SleepIQAPIException(HTTPStatus.INTERNAL_SERVER_ERROR, "server error"),
            ConfigEntryState.SETUP_RETRY,
        ),
        (
            SleepIQAPIException(HTTPStatus.UNAUTHORIZED, "unauthorized"),
            ConfigEntryState.SETUP_ERROR,
        ),
    ],
)
async def test_favorite_firmness_support_error(
    hass: HomeAssistant,
    mock_bed: MagicMock,
    mock_asyncsleepiq: MagicMock,
    error: Exception,
    state: ConfigEntryState,
) -> None:
    """Test only a 404 marks favorite firmness as unsupported during setup."""
    mock_bed.sleepers[0].fetch_favsleepnumber.side_effect = error
    entry = await setup_platform(hass, "number")
    assert entry.state is state


async def test_update_interval(hass: HomeAssistant, mock_asyncsleepiq) -> None:
    """Test update interval."""
    await setup_platform(hass, "sensor")
    assert mock_asyncsleepiq.fetch_bed_statuses.call_count == 1

    async_fire_time_changed(hass, utcnow() + UPDATE_INTERVAL)
    await hass.async_block_till_done()

    assert mock_asyncsleepiq.fetch_bed_statuses.call_count == 2


async def test_api_error(hass: HomeAssistant, mock_asyncsleepiq) -> None:
    """Test when sleepiq client is unable to login."""
    mock_asyncsleepiq.init_beds.side_effect = SleepIQAPIException
    entry = await setup_platform(hass, None)
    assert not await hass.config_entries.async_setup(entry.entry_id)


async def test_api_timeout(hass: HomeAssistant, mock_asyncsleepiq) -> None:
    """Test when sleepiq client timeout."""
    mock_asyncsleepiq.init_beds.side_effect = SleepIQTimeoutException
    entry = await setup_platform(hass, None)
    assert not await hass.config_entries.async_setup(entry.entry_id)


FETCH_PARAMS = [
    pytest.param(
        lambda client, bed: client.fetch_bed_statuses,
        "sensor",
        UPDATE_INTERVAL,
        id="bed_status",
    ),
    pytest.param(
        lambda client, bed: bed.fetch_pause_mode,
        "switch",
        LONGER_UPDATE_INTERVAL,
        id="pause_mode",
    ),
    pytest.param(
        lambda client, bed: bed.sleepers[0].fetch_favsleepnumber,
        "number",
        LONGER_UPDATE_INTERVAL,
        id="favorite_firmness",
    ),
    pytest.param(
        lambda client, bed: bed.sleepers[0].fetch_responsive_air,
        "switch",
        LONGER_UPDATE_INTERVAL,
        id="responsive_air",
    ),
    pytest.param(
        lambda client, bed: bed.sleepers[0].fetch_sleep_data,
        "sensor",
        SLEEP_DATA_UPDATE_INTERVAL,
        id="sleep_data",
    ),
]


@pytest.mark.parametrize(("get_fetch_mock", "platform", "interval"), FETCH_PARAMS)
async def test_update_auth_error_starts_reauth_flow(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_asyncsleepiq: MagicMock,
    mock_bed: MagicMock,
    get_fetch_mock: Callable[[MagicMock, MagicMock], MagicMock],
    platform: str,
    interval: timedelta,
) -> None:
    """Test an authentication failure during an update starts the reauth flow."""
    entry = await setup_platform(hass, platform)

    get_fetch_mock(mock_asyncsleepiq, mock_bed).side_effect = SleepIQAPIException(
        HTTPStatus.UNAUTHORIZED, "unauthorized"
    )
    freezer.tick(interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == entry.entry_id


async def test_update_api_error_does_not_start_reauth_flow(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_asyncsleepiq: MagicMock,
) -> None:
    """Test a non-authentication API error during an update does not start reauth."""
    await setup_platform(hass, "sensor")

    mock_asyncsleepiq.fetch_bed_statuses.side_effect = SleepIQAPIException(
        HTTPStatus.INTERNAL_SERVER_ERROR, "server error"
    )
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_asyncsleepiq.fetch_bed_statuses.call_count == 2
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


@pytest.mark.parametrize(("get_fetch_mock", "platform", "interval"), FETCH_PARAMS)
@pytest.mark.parametrize(
    ("exception", "level"),
    [
        pytest.param(SleepIQTimeoutException, logging.INFO, id="unreachable"),
        pytest.param(
            SleepIQAPIException(HTTPStatus.INTERNAL_SERVER_ERROR, "server error"),
            logging.ERROR,
            id="api_error",
        ),
    ],
)
async def test_update_failure_log_level(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_asyncsleepiq: MagicMock,
    mock_bed: MagicMock,
    get_fetch_mock: Callable[[MagicMock, MagicMock], MagicMock],
    platform: str,
    interval: timedelta,
    exception: Exception | type[Exception],
    level: int,
) -> None:
    """Test an unreachable service is logged at info level."""
    await setup_platform(hass, platform)

    get_fetch_mock(mock_asyncsleepiq, mock_bed).side_effect = exception
    freezer.tick(interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [
        record.levelno
        for record in caplog.records
        if record.name == "homeassistant.components.sleepiq.coordinator"
        and record.levelno > logging.DEBUG
    ] == [level]


async def test_unique_id_migration(hass: HomeAssistant, mock_asyncsleepiq) -> None:
    """Test migration of sensor unique IDs."""

    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        data=SLEEPIQ_CONFIG,
        unique_id=SLEEPIQ_CONFIG[CONF_USERNAME].lower(),
    )

    mock_entry.add_to_hass(hass)

    mock_registry(
        hass,
        {
            ENTITY_IS_IN_BED: RegistryEntryWithDefaults(
                entity_id=ENTITY_IS_IN_BED,
                unique_id=f"{BED_ID}_{SLEEPER_L_NAME}_{IS_IN_BED}",
                platform=DOMAIN,
                config_entry_id=mock_entry.entry_id,
            ),
            ENTITY_PRESSURE: RegistryEntryWithDefaults(
                entity_id=ENTITY_PRESSURE,
                unique_id=f"{BED_ID}_{SLEEPER_L_NAME}_{PRESSURE}",
                platform=DOMAIN,
                config_entry_id=mock_entry.entry_id,
            ),
            ENTITY_SLEEP_NUMBER: RegistryEntryWithDefaults(
                entity_id=ENTITY_SLEEP_NUMBER,
                unique_id=f"{BED_ID}_{SLEEPER_L_NAME}_{SLEEP_NUMBER}",
                platform=DOMAIN,
                config_entry_id=mock_entry.entry_id,
            ),
        },
    )
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    ent_reg = er.async_get(hass)  # pylint: disable=home-assistant-tests-registry-fixtures

    sensor_is_in_bed = ent_reg.async_get(ENTITY_IS_IN_BED)
    assert sensor_is_in_bed.unique_id == f"{SLEEPER_L_ID}_{IS_IN_BED}"

    sensor_pressure = ent_reg.async_get(ENTITY_PRESSURE)
    assert sensor_pressure.unique_id == f"{SLEEPER_L_ID}_{PRESSURE}"

    sensor_sleep_number = ent_reg.async_get(ENTITY_SLEEP_NUMBER)
    assert sensor_sleep_number.unique_id == f"{SLEEPER_L_ID}_{SLEEP_NUMBER}"


def _make_controller() -> MagicMock:
    """Build a bare controller bed with no foundation features."""
    controller = create_autospec(SleepIQBed)
    controller.name = "Firmness Control"
    controller.id = "ctrl_001"
    controller.mac_addr = "AA:BB:CC:DD:EE:01"
    controller.model = "Firmness Control, 360, Dual,Boxed"
    controller.paused = False

    ctrl_sleeper_l = create_autospec(SleepIQSleeper)
    ctrl_sleeper_l.side = Side.LEFT
    ctrl_sleeper_l.name = SLEEPER_L_NAME
    ctrl_sleeper_l.sleeper_id = SLEEPER_L_ID
    ctrl_sleeper_l.in_bed = True
    ctrl_sleeper_l.sleep_number = 40
    ctrl_sleeper_l.pressure = 1000
    ctrl_sleeper_l.sleep_data = SleepData(
        duration=28800,
        sleep_score=85,
        heart_rate=60,
        respiratory_rate=14,
        hrv=68,
    )

    ctrl_sleeper_r = create_autospec(SleepIQSleeper)
    ctrl_sleeper_r.side = Side.RIGHT
    ctrl_sleeper_r.name = SLEEPER_R_NAME
    ctrl_sleeper_r.sleeper_id = SLEEPER_R_ID
    ctrl_sleeper_r.in_bed = False
    ctrl_sleeper_r.sleep_number = 80
    ctrl_sleeper_r.pressure = 1400
    ctrl_sleeper_r.sleep_data = SleepData(
        duration=25200,
        sleep_score=78,
        heart_rate=65,
        respiratory_rate=15,
        hrv=72,
    )

    controller.sleepers = [ctrl_sleeper_l, ctrl_sleeper_r]
    controller.foundation = create_autospec(SleepIQFoundation)
    controller.foundation.lights = []
    controller.foundation.actuators = []
    controller.foundation.presets = []
    controller.foundation.foot_warmers = []
    controller.foundation.core_climates = []
    return controller


async def test_duplicate_beds_filtered(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_asyncsleepiq: MagicMock,
) -> None:
    """Test that duplicate bed objects sharing sleeper IDs are filtered."""
    mock_asyncsleepiq.beds["ctrl_001"] = _make_controller()

    entry = await setup_platform(hass, "sensor")
    assert entry.state is ConfigEntryState.LOADED

    sleeper_l_entities = [
        e
        for e in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        if SLEEPER_L_ID in e.unique_id
    ]
    sleeper_r_entities = [
        e
        for e in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        if SLEEPER_R_ID in e.unique_id
    ]

    assert len(sleeper_l_entities) > 0
    assert len(sleeper_r_entities) > 0

    bed_ids = list(mock_asyncsleepiq.beds)
    assert "ctrl_001" not in bed_ids
    assert BED_ID in bed_ids


async def test_duplicate_beds_controller_first(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_asyncsleepiq: MagicMock,
) -> None:
    """Test that the real bed survives even when the controller appears first."""
    real_bed = mock_asyncsleepiq.beds.pop(BED_ID)
    mock_asyncsleepiq.beds["ctrl_001"] = _make_controller()
    mock_asyncsleepiq.beds[BED_ID] = real_bed

    entry = await setup_platform(hass, "sensor")
    assert entry.state is ConfigEntryState.LOADED

    bed_ids = list(mock_asyncsleepiq.beds)
    assert BED_ID in bed_ids
    assert "ctrl_001" not in bed_ids


async def test_duplicate_beds_none_sleeper_ids_not_filtered(
    hass: HomeAssistant,
    mock_asyncsleepiq: MagicMock,
) -> None:
    """Test that beds with None sleeper IDs are not falsely treated as duplicates."""
    ghost_bed = create_autospec(SleepIQBed)
    ghost_bed.name = "Guest Bed"
    ghost_bed.id = "ghost_001"
    ghost_bed.mac_addr = "AA:BB:CC:DD:EE:02"
    ghost_bed.model = "Guest"
    ghost_bed.paused = False

    ghost_sleeper = create_autospec(SleepIQSleeper)
    ghost_sleeper.side = Side.LEFT
    ghost_sleeper.name = "Guest"
    ghost_sleeper.sleeper_id = None
    ghost_sleeper.in_bed = False
    ghost_sleeper.sleep_number = 50
    ghost_sleeper.pressure = 1200
    ghost_sleeper.sleep_data = SleepData(
        duration=0, sleep_score=0, heart_rate=0, respiratory_rate=0, hrv=0
    )

    ghost_bed.sleepers = [ghost_sleeper]
    ghost_bed.foundation = create_autospec(SleepIQFoundation)
    ghost_bed.foundation.lights = []
    ghost_bed.foundation.actuators = []
    ghost_bed.foundation.presets = []
    ghost_bed.foundation.foot_warmers = []
    ghost_bed.foundation.core_climates = []

    mock_asyncsleepiq.beds["ghost_001"] = ghost_bed

    entry = await setup_platform(hass, "sensor")
    assert entry.state is ConfigEntryState.LOADED
    assert "ghost_001" in mock_asyncsleepiq.beds


async def test_real_beds_sharing_sleeper_not_filtered(
    hass: HomeAssistant,
    mock_asyncsleepiq: MagicMock,
) -> None:
    """Test that two real beds sharing a sleeper profile are both preserved."""
    second_bed = create_autospec(SleepIQBed)
    second_bed.name = "Bedroom 2"
    second_bed.id = "bed_002"
    second_bed.mac_addr = "AA:BB:CC:DD:EE:03"
    second_bed.model = "C10"
    second_bed.paused = False

    shared_sleeper = create_autospec(SleepIQSleeper)
    shared_sleeper.side = Side.LEFT
    shared_sleeper.name = SLEEPER_L_NAME
    shared_sleeper.sleeper_id = SLEEPER_L_ID
    shared_sleeper.in_bed = False
    shared_sleeper.sleep_number = 50
    shared_sleeper.pressure = 1200
    shared_sleeper.sleep_data = SleepData(
        duration=0, sleep_score=0, heart_rate=0, respiratory_rate=0, hrv=0
    )

    other_sleeper = create_autospec(SleepIQSleeper)
    other_sleeper.side = Side.RIGHT
    other_sleeper.name = "Other Person"
    other_sleeper.sleeper_id = "99999"
    other_sleeper.in_bed = False
    other_sleeper.sleep_number = 60
    other_sleeper.pressure = 1100
    other_sleeper.sleep_data = SleepData(
        duration=0, sleep_score=0, heart_rate=0, respiratory_rate=0, hrv=0
    )

    second_bed.sleepers = [shared_sleeper, other_sleeper]
    second_bed.foundation = create_autospec(SleepIQFoundation)
    second_bed.foundation.lights = [MagicMock()]
    second_bed.foundation.actuators = []
    second_bed.foundation.presets = []
    second_bed.foundation.foot_warmers = []
    second_bed.foundation.core_climates = []

    mock_asyncsleepiq.beds["bed_002"] = second_bed

    entry = await setup_platform(hass, "sensor")
    assert entry.state is ConfigEntryState.LOADED
    assert BED_ID in mock_asyncsleepiq.beds
    assert "bed_002" in mock_asyncsleepiq.beds


async def test_identical_sleepers_both_with_features_preserved(
    hass: HomeAssistant,
    mock_asyncsleepiq: MagicMock,
) -> None:
    """Test that two feature-bearing beds with identical sleeper sets are both kept."""
    duplicate_bed = create_autospec(SleepIQBed)
    duplicate_bed.name = "Living Room Bed"
    duplicate_bed.id = "bed_003"
    duplicate_bed.mac_addr = "AA:BB:CC:DD:EE:04"
    duplicate_bed.model = "C10"
    duplicate_bed.paused = False

    dup_sleeper_l = create_autospec(SleepIQSleeper)
    dup_sleeper_l.side = Side.LEFT
    dup_sleeper_l.name = SLEEPER_L_NAME
    dup_sleeper_l.sleeper_id = SLEEPER_L_ID
    dup_sleeper_l.in_bed = False
    dup_sleeper_l.sleep_number = 50
    dup_sleeper_l.pressure = 1200
    dup_sleeper_l.sleep_data = SleepData(
        duration=0, sleep_score=0, heart_rate=0, respiratory_rate=0, hrv=0
    )

    dup_sleeper_r = create_autospec(SleepIQSleeper)
    dup_sleeper_r.side = Side.RIGHT
    dup_sleeper_r.name = SLEEPER_R_NAME
    dup_sleeper_r.sleeper_id = SLEEPER_R_ID
    dup_sleeper_r.in_bed = False
    dup_sleeper_r.sleep_number = 60
    dup_sleeper_r.pressure = 1100
    dup_sleeper_r.sleep_data = SleepData(
        duration=0, sleep_score=0, heart_rate=0, respiratory_rate=0, hrv=0
    )

    duplicate_bed.sleepers = [dup_sleeper_l, dup_sleeper_r]
    duplicate_bed.foundation = create_autospec(SleepIQFoundation)
    duplicate_bed.foundation.lights = [MagicMock()]
    duplicate_bed.foundation.actuators = []
    duplicate_bed.foundation.presets = []
    duplicate_bed.foundation.foot_warmers = []
    duplicate_bed.foundation.core_climates = []

    mock_asyncsleepiq.beds["bed_003"] = duplicate_bed

    entry = await setup_platform(hass, "sensor")
    assert entry.state is ConfigEntryState.LOADED
    assert BED_ID in mock_asyncsleepiq.beds
    assert "bed_003" in mock_asyncsleepiq.beds


def test_deduplicate_sleepers_removes_duplicates() -> None:
    """Test that duplicate sleepers with the same sleeper_id are removed."""
    gateway = MagicMock()
    bed = create_autospec(SleepIQBed)
    bed.name = "Test Bed"
    bed.id = "bed_1"

    sleeper_a = create_autospec(SleepIQSleeper)
    sleeper_a.sleeper_id = "0"
    sleeper_a.side = Side.LEFT

    sleeper_b = create_autospec(SleepIQSleeper)
    sleeper_b.sleeper_id = "0"
    sleeper_b.side = Side.RIGHT

    bed.sleepers = [sleeper_a, sleeper_b]
    gateway.beds = {"bed_1": bed}

    _deduplicate_sleepers(gateway)

    assert len(bed.sleepers) == 1
    assert bed.sleepers[0] is sleeper_a


def test_deduplicate_sleepers_keeps_distinct() -> None:
    """Test that distinct sleeper IDs are preserved and falsy IDs are deduplicated."""
    gateway = MagicMock()
    bed = create_autospec(SleepIQBed)
    bed.name = "Test Bed"
    bed.id = "bed_1"

    sleeper_a = create_autospec(SleepIQSleeper)
    sleeper_a.sleeper_id = SLEEPER_L_ID

    sleeper_b = create_autospec(SleepIQSleeper)
    sleeper_b.sleeper_id = SLEEPER_R_ID

    sleeper_c = create_autospec(SleepIQSleeper)
    sleeper_c.sleeper_id = None

    sleeper_d = create_autospec(SleepIQSleeper)
    sleeper_d.sleeper_id = None

    sleeper_e = create_autospec(SleepIQSleeper)
    sleeper_e.sleeper_id = ""

    sleeper_f = create_autospec(SleepIQSleeper)
    sleeper_f.sleeper_id = ""

    bed.sleepers = [sleeper_a, sleeper_b, sleeper_c, sleeper_d, sleeper_e, sleeper_f]
    gateway.beds = {"bed_1": bed}

    _deduplicate_sleepers(gateway)

    assert len(bed.sleepers) == 4
    assert bed.sleepers[0] is sleeper_a
    assert bed.sleepers[1] is sleeper_b
    assert bed.sleepers[2] is sleeper_c
    assert bed.sleepers[3] is sleeper_e


def test_deduplicate_sleepers_empty() -> None:
    """Test that an empty sleeper list causes no error."""
    gateway = MagicMock()
    bed = create_autospec(SleepIQBed)
    bed.name = "Empty Bed"
    bed.id = "bed_1"
    bed.sleepers = []
    gateway.beds = {"bed_1": bed}

    _deduplicate_sleepers(gateway)

    assert bed.sleepers == []


async def test_duplicate_sleepers_no_unique_id_errors(
    hass: HomeAssistant,
    mock_asyncsleepiq: MagicMock,
    mock_bed: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that duplicate sleepers do not produce unique ID errors."""
    dup_sleeper = create_autospec(SleepIQSleeper)
    dup_sleeper.side = Side.RIGHT
    dup_sleeper.name = "Duplicate"
    dup_sleeper.sleeper_id = SLEEPER_L_ID
    dup_sleeper.in_bed = False
    dup_sleeper.sleep_number = 50
    dup_sleeper.pressure = 1200
    dup_sleeper.sleep_data = SleepData(
        duration=0, sleep_score=0, heart_rate=0, respiratory_rate=0, hrv=0
    )
    mock_bed.sleepers.append(dup_sleeper)

    entry = await setup_platform(hass, Platform.BINARY_SENSOR)
    assert entry.state is ConfigEntryState.LOADED
    assert "does not generate unique IDs" not in caplog.text
