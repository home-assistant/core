"""Tests for the Zendure number platform."""

from collections.abc import Generator
from dataclasses import replace
from datetime import timedelta
import math
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion
from zendure import (
    UnsupportedPropertyError,
    ValidationError,
    WriteNotConfirmedError,
    WriteRejectedError,
    ZendureConnectionError,
    ZendureError,
)

from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberEntityCapabilityAttribute,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.components.zendure.const import DOMAIN
from homeassistant.const import STATE_UNKNOWN, Platform, TargetKey, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .conftest import build_snapshot

OUTPUT_LIMIT = "number.solarflow_2400_ac_output_limit"


@pytest.fixture(autouse=True)
def only_number_platform() -> Generator[None]:
    """Load only the number platform so the snapshot covers one platform."""
    with patch("homeassistant.components.zendure.PLATFORMS", [Platform.NUMBER]):
        yield


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the number entities."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("entity_id", "value", "key", "expected", "expected_state"),
    [
        pytest.param(OUTPUT_LIMIT, 300, "outputLimit", 300, "300.0", id="output_limit"),
        pytest.param(
            "number.solarflow_2400_ac_input_limit",
            400,
            "inputLimit",
            400,
            "400.0",
            id="input_limit",
        ),
        pytest.param(
            "number.solarflow_2400_ac_charge_limit",
            90,
            "socSet",
            90,
            "90.0",
            id="charge_limit",
        ),
    ],
)
async def test_set_value(
    hass: HomeAssistant,
    mock_zendure: MagicMock,
    entity_id: str,
    value: float,
    key: str,
    expected: int,
    expected_state: str,
) -> None:
    """Test setting a number writes the property and updates coordinator data."""
    snapshot = build_snapshot()
    mock_zendure.async_set.return_value = replace(
        snapshot, properties={**snapshot.properties, key: expected}
    )

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: value},
        blocking=True,
    )

    mock_zendure.async_set.assert_awaited_once_with(key, expected)
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == expected_state


@pytest.mark.usefixtures("init_integration")
async def test_set_value_kw_conversion_noise(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_zendure: MagicMock,
) -> None:
    """Test unit conversion float noise rounds to an integer watt value."""
    entity_registry.async_update_entity_options(
        OUTPUT_LIMIT, NUMBER_DOMAIN, {"unit_of_measurement": UnitOfPower.KILO_WATT}
    )
    await hass.async_block_till_done()

    snapshot = build_snapshot()
    mock_zendure.async_set.return_value = replace(
        snapshot, properties={**snapshot.properties, "outputLimit": 43}
    )

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: OUTPUT_LIMIT, NumberServiceArgument.VALUE: 0.043},
        blocking=True,
    )

    mock_zendure.async_set.assert_awaited_once_with("outputLimit", 43)
    assert type(mock_zendure.async_set.await_args.args[1]) is int


@pytest.mark.usefixtures("init_integration")
async def test_set_value_fractional_watts_not_rounded(
    hass: HomeAssistant,
    mock_zendure: MagicMock,
) -> None:
    """Test genuinely fractional watt values are passed through without rounding."""
    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: OUTPUT_LIMIT, NumberServiceArgument.VALUE: 42.5},
        blocking=True,
    )

    mock_zendure.async_set.assert_awaited_once_with("outputLimit", 42.5)
    assert type(mock_zendure.async_set.await_args.args[1]) is float


@pytest.mark.usefixtures("init_integration")
async def test_set_value_nan_rejected(
    hass: HomeAssistant,
    mock_zendure: MagicMock,
) -> None:
    """Test a non-finite NaN value raises a translated validation error."""
    with pytest.raises(ServiceValidationError) as excinfo:
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {TargetKey.ENTITY_ID: OUTPUT_LIMIT, NumberServiceArgument.VALUE: math.nan},
            blocking=True,
        )

    assert excinfo.value.translation_domain == DOMAIN
    assert excinfo.value.translation_key == "invalid_value"
    mock_zendure.async_set.assert_not_called()


