"""Tests for 1-Wire domain services."""

import asyncio
from collections.abc import Generator
from copy import deepcopy
import logging
from unittest.mock import MagicMock, patch

from aio_ownet.exceptions import OWServerConnectionError, OWServerProtocolError
from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockUser,
    async_fire_time_changed,
)

from homeassistant.components.onewire.const import (
    DOMAIN,
    OPTION_ENTRY_DEVICE_OPTIONS,
    OPTION_ENTRY_SENSOR_PRECISION,
)
from homeassistant.components.onewire.onewirehub import _DEVICE_SCAN_INTERVAL
from homeassistant.components.onewire.services import (
    OneWireService,
    OneWireServiceArgument,
)
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import (
    CONF_HOST,
    CONF_PORT,
    STATE_UNAVAILABLE,
    CommonServiceArgument,
    Platform,
    TargetKey,
)
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import async_update_entity

from . import setup_owproxy_mock_devices
from .const import ATTR_INJECT_READS, MOCK_OWPROXY_DEVICES


@pytest.fixture(autouse=True)
def override_platforms() -> Generator[None]:
    """Override PLATFORMS."""
    with patch("homeassistant.components.onewire._PLATFORMS", [Platform.SENSOR]):
        yield


@pytest.fixture(autouse=True)
def sleep_delays() -> Generator[list[float]]:
    """Record non-zero asyncio.sleep delays without waiting."""
    delays: list[float] = []
    orig_sleep = asyncio.sleep

    async def _fake_sleep(delay: float, result: object = None) -> object:
        if delay == 0:
            return await orig_sleep(0, result=result)
        delays.append(delay)
        return result

    with patch("asyncio.sleep", side_effect=_fake_sleep):
        yield delays


def _enable_uncached_reads(owproxy: MagicMock) -> list[str]:
    """Wrap owproxy.read to record paths and map /uncached/<p> to <p>."""
    reads: list[str] = []
    original_read = owproxy.return_value.read.side_effect

    async def _read_with_uncached(path: str) -> bytes:
        reads.append(path)
        if path.startswith("/uncached/"):
            return await original_read(path.removeprefix("/uncached"))
        return await original_read(path)

    owproxy.return_value.read.side_effect = _read_with_uncached
    return reads


async def test_poll_simultaneous_powered_and_parasitic(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
    sleep_delays: list[float],
) -> None:
    """Test simultaneous polling of powered (28, 3B, 42) and parasitic sensors."""
    mock_devices = deepcopy(MOCK_OWPROXY_DEVICES)
    mock_devices["28.111111111111"][ATTR_INJECT_READS]["/latesttemp"] = [b"   27.25"]
    mock_devices["3B.111111111111"][ATTR_INJECT_READS]["/latesttemp"] = [b"   28.5"]
    mock_devices["42.111111111111"][ATTR_INJECT_READS]["/latesttemp"] = [b"   29.5"]
    mock_devices["10.111111111111"][ATTR_INJECT_READS]["/temperature"] = [
        b"    25.123",
        b"    24.5",
    ]

    with patch.dict(MOCK_OWPROXY_DEVICES, mock_devices):
        setup_owproxy_mock_devices(
            owproxy,
            [
                "28.111111111111",
                "3B.111111111111",
                "42.111111111111",
                "10.111111111111",
            ],
        )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    reads = _enable_uncached_reads(owproxy)

    response = await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        blocking=True,
        return_response=True,
    )

    assert response == {"powered": 3, "parasitic": 1}
    owproxy.return_value.write.assert_awaited_once_with(
        "/simultaneous/temperature", b"1"
    )
    assert sleep_delays == [0.85]
    assert "/uncached/28.111111111111/latesttemp" in reads
    assert "/uncached/3B.111111111111/latesttemp" in reads
    assert "/uncached/42.111111111111/latesttemp" in reads
    assert "/uncached/10.111111111111/latesttemp" not in reads
    assert hass.states.get("sensor.28_111111111111_temperature").state == "27.25"
    assert hass.states.get("sensor.3b_111111111111_temperature").state == "28.5"
    assert hass.states.get("sensor.42_111111111111_temperature").state == "29.5"
    assert hass.states.get("sensor.10_111111111111_temperature").state == "24.5"


