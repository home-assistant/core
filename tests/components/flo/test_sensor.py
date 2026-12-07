"""Test Flo by Moen sensor entities."""

import json

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.homeassistant import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.const import (
    STATE_UNKNOWN,
    CommonServiceArgument,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM


@pytest.mark.usefixtures("aioclient_mock_fixture")
async def test_sensors(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    """Test Flo by Moen sensors."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    # we should have 10 entities for the valve
    assert (
        hass.states.get("sensor.smart_water_shutoff_current_system_mode").state
        == "home"
    )

    assert (
        hass.states.get("sensor.smart_water_shutoff_today_s_water_usage").state == "3.7"
    )
    assert (
        hass.states.get("sensor.smart_water_shutoff_today_s_water_usage").attributes[
            SensorEntityCapabilityAttribute.STATE_CLASS
        ]
        == SensorStateClass.TOTAL_INCREASING
    )

    last_event = hass.states.get("sensor.smart_water_shutoff_last_water_event")
    assert last_event is not None
    assert last_event.state == "2.4"
    assert (
        last_event.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    assert (
        hass.states.get("sensor.smart_water_shutoff_last_water_event_fixture").state
        == "Faucet"
    )

    last_event_duration = hass.states.get(
        "sensor.smart_water_shutoff_last_water_event_duration"
    )
    assert last_event_duration is not None
    assert last_event_duration.state == "158"
    assert (
        last_event_duration.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.DURATION
    )
    assert (
        last_event_duration.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    last_event_start = hass.states.get(
        "sensor.smart_water_shutoff_last_water_event_start"
    )
    assert last_event_start is not None
    assert last_event_start.state == "2026-07-12T14:12:03+00:00"
    assert (
        last_event_start.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TIMESTAMP
    )

    last_event_end = hass.states.get("sensor.smart_water_shutoff_last_water_event_end")
    assert last_event_end is not None
    assert last_event_end.state == "2026-07-12T14:14:41+00:00"
    assert (
        last_event_end.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TIMESTAMP
    )

    assert hass.states.get("sensor.smart_water_shutoff_water_flow_rate").state == "0"
    assert (
        hass.states.get("sensor.smart_water_shutoff_water_flow_rate").attributes[
            SensorEntityCapabilityAttribute.STATE_CLASS
        ]
        == SensorStateClass.MEASUREMENT
    )

    assert hass.states.get("sensor.smart_water_shutoff_water_pressure").state == "54.2"
    assert (
        hass.states.get("sensor.smart_water_shutoff_water_pressure").attributes[
            SensorEntityCapabilityAttribute.STATE_CLASS
        ]
        == SensorStateClass.MEASUREMENT
    )

    assert hass.states.get("sensor.smart_water_shutoff_water_temperature").state == "70"
    assert (
        hass.states.get("sensor.smart_water_shutoff_water_temperature").attributes[
            SensorEntityCapabilityAttribute.STATE_CLASS
        ]
        == SensorStateClass.MEASUREMENT
    )

    # and 3 entities for the detector
    assert hass.states.get("sensor.kitchen_sink_temperature").state == "61"
    assert (
        hass.states.get("sensor.kitchen_sink_temperature").attributes[
            SensorEntityCapabilityAttribute.STATE_CLASS
        ]
        == SensorStateClass.MEASUREMENT
    )

    assert hass.states.get("sensor.kitchen_sink_humidity").state == "43"
    assert (
        hass.states.get("sensor.kitchen_sink_humidity").attributes[
            SensorEntityCapabilityAttribute.STATE_CLASS
        ]
        == SensorStateClass.MEASUREMENT
    )

    assert hass.states.get("sensor.kitchen_sink_battery").state == "100"
    assert (
        hass.states.get("sensor.kitchen_sink_battery").attributes[
            SensorEntityCapabilityAttribute.STATE_CLASS
        ]
        == SensorStateClass.MEASUREMENT
    )


def _events_payload(*events: dict[str, object]) -> str:
    """Build a Flo Detect events response for the shutoff valve."""
    return json.dumps(
        {"items": [{"macAddress": "111111111111", "events": list(events)}]}
    )


@pytest.mark.parametrize(
    ("flodetect_events_response", "expected_gallons"),
    [
        pytest.param(
            _events_payload(
                {"id": "evt-blank", "totalGal": 99},
                {
                    "id": "evt-invalid",
                    "endAt": "not-a-timestamp",
                    "totalGal": 50,
                },
                {
                    "id": "evt-start-only",
                    "startAt": "2026-07-12T12:00:00-04:00",
                    "totalGal": 1.1,
                },
                {
                    "id": "evt-older",
                    "endAt": "2026-07-12T10:14:41-04:00",
                    "totalGal": 2.4,
                },
            ),
            "1.1",
            id="skips_unusable_timestamps",
        ),
        pytest.param(
            _events_payload({"id": "evt-blank", "totalGal": 99}),
            STATE_UNKNOWN,
            id="no_usable_timestamp",
        ),
    ],
    indirect=["flodetect_events_response"],
)
@pytest.mark.usefixtures("aioclient_mock_fixture")
async def test_last_event_ignores_unusable_timestamps(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    expected_gallons: str,
) -> None:
    """Missing or unparsable event times do not fail the update."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        hass.states.get("sensor.smart_water_shutoff_last_water_event").state
        == expected_gallons
    )
    assert hass.states.get("sensor.smart_water_shutoff_current_system_mode").state == (
        "home"
    )


@pytest.mark.parametrize(
    "flodetect_events_response",
    [
        _events_payload(
            {"id": "naive", "endAt": "2026-07-12T00:00:00", "totalGal": 9},
            {
                "id": "aware",
                "endAt": "2026-07-13T00:00:00Z",
                "startAt": "not-a-timestamp",
                "totalGal": 2.4,
            },
        )
    ],
    indirect=True,
)
@pytest.mark.usefixtures("aioclient_mock_fixture")
async def test_last_event_mixed_timezones_do_not_crash(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Naive and unparsable timestamps do not fail the device update."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.smart_water_shutoff_last_water_event").state == "2.4"
    assert (
        hass.states.get("sensor.smart_water_shutoff_last_water_event_start").state
        == STATE_UNKNOWN
    )
    assert (
        hass.states.get("sensor.smart_water_shutoff_last_water_event_end").state
        == "2026-07-13T00:00:00+00:00"
    )
    assert hass.states.get("sensor.smart_water_shutoff_current_system_mode").state == (
        "home"
    )


@pytest.mark.usefixtures("aioclient_mock_fixture")
async def test_manual_update_entity(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test manual update entity via service homeasasistant/update_entity."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})

    call_count = aioclient_mock.call_count
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {
            CommonServiceArgument.ENTITY_ID: [
                "sensor.smart_water_shutoff_current_system_mode"
            ]
        },
        blocking=True,
    )
    assert aioclient_mock.call_count == call_count + 4


@pytest.mark.parametrize("device_info_response", [225, 212, 220], indirect=True)
@pytest.mark.usefixtures("aioclient_mock_fixture")
async def test_water_temperature_placeholder_is_not_published(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """A valve with no temperature sensor reports a placeholder, not a reading."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        hass.states.get("sensor.smart_water_shutoff_water_temperature").state
        == STATE_UNKNOWN
    )

    # The detector measures ambient air and is unaffected.
    assert hass.states.get("sensor.kitchen_sink_temperature").state == "61"


@pytest.mark.parametrize("device_info_response", [211.9, 70], indirect=True)
@pytest.mark.usefixtures("aioclient_mock_fixture")
async def test_water_temperature_below_threshold_is_published(
    hass: HomeAssistant, config_entry: MockConfigEntry, device_info_response: str
) -> None:
    """Anything below boiling is a real reading and is published."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    expected = json.loads(device_info_response)["telemetry"]["current"]["tempF"]
    assert hass.states.get("sensor.smart_water_shutoff_water_temperature").state == str(
        round(expected, 1)
    )