@pytest.mark.usefixtures("init_integration")
async def test_dynamic_maximum(
    hass: HomeAssistant,
    mock_read: AsyncMock,
    mock_zendure: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a power limit follows the maximum the device reports."""
    assert (state := hass.states.get(OUTPUT_LIMIT)) is not None
    assert state.attributes[NumberEntityCapabilityAttribute.MAX] == 800

    snapshot = build_snapshot()
    mock_read.return_value = replace(
        snapshot, properties={**snapshot.properties, "inverseMaxPower": 600}
    )
    freezer.tick(timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(OUTPUT_LIMIT)) is not None
    assert state.attributes[NumberEntityCapabilityAttribute.MAX] == 600

    mock_read.return_value = replace(
        snapshot, properties={**snapshot.properties, "inverseMaxPower": None}
    )
    freezer.tick(timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(OUTPUT_LIMIT)) is not None
    assert state.state == STATE_UNKNOWN
    assert state.attributes[NumberEntityCapabilityAttribute.MAX] == 600

    mock_zendure.async_set.return_value = replace(
        snapshot,
        properties={
            **snapshot.properties,
            "outputLimit": 300,
            "inverseMaxPower": 600,
        },
    )
    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: OUTPUT_LIMIT, NumberServiceArgument.VALUE: 300},
        blocking=True,
    )

    mock_zendure.async_set.assert_awaited_once_with("outputLimit", 300)
    assert (state := hass.states.get(OUTPUT_LIMIT)) is not None
    assert state.state == "300.0"


@pytest.mark.usefixtures("mock_zendure")
async def test_missing_initial_upper_bound(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_read: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a power limit with no initial upper bound reports unknown."""
    snapshot = build_snapshot()
    mock_read.return_value = replace(
        snapshot, properties={**snapshot.properties, "inverseMaxPower": None}
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(OUTPUT_LIMIT)) is not None
    assert state.state == STATE_UNKNOWN

    mock_read.return_value = replace(
        snapshot, properties={**snapshot.properties, "inverseMaxPower": 600}
    )
    freezer.tick(timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(OUTPUT_LIMIT)) is not None
    assert state.state == "200.0"
    assert state.attributes[NumberEntityCapabilityAttribute.MAX] == 600


@pytest.mark.usefixtures("init_integration")
async def test_unknown_value(
    hass: HomeAssistant,
    mock_read: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a missing reported value shows as unknown."""
    snapshot = build_snapshot()
    mock_read.return_value = replace(
        snapshot, properties={**snapshot.properties, "outputLimit": None}
    )
    freezer.tick(timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(OUTPUT_LIMIT)) is not None
    assert state.state == STATE_UNKNOWN


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("side_effect", "expected", "translation_key"),
    [
        pytest.param(
            ValidationError("out of range"),
            ServiceValidationError,
            "invalid_value",
            id="validation_error",
        ),
        pytest.param(
            UnsupportedPropertyError("outputLimit"),
            ServiceValidationError,
            "invalid_value",
            id="unsupported_property",
        ),
        pytest.param(
            WriteRejectedError("rejected", code=500),
            HomeAssistantError,
            "write_rejected",
            id="write_rejected",
        ),
        pytest.param(
            WriteNotConfirmedError("no"),
            HomeAssistantError,
            "write_not_confirmed",
            id="write_not_confirmed",
        ),
        pytest.param(
            ZendureConnectionError("down"),
            HomeAssistantError,
            "communication_error",
            id="communication_error",
        ),
        pytest.param(
            ZendureError("odd"),
            HomeAssistantError,
            "unknown_error",
            id="unknown_error",
        ),
    ],
)
async def test_set_value_errors(
    hass: HomeAssistant,
    mock_zendure: MagicMock,
    side_effect: Exception,
    expected: type[HomeAssistantError],
    translation_key: str,
) -> None:
    """Test a failed write raises a translated error."""
    mock_zendure.async_set.side_effect = side_effect

    with pytest.raises(expected) as excinfo:
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {TargetKey.ENTITY_ID: OUTPUT_LIMIT, NumberServiceArgument.VALUE: 300},
            blocking=True,
        )

    assert excinfo.value.translation_domain == DOMAIN
    assert excinfo.value.translation_key == translation_key


@pytest.mark.usefixtures("mock_zendure")
async def test_missing_key_creates_no_entity(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_read: AsyncMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a property the device does not report creates no entity."""
    snapshot = build_snapshot()
    properties = dict(snapshot.properties)
    del properties["inputLimit"]
    mock_read.return_value = replace(snapshot, properties=properties)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert not entity_registry.async_get_entity_id(
        "number", "zendure", "TESTDEV00000001_inputLimit"
    )
    assert entity_registry.async_get_entity_id(
        "number", "zendure", "TESTDEV00000001_outputLimit"
    )