@pytest.mark.parametrize(
    ("tempres", "service_data", "expected_wait"),
    [
        pytest.param(b"     9", {}, 0.15, id="9bit-tempres"),
        pytest.param(b"    10", {}, 0.25, id="10bit-tempres"),
        pytest.param(b"    11", {}, 0.45, id="11bit-tempres"),
        pytest.param(b"    12", {}, 0.85, id="12bit-tempres"),
        pytest.param(
            b"    12",
            {OneWireServiceArgument.CONVERSION_WAIT: 0.3},
            0.3,
            id="explicit-override",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_poll_simultaneous_wait_time_from_tempres(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
    sleep_delays: list[float],
    tempres: bytes,
    service_data: dict[str, object],
    expected_wait: float,
) -> None:
    """Test conversion wait is derived from known hardware tempres or overridden."""
    mock_devices = deepcopy(MOCK_OWPROXY_DEVICES)
    mock_devices["28.111111111111"][ATTR_INJECT_READS]["/tempres"] = [tempres]
    mock_devices["28.111111111111"][ATTR_INJECT_READS]["/latesttemp"] = [b"    22.0"]

    with (
        patch(
            "homeassistant.components.onewire._PLATFORMS",
            [Platform.SENSOR, Platform.SELECT],
        ),
        patch.dict(MOCK_OWPROXY_DEVICES, mock_devices),
    ):
        setup_owproxy_mock_devices(owproxy, ["28.111111111111"])
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    _enable_uncached_reads(owproxy)

    await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        service_data,
        blocking=True,
    )

    assert sleep_delays == [expected_wait]
    assert hass.states.get("sensor.28_111111111111_temperature").state == "22.0"


async def test_poll_simultaneous_wait_time_unknown_resolution_is_conservative(
    hass: HomeAssistant,
    owproxy: MagicMock,
    sleep_delays: list[float],
) -> None:
    """Test unknown hardware tempres uses 0.85 s even with temperature9 option."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_USER,
        data={CONF_HOST: "1.2.3.4", CONF_PORT: 1234},
        options={
            OPTION_ENTRY_DEVICE_OPTIONS: {
                "28.111111111111": {OPTION_ENTRY_SENSOR_PRECISION: "temperature9"}
            }
        },
    )
    entry.add_to_hass(hass)

    mock_devices = deepcopy(MOCK_OWPROXY_DEVICES)
    mock_devices["28.111111111111"][ATTR_INJECT_READS] = {
        "/type": [b"DS18B20"],
        "/power": [b"     1"],
        "/temperature9": [b"    21.0"],
        "/latesttemp": [b"    22.0", b"    23.0"],
    }
    with patch.dict(MOCK_OWPROXY_DEVICES, mock_devices):
        setup_owproxy_mock_devices(owproxy, ["28.111111111111"])

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    _enable_uncached_reads(owproxy)

    await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        blocking=True,
    )
    assert sleep_delays == [0.85]
    assert hass.states.get("sensor.28_111111111111_temperature").state == "22.0"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_poll_simultaneous_wait_updates_on_tempres_select(
    hass: HomeAssistant,
    owproxy: MagicMock,
    sleep_delays: list[float],
) -> None:
    """Test changing tempres via select updates conversion wait immediately."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_USER,
        data={CONF_HOST: "1.2.3.4", CONF_PORT: 1234},
        options={
            OPTION_ENTRY_DEVICE_OPTIONS: {
                "28.111111111111": {OPTION_ENTRY_SENSOR_PRECISION: "temperature9"}
            }
        },
    )
    entry.add_to_hass(hass)

    mock_devices = deepcopy(MOCK_OWPROXY_DEVICES)
    mock_devices["28.111111111111"][ATTR_INJECT_READS] = {
        "/type": [b"DS18B20"],
        "/power": [b"     1"],
        "/temperature9": [b"    21.0"],
        "/tempres": [b"     9"],
        "/latesttemp": [b"    22.0", b"    23.0"],
    }
    with (
        patch(
            "homeassistant.components.onewire._PLATFORMS",
            [Platform.SENSOR, Platform.SELECT],
        ),
        patch.dict(MOCK_OWPROXY_DEVICES, mock_devices),
    ):
        setup_owproxy_mock_devices(owproxy, ["28.111111111111"])
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    _enable_uncached_reads(owproxy)

    await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        blocking=True,
    )
    assert sleep_delays == [0.15]

    sleep_delays.clear()
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: "select.28_111111111111_temperature_resolution",
            SelectServiceArgument.OPTION: "12",
        },
        blocking=True,
    )
    owproxy.return_value.write.assert_any_call("/28.111111111111/tempres", b"12")

    await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        blocking=True,
    )
    assert sleep_delays == [0.85]
    assert hass.states.get("sensor.28_111111111111_temperature").state == "23.0"


