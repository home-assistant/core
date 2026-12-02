"""Tests for 1-Wire domain services."""

import asyncio
from collections.abc import Generator
from copy import deepcopy
from unittest.mock import MagicMock, patch

from aio_ownet.exceptions import OWServerConnectionError, OWServerProtocolError
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.onewire.const import (
    DOMAIN,
    OPTION_ENTRY_DEVICE_OPTIONS,
    OPTION_ENTRY_SENSOR_PRECISION,
)
from homeassistant.components.onewire.services import (
    OneWireService,
    OneWireServiceArgument,
)
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import (
    CONF_HOST,
    CONF_PORT,
    STATE_UNAVAILABLE,
    CommonServiceArgument,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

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
    ("precision", "service_data", "expected_wait"),
    [
        pytest.param("temperature9", {}, 0.15, id="9bit-default"),
        pytest.param("temperature10", {}, 0.25, id="10bit-default"),
        pytest.param("temperature11", {}, 0.45, id="11bit-default"),
        pytest.param("temperature12", {}, 0.85, id="12bit-default"),
        pytest.param("temperature", {}, 0.85, id="default-precision"),
        pytest.param(
            "temperature12",
            {OneWireServiceArgument.CONVERSION_WAIT: 0.3},
            0.3,
            id="explicit-override",
        ),
    ],
)
async def test_poll_simultaneous_wait_time(
    hass: HomeAssistant,
    owproxy: MagicMock,
    sleep_delays: list[float],
    precision: str,
    service_data: dict[str, object],
    expected_wait: float,
) -> None:
    """Test conversion wait is derived from sensor precision or overridden."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_USER,
        data={CONF_HOST: "1.2.3.4", CONF_PORT: 1234},
        options={
            OPTION_ENTRY_DEVICE_OPTIONS: {
                "28.111111111111": {OPTION_ENTRY_SENSOR_PRECISION: precision}
            }
        },
    )
    entry.add_to_hass(hass)

    mock_devices = deepcopy(MOCK_OWPROXY_DEVICES)
    mock_devices["28.111111111111"][ATTR_INJECT_READS] = {
        "/type": [b"DS18B20"],
        "/power": [b"     1"],
        f"/{precision}": [b"    21.0"],
        "/latesttemp": [b"    22.0"],
    }
    with patch.dict(MOCK_OWPROXY_DEVICES, mock_devices):
        setup_owproxy_mock_devices(owproxy, ["28.111111111111"])

    await hass.config_entries.async_setup(entry.entry_id)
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
    assert "/1F.111111111111/main/28.333333333333/temperature" in reads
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

    _enable_uncached_reads(owproxy)

    await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        blocking=True,
    )

    assert hass.states.get("sensor.28_111111111111_temperature").state == expected_state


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


async def test_poll_simultaneous_power_read_error_fallback(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
    sleep_delays: list[float],
) -> None:
    """Test OWServerError when reading /power defaults sensor to parasitic."""
    mock_devices = deepcopy(MOCK_OWPROXY_DEVICES)
    mock_devices["28.111111111111"][ATTR_INJECT_READS]["/power"] = [
        OWServerProtocolError
    ]
    mock_devices["28.111111111111"][ATTR_INJECT_READS]["/temperature"] = [
        b"    26.0",
        b"    26.5",
    ]
    with patch.dict(MOCK_OWPROXY_DEVICES, mock_devices):
        setup_owproxy_mock_devices(owproxy, ["28.111111111111"])

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    response = await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        blocking=True,
        return_response=True,
    )
    assert response == {"powered": 0, "parasitic": 1}
    owproxy.return_value.write.assert_not_awaited()
    assert sleep_delays == []
    assert hass.states.get("sensor.28_111111111111_temperature").state == "26.5"


async def test_poll_simultaneous_write_failure(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
) -> None:
    """Test OWServerError during simultaneous broadcast raises translated error."""
    setup_owproxy_mock_devices(owproxy, ["28.111111111111"])
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    owproxy.return_value.write.side_effect = OWServerConnectionError
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            OneWireService.POLL_SIMULTANEOUS,
            blocking=True,
        )
    assert exc_info.value.translation_key == "write_failed"
    assert str(exc_info.value) == "Error writing to /simultaneous/temperature"


async def test_poll_simultaneous_latesttemp_error_marks_unavailable(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
) -> None:
    """Test failed latesttemp read marks only that sensor unavailable and recovers."""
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

    await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        blocking=True,
    )
    assert (
        hass.states.get("sensor.28_111111111111_temperature").state == STATE_UNAVAILABLE
    )
    assert hass.states.get("sensor.28_222222222222_temperature").state == "23.5"

    await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        blocking=True,
    )
    assert hass.states.get("sensor.28_111111111111_temperature").state == "26.75"
    assert hass.states.get("sensor.28_222222222222_temperature").state == "23.75"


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


@pytest.mark.parametrize(
    "entity_ids",
    [
        pytest.param([], id="empty-list"),
        pytest.param(["sensor.nonexistent_temperature"], id="unknown-entity"),
    ],
)
async def test_poll_simultaneous_empty_or_unknown_entity_id(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    owproxy: MagicMock,
    sleep_delays: list[float],
    entity_ids: list[str],
) -> None:
    """Test empty or unmatched entity_id does not fall back to polling all sensors."""
    setup_owproxy_mock_devices(owproxy, ["28.111111111111"])
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    response = await hass.services.async_call(
        DOMAIN,
        OneWireService.POLL_SIMULTANEOUS,
        {CommonServiceArgument.ENTITY_ID: entity_ids},
        blocking=True,
        return_response=True,
    )

    assert response == {"powered": 0, "parasitic": 0}
    owproxy.return_value.write.assert_not_awaited()
    assert sleep_delays == []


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