async def test_poll_simultaneous_coupler_branch_uses_sequential_poll(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
    sleep_delays: list[float],
) -> None:
    """Test sensors behind a 1F coupler are polled sequentially, not via broadcast."""
    mock_devices = deepcopy(MOCK_OWPROXY_DEVICES)
    mock_devices["1F.111111111111"]["branches"]["main"] = {
        "28.333333333333": {
            ATTR_INJECT_READS: {
                "/type": [b"DS18B20"],
                "/power": [b"     1"],
                "/temperature": [b"    19.0", b"    19.75"],
            }
        }
    }
    with patch.dict(MOCK_OWPROXY_DEVICES, mock_devices):
        setup_owproxy_mock_devices(owproxy, ["1F.111111111111"])

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    reads = _enable_uncached_reads(owproxy)

    response = await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        blocking=True,
        return_response=True,
    )

    assert response == {"powered": 0, "parasitic": 1}
    owproxy.return_value.write.assert_not_awaited()
    assert sleep_delays == []
    assert "/uncached/1F.111111111111/main/28.333333333333/latesttemp" not in reads
    assert "/uncached/1F.111111111111/main/28.333333333333/temperature" in reads
    assert hass.states.get("sensor.28_333333333333_temperature").state == "19.75"


@pytest.mark.parametrize(
    ("initial_reads", "latesttemp_raw", "fallback_reads", "expected_state"),
    [
        pytest.param(
            [b"   20.125"],
            b"     85",
            [b"   20.25"],
            "20.25",
            id="por-85-fallback",
        ),
        pytest.param(
            [b"   20.125"],
            b"   85.00",
            [b"   20.5"],
            "20.5",
            id="por-85.00-fallback",
        ),
        pytest.param(
            [OWServerProtocolError],
            b"     85",
            [b"   21.75"],
            "21.75",
            id="por-from-unavailable-fallback",
        ),
        pytest.param(
            [b"   78.0"],
            b"     85",
            [],
            "85",
            id="near-85-no-fallback",
        ),
        pytest.param(
            [b"   20.125"],
            b"     85",
            [b"     85"],
            "85",
            id="true-85-confirmed",
        ),
        pytest.param(
            [b"   20.125"],
            b"     85",
            [OWServerProtocolError],
            STATE_UNAVAILABLE,
            id="por-85-fallback-error-unavailable",
        ),
    ],
)
async def test_poll_simultaneous_85c_fallback(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
    initial_reads: list[bytes | type[Exception]],
    latesttemp_raw: bytes,
    fallback_reads: list[bytes | type[Exception]],
    expected_state: str,
) -> None:
    """Test 85 C power-on-reset spike detection and fallback read."""
    mock_devices = deepcopy(MOCK_OWPROXY_DEVICES)
    mock_devices["28.111111111111"][ATTR_INJECT_READS] = {
        "/type": [b"DS18B20"],
        "/power": [b"     1"],
        "/temperature": [*initial_reads, *fallback_reads],
        "/latesttemp": [latesttemp_raw],
    }
    with patch.dict(MOCK_OWPROXY_DEVICES, mock_devices):
        setup_owproxy_mock_devices(owproxy, ["28.111111111111"])

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    reads = _enable_uncached_reads(owproxy)

    if expected_state == STATE_UNAVAILABLE:
        with pytest.raises(HomeAssistantError) as exc_info:
            await hass.services.async_call(
                DOMAIN,
                OneWireService.POLL_SIMULTANEOUS,
                blocking=True,
            )
        assert exc_info.value.translation_key == "read_failed"
    else:
        await hass.services.async_call(
            DOMAIN,
            OneWireService.POLL_SIMULTANEOUS,
            blocking=True,
        )

    assert hass.states.get("sensor.28_111111111111_temperature").state == expected_state
    expected_fallback_count = 1 if fallback_reads else 0
    assert (
        reads.count("/uncached/28.111111111111/temperature") == expected_fallback_count
    )
    assert "/28.111111111111/temperature" not in reads


async def test_poll_simultaneous_exclude_parasitic_and_non_simultaneous(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
) -> None:
    """Test include_parasitic=False and exclusion of non-simultaneous sensors."""
    mock_devices = deepcopy(MOCK_OWPROXY_DEVICES)
    mock_devices["28.111111111111"][ATTR_INJECT_READS]["/latesttemp"] = [b"   27.0"]
    mock_devices["10.111111111111"][ATTR_INJECT_READS]["/temperature"] = [
        b"    25.123",
        b"    25.5",
    ]

    with patch.dict(MOCK_OWPROXY_DEVICES, mock_devices):
        setup_owproxy_mock_devices(
            owproxy,
            ["28.111111111111", "10.111111111111", "26.111111111111"],
        )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    _enable_uncached_reads(owproxy)

    response = await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        {OneWireServiceArgument.INCLUDE_PARASITIC: False},
        blocking=True,
        return_response=True,
    )
    assert response == {"powered": 1, "parasitic": 0}
    assert hass.states.get("sensor.28_111111111111_temperature").state == "27.0"
    assert hass.states.get("sensor.10_111111111111_temperature").state == "25.123"


async def test_poll_simultaneous_entity_id_filter(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
    sleep_delays: list[float],
) -> None:
    """Test entity_id scopes both powered and parasitic simultaneous polls."""
    mock_devices = deepcopy(MOCK_OWPROXY_DEVICES)
    mock_devices["28.111111111111"][ATTR_INJECT_READS]["/latesttemp"] = [b"   27.0"]
    mock_devices["3B.111111111111"][ATTR_INJECT_READS]["/latesttemp"] = [b"   28.0"]
    mock_devices["10.111111111111"][ATTR_INJECT_READS]["/temperature"] = [
        b"    25.123",
        b"    25.5",
    ]

    with patch.dict(MOCK_OWPROXY_DEVICES, mock_devices):
        setup_owproxy_mock_devices(
            owproxy,
            ["28.111111111111", "3B.111111111111", "10.111111111111"],
        )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    reads = _enable_uncached_reads(owproxy)

    res_one_powered = await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        {CommonServiceArgument.ENTITY_ID: ["sensor.28_111111111111_temperature"]},
        blocking=True,
        return_response=True,
    )
    assert res_one_powered == {"powered": 1, "parasitic": 0}
    assert "/uncached/28.111111111111/latesttemp" in reads
    assert "/uncached/3B.111111111111/latesttemp" not in reads
    assert hass.states.get("sensor.28_111111111111_temperature").state == "27.0"
    assert hass.states.get("sensor.3b_111111111111_temperature").state == "28.243"

    # Target only the parasitic sensor: no simultaneous broadcast should be sent
    owproxy.return_value.write.reset_mock()
    sleep_delays.clear()
    res_parasitic_only = await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        {CommonServiceArgument.ENTITY_ID: ["sensor.10_111111111111_temperature"]},
        blocking=True,
        return_response=True,
    )
    assert res_parasitic_only == {"powered": 0, "parasitic": 1}
    owproxy.return_value.write.assert_not_awaited()
    assert sleep_delays == []
    assert hass.states.get("sensor.10_111111111111_temperature").state == "25.5"


async def test_poll_simultaneous_skips_disabled_entity(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test disabled temperature entities are excluded from simultaneous polling."""
    setup_owproxy_mock_devices(owproxy, ["28.111111111111"])
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    entity_registry.async_update_entity(
        "sensor.28_111111111111_temperature",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    await hass.async_block_till_done()

    response = await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        blocking=True,
        return_response=True,
    )
    assert response == {"powered": 0, "parasitic": 0}
    owproxy.return_value.write.assert_not_awaited()


async def test_poll_simultaneous_power_read_error_fallback_and_recovery(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
    sleep_delays: list[float],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test /power read error falls back to parasitic and recovers on rescan."""
    mock_devices = deepcopy(MOCK_OWPROXY_DEVICES)
    mock_devices["28.111111111111"][ATTR_INJECT_READS]["/power"] = [
        OWServerProtocolError,
        b"     1",
    ]
    mock_devices["28.111111111111"][ATTR_INJECT_READS]["/temperature"] = [
        b"    26.0",
        b"    26.5",
    ]
    mock_devices["28.111111111111"][ATTR_INJECT_READS]["/latesttemp"] = [
        b"    27.0",
    ]
    with patch.dict(MOCK_OWPROXY_DEVICES, mock_devices):
        setup_owproxy_mock_devices(owproxy, ["28.111111111111"])

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    reads = _enable_uncached_reads(owproxy)

    response = await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        blocking=True,
        return_response=True,
    )
    assert response == {"powered": 0, "parasitic": 1}
    owproxy.return_value.write.assert_not_awaited()
    assert sleep_delays == []
    assert "/uncached/28.111111111111/temperature" in reads
    assert hass.states.get("sensor.28_111111111111_temperature").state == "26.5"

    # Trigger periodic device scan where /power succeeds -> sensor recovers to powered
    with patch.dict(MOCK_OWPROXY_DEVICES, mock_devices):
        setup_owproxy_mock_devices(owproxy, ["28.111111111111"])
        # Keep only the second /power and /latesttemp entries
        mock_scan_reads = owproxy.return_value.read.side_effect

        async def _scan_then_poll(path: str) -> bytes:
            if path == "/28.111111111111/power":
                return b"     1"
            if path == "/uncached/28.111111111111/latesttemp":
                return b"    27.0"
            return await mock_scan_reads(path)

        owproxy.return_value.read.side_effect = _scan_then_poll

    freezer.tick(_DEVICE_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    res_recovered = await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        {OneWireServiceArgument.INCLUDE_PARASITIC: False},
        blocking=True,
        return_response=True,
    )
    assert res_recovered == {"powered": 1, "parasitic": 0}
    assert hass.states.get("sensor.28_111111111111_temperature").state == "27.0"

    # Trigger another scan where /power fails -> sensor conservatively reverts to parasitic
    with patch.dict(MOCK_OWPROXY_DEVICES, mock_devices):
        setup_owproxy_mock_devices(owproxy, ["28.111111111111"])
        mock_scan_reads_2 = owproxy.return_value.read.side_effect

        async def _scan_lost_power(path: str) -> bytes:
            if path == "/28.111111111111/power":
                raise OWServerProtocolError
            if path == "/uncached/28.111111111111/temperature":
                return b"    27.5"
            return await mock_scan_reads_2(path)

        owproxy.return_value.read.side_effect = _scan_lost_power

    freezer.tick(_DEVICE_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    res_lost_power = await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        {OneWireServiceArgument.INCLUDE_PARASITIC: True},
        blocking=True,
        return_response=True,
    )
    assert res_lost_power == {"powered": 0, "parasitic": 1}
    assert hass.states.get("sensor.28_111111111111_temperature").state == "27.5"


async def test_poll_simultaneous_write_failure(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test OWServerError during broadcast marks targets unavailable and raises."""
    setup_owproxy_mock_devices(owproxy, ["28.111111111111"])
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    caplog.set_level(logging.INFO)
    owproxy.return_value.write.side_effect = OWServerConnectionError("bus offline")
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            OneWireService.POLL_SIMULTANEOUS,
            blocking=True,
        )
    assert exc_info.value.translation_key == "write_failed"
    assert str(exc_info.value) == "Error writing to /simultaneous/temperature"
    assert (
        hass.states.get("sensor.28_111111111111_temperature").state == STATE_UNAVAILABLE
    )
    assert (
        "homeassistant.components.onewire.entity",
        logging.INFO,
        "Error fetching Temperature data: bus offline",
    ) in caplog.record_tuples

    # Second consecutive failure while already unavailable does not log again
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            OneWireService.POLL_SIMULTANEOUS,
            blocking=True,
        )
    assert caplog.text.count("Error fetching Temperature data: bus offline") == 1


async def test_poll_simultaneous_latesttemp_error_marks_unavailable(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
) -> None:
    """Test partial latesttemp failure updates healthy sensors and counts only them."""
    mock_devices = deepcopy(MOCK_OWPROXY_DEVICES)
    mock_devices["28.111111111111"][ATTR_INJECT_READS]["/latesttemp"] = [
        OWServerProtocolError,
        b"   26.75",
    ]
    mock_devices["28.222222222222"][ATTR_INJECT_READS]["/latesttemp"] = [
        b"   23.5",
        b"   23.75",
    ]
    with patch.dict(MOCK_OWPROXY_DEVICES, mock_devices):
        setup_owproxy_mock_devices(owproxy, ["28.111111111111", "28.222222222222"])

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    _enable_uncached_reads(owproxy)

    response = await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        blocking=True,
        return_response=True,
    )
    assert response == {"powered": 1, "parasitic": 0}
    assert (
        hass.states.get("sensor.28_111111111111_temperature").state == STATE_UNAVAILABLE
    )
    assert hass.states.get("sensor.28_222222222222_temperature").state == "23.5"

    response = await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        blocking=True,
        return_response=True,
    )
    assert response == {"powered": 2, "parasitic": 0}
    assert hass.states.get("sensor.28_111111111111_temperature").state == "26.75"
    assert hass.states.get("sensor.28_222222222222_temperature").state == "23.75"


async def test_poll_simultaneous_all_reads_fail_raises(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
) -> None:
    """Test HomeAssistantError is raised only when all targeted sensor reads fail."""
    mock_devices = deepcopy(MOCK_OWPROXY_DEVICES)
    mock_devices["28.111111111111"][ATTR_INJECT_READS]["/latesttemp"] = [
        OWServerProtocolError,
    ]
    mock_devices["10.111111111111"][ATTR_INJECT_READS]["/temperature"] = [
        b"    25.123",
        OWServerProtocolError,
    ]
    with patch.dict(MOCK_OWPROXY_DEVICES, mock_devices):
        setup_owproxy_mock_devices(owproxy, ["28.111111111111", "10.111111111111"])

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    _enable_uncached_reads(owproxy)

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            OneWireService.POLL_SIMULTANEOUS,
            blocking=True,
        )
    assert exc_info.value.translation_key == "read_failed"
    assert (
        hass.states.get("sensor.28_111111111111_temperature").state == STATE_UNAVAILABLE
    )
    assert (
        hass.states.get("sensor.10_111111111111_temperature").state == STATE_UNAVAILABLE
    )


async def test_poll_simultaneous_multi_entry_and_scoping(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
) -> None:
    """Test multi-hub aggregation and config_entry_id scoping."""
    mock_devices = deepcopy(MOCK_OWPROXY_DEVICES)
    mock_devices["28.111111111111"][ATTR_INJECT_READS]["/latesttemp"] = [
        b"   27.5",
        b"   27.75",
    ]
    with patch.dict(MOCK_OWPROXY_DEVICES, mock_devices):
        setup_owproxy_mock_devices(owproxy, ["28.111111111111"])
        await hass.config_entries.async_setup(config_entry.entry_id)

        entry2 = MockConfigEntry(
            domain=DOMAIN,
            source=SOURCE_USER,
            data={CONF_HOST: "1.2.3.5", CONF_PORT: 1234},
            entry_id="entry_2",
        )
        entry2.add_to_hass(hass)
        setup_owproxy_mock_devices(owproxy, ["3B.111111111111"])
        await hass.config_entries.async_setup(entry2.entry_id)
    await hass.async_block_till_done()

    multi_reads = {
        "/uncached/28.111111111111/latesttemp": [b"   27.5", b"   27.75"],
        "/uncached/3B.111111111111/latesttemp": [b"   29.0"],
    }

    async def _multi_read(path: str) -> bytes:
        return multi_reads[path].pop(0)

    owproxy.return_value.read.side_effect = _multi_read

    # Scoped to first entry only
    res_scoped = await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        {CommonServiceArgument.CONFIG_ENTRY_ID: config_entry.entry_id},
        blocking=True,
        return_response=True,
    )
    assert res_scoped == {"powered": 1, "parasitic": 0}
    assert hass.states.get("sensor.28_111111111111_temperature").state == "27.5"

    # Aggregated across both loaded entries
    res_all = await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        blocking=True,
        return_response=True,
    )
    assert res_all == {"powered": 2, "parasitic": 0}
    assert hass.states.get("sensor.28_111111111111_temperature").state == "27.75"
    assert hass.states.get("sensor.3b_111111111111_temperature").state == "29.0"


@pytest.mark.parametrize(
    "invalid_wait",
    [
        pytest.param(0.05, id="below-min"),
        pytest.param(2.5, id="above-max"),
    ],
)
async def test_poll_simultaneous_invalid_conversion_wait(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
    invalid_wait: float,
) -> None:
    """Test conversion_wait schema rejects out-of-range values."""
    setup_owproxy_mock_devices(owproxy, ["28.111111111111"])
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(probatio.error.Error):
        await hass.services.async_call(
            DOMAIN,
            OneWireService.POLL_SIMULTANEOUS,
            {OneWireServiceArgument.CONVERSION_WAIT: invalid_wait},
            blocking=True,
        )


async def test_poll_simultaneous_entry_validation_errors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
) -> None:
    """Test validation errors for missing, unloaded, and zero-loaded entries."""
    setup_owproxy_mock_devices(owproxy, ["28.111111111111"])
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            OneWireService.POLL_SIMULTANEOUS,
            {CommonServiceArgument.CONFIG_ENTRY_ID: "missing_entry"},
            blocking=True,
        )
    assert exc_info.value.translation_key == "service_config_entry_not_found"

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            OneWireService.POLL_SIMULTANEOUS,
            {CommonServiceArgument.CONFIG_ENTRY_ID: config_entry.entry_id},
            blocking=True,
        )
    assert exc_info.value.translation_key == "service_config_entry_not_loaded"

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            OneWireService.POLL_SIMULTANEOUS,
            blocking=True,
        )
    assert exc_info.value.translation_key == "no_loaded_entries"


async def test_poll_simultaneous_lock_serializes_concurrent_calls(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
) -> None:
    """Test concurrent poll_simultaneous calls are serialized by the hub lock."""
    mock_devices = deepcopy(MOCK_OWPROXY_DEVICES)
    mock_devices["28.111111111111"][ATTR_INJECT_READS]["/latesttemp"] = [
        b"   27.0",
        b"   28.0",
    ]
    with patch.dict(MOCK_OWPROXY_DEVICES, mock_devices):
        setup_owproxy_mock_devices(owproxy, ["28.111111111111"])

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    events: list[str] = []
    first_entered = asyncio.Event()
    release_first = asyncio.Event()
    original_read = owproxy.return_value.read.side_effect

    async def _slow_write(path: str, data: bytes) -> None:
        events.append("write")
        if not first_entered.is_set():
            first_entered.set()
            await release_first.wait()

    async def _read_tracked(path: str) -> bytes:
        events.append(f"read:{path}")
        if path.startswith("/uncached/"):
            return await original_read(path.removeprefix("/uncached"))
        return await original_read(path)

    owproxy.return_value.write.side_effect = _slow_write
    owproxy.return_value.read.side_effect = _read_tracked

    task1 = hass.async_create_task(
        hass.services.async_call(
            DOMAIN,
            OneWireService.POLL_SIMULTANEOUS,
            blocking=True,
        )
    )
    await first_entered.wait()
    task2 = hass.async_create_task(
        hass.services.async_call(
            DOMAIN,
            OneWireService.POLL_SIMULTANEOUS,
            blocking=True,
        )
    )
    await asyncio.sleep(0)
    assert events == ["write"]

    release_first.set()
    await asyncio.gather(task1, task2)

    assert events == [
        "write",
        "read:/uncached/28.111111111111/latesttemp",
        "write",
        "read:/uncached/28.111111111111/latesttemp",
    ]


async def test_poll_simultaneous_empty_entity_id(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
    sleep_delays: list[float],
) -> None:
    """Test empty entity_id list does not fall back to polling all sensors."""
    setup_owproxy_mock_devices(owproxy, ["28.111111111111"])
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    response = await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        {CommonServiceArgument.ENTITY_ID: []},
        blocking=True,
        return_response=True,
    )

    assert response == {"powered": 0, "parasitic": 0}
    owproxy.return_value.write.assert_not_awaited()
    assert sleep_delays == []


@pytest.mark.parametrize(
    "entity_ids",
    [
        pytest.param(["sensor.nonexistent_temperature"], id="unknown-entity"),
        pytest.param(["sensor.26_111111111111_temperature"], id="unsupported-ds2438"),
    ],
)
async def test_poll_simultaneous_unsupported_entity_id_raises(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
    sleep_delays: list[float],
    entity_ids: list[str],
) -> None:
    """Test unknown or unsupported entity_id raises ServiceValidationError."""
    setup_owproxy_mock_devices(owproxy, ["28.111111111111", "26.111111111111"])
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            OneWireService.POLL_SIMULTANEOUS,
            {CommonServiceArgument.ENTITY_ID: entity_ids},
            blocking=True,
        )

    assert exc_info.value.translation_key == "unsupported_entities"
    owproxy.return_value.write.assert_not_awaited()
    assert sleep_delays == []


async def test_poll_simultaneous_entity_id_across_multiple_hubs(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
) -> None:
    """Test entity_id validation spans all resolved hubs without false failure."""
    mock_devices = deepcopy(MOCK_OWPROXY_DEVICES)
    mock_devices["28.111111111111"][ATTR_INJECT_READS]["/latesttemp"] = [b"   27.5"]
    with patch.dict(MOCK_OWPROXY_DEVICES, mock_devices):
        setup_owproxy_mock_devices(owproxy, ["28.111111111111"])
        await hass.config_entries.async_setup(config_entry.entry_id)

        entry2 = MockConfigEntry(
            domain=DOMAIN,
            source=SOURCE_USER,
            data={CONF_HOST: "1.2.3.5", CONF_PORT: 1234},
            entry_id="entry_2",
        )
        entry2.add_to_hass(hass)
        setup_owproxy_mock_devices(owproxy, ["3B.111111111111"])
        await hass.config_entries.async_setup(entry2.entry_id)
    await hass.async_block_till_done()

    multi_reads = {
        "/uncached/28.111111111111/latesttemp": [b"   27.5"],
        "/uncached/3B.111111111111/latesttemp": [b"   29.0"],
    }

    async def _multi_read(path: str) -> bytes:
        return multi_reads[path].pop(0)

    owproxy.return_value.read.side_effect = _multi_read

    res = await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        {
            CommonServiceArgument.ENTITY_ID: [
                "sensor.28_111111111111_temperature",
                "sensor.3b_111111111111_temperature",
            ]
        },
        blocking=True,
        return_response=True,
    )
    assert res == {"powered": 2, "parasitic": 0}

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            OneWireService.POLL_SIMULTANEOUS,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: config_entry.entry_id,
                CommonServiceArgument.ENTITY_ID: ["sensor.3b_111111111111_temperature"],
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "unsupported_entities"


async def test_poll_simultaneous_unload_during_wait(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
) -> None:
    """Test unloading the config entry during conversion wait exits cleanly."""
    setup_owproxy_mock_devices(owproxy, ["28.111111111111"])
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    reads = _enable_uncached_reads(owproxy)
    orig_sleep = asyncio.sleep

    async def _unload_during_sleep(delay: float, result: object = None) -> object:
        if delay == 0:
            return await orig_sleep(0, result=result)
        await hass.config_entries.async_unload(config_entry.entry_id)
        return result

    with patch("asyncio.sleep", side_effect=_unload_during_sleep):
        response = await hass.services.async_call(
            DOMAIN,
            OneWireService.POLL_SIMULTANEOUS,
            blocking=True,
            return_response=True,
        )

    assert response == {"powered": 0, "parasitic": 0}
    assert "/uncached/28.111111111111/latesttemp" not in reads


async def test_poll_simultaneous_requires_domain_control(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
    hass_read_only_user: MockUser,
    hass_admin_user: MockUser,
) -> None:
    """Test poll_simultaneous enforces verify_domain_control permissions."""
    mock_devices = deepcopy(MOCK_OWPROXY_DEVICES)
    mock_devices["28.111111111111"][ATTR_INJECT_READS]["/latesttemp"] = [b"   27.5"]
    with patch.dict(MOCK_OWPROXY_DEVICES, mock_devices):
        setup_owproxy_mock_devices(owproxy, ["28.111111111111"])

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    _enable_uncached_reads(owproxy)

    hass_read_only_user.mock_policy({})
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            OneWireService.POLL_SIMULTANEOUS,
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )
    owproxy.return_value.write.assert_not_awaited()

    response = await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        blocking=True,
        return_response=True,
        context=Context(user_id=hass_admin_user.id),
    )
    assert response == {"powered": 1, "parasitic": 0}
    assert hass.states.get("sensor.28_111111111111_temperature").state == "27.5"


async def test_poll_simultaneous_serializes_with_inflight_entity_update(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
) -> None:
    """Test in-flight regular async_update cannot overwrite latesttemp result."""
    mock_devices = deepcopy(MOCK_OWPROXY_DEVICES)
    mock_devices["28.111111111111"][ATTR_INJECT_READS]["/latesttemp"] = [b"   29.5"]
    with patch.dict(MOCK_OWPROXY_DEVICES, mock_devices):
        setup_owproxy_mock_devices(owproxy, ["28.111111111111"])

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    regular_started = asyncio.Event()
    release_regular = asyncio.Event()
    original_read = owproxy.return_value.read.side_effect

    async def _controlled_read(path: str) -> bytes:
        if path == "/28.111111111111/temperature":
            regular_started.set()
            await release_regular.wait()
            return b"   21.0"
        if path.startswith("/uncached/"):
            return await original_read(path.removeprefix("/uncached"))
        return await original_read(path)

    owproxy.return_value.read.side_effect = _controlled_read

    regular_task = hass.async_create_task(
        async_update_entity(hass, "sensor.28_111111111111_temperature")
    )
    await regular_started.wait()

    simultaneous_task = hass.async_create_task(
        hass.services.async_call(
            DOMAIN,
            OneWireService.POLL_SIMULTANEOUS,
            blocking=True,
        )
    )
    await asyncio.sleep(0)
    release_regular.set()

    await asyncio.gather(regular_task, simultaneous_task)
    assert hass.states.get("sensor.28_111111111111_temperature").state == "29.5"
