"""Fixtures for Daikin tests."""

from collections.abc import Callable, Generator
import re
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
import urllib.parse

from pydaikin.daikin_brp069 import DaikinBRP069
import pytest
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

type ZoneDefinition = list[str | int]
type ZoneDevice = MagicMock


def _decode_zone_values(value: str) -> list[str]:
    """Decode a semicolon separated list into zone values."""
    return re.findall(r"[^;]+", urllib.parse.unquote(value))


def configure_zone_device(
    zone_device: ZoneDevice,
    *,
    zones: list[ZoneDefinition],
    target_temperature: float | None = 22,
    mode: str = "hot",
    heating_values: str | None = None,
    cooling_values: str | None = None,
) -> None:
    """Configure a mocked zone-capable Daikin device for a test."""
    zone_device.target_temperature = target_temperature
    zone_device.zones = zones
    zone_device._mode = mode

    encoded_zone_temperatures = ";".join(str(zone[2]) for zone in zones)
    zone_device.values = {
        "name": "Daikin Test",
        "model": "TESTMODEL",
        "ver": "1_0_0",
        "zone_name": ";".join(str(zone[0]) for zone in zones),
        "zone_onoff": ";".join(str(zone[1]) for zone in zones),
        "lztemp_h": (
            encoded_zone_temperatures if heating_values is None else heating_values
        ),
        "lztemp_c": (
            encoded_zone_temperatures if cooling_values is None else cooling_values
        ),
    }


@pytest.fixture
def zone_device() -> Generator[ZoneDevice]:
    """Return a mocked zone-capable Daikin device and patch its factory."""
    device = MagicMock(name="DaikinZoneDevice")
    device.mac = "001122334455"
    device.target_temperature_step = 1.0
    device.fan_rate = []
    device.swing_modes = []
    device.support_away_mode = False
    device.support_advanced_modes = False
    device.support_fan_rate = False
    device.support_swing_mode = False
    device.support_outside_temperature = False
    device.support_energy_consumption = False
    device.support_humidity = False
    device.support_compressor_frequency = False
    device.support_demand_control = False
    device.get_demand_control = MagicMock(return_value={})
    device.compressor_frequency = 0
    device.inside_temperature = 21.0
    device.outside_temperature = 13.0
    device.humidity = 40
    device.current_total_power_consumption = 0.0
    device.last_hour_cool_energy_consumption = 0.0
    device.last_hour_heat_energy_consumption = 0.0
    device.today_energy_consumption = 0.0
    device.today_total_energy_consumption = 0.0

    configure_zone_device(device, zones=[["Living", "1", 22]])

    def _represent(key: str) -> tuple[None, list[str] | str]:
        dynamic_values: dict[str, Callable[[], list[str] | str]] = {
            "lztemp_h": lambda: _decode_zone_values(device.values["lztemp_h"]),
            "lztemp_c": lambda: _decode_zone_values(device.values["lztemp_c"]),
            "mode": lambda: device._mode,
            "f_rate": lambda: "auto",
            "f_dir": lambda: "3d",
            "en_hol": lambda: "off",
            "adv": lambda: "",
            "htemp": lambda: str(device.inside_temperature),
            "otemp": lambda: str(device.outside_temperature),
        }
        return (None, dynamic_values.get(key, lambda: "")())

    async def _set(values: dict[str, Any]) -> None:
        if mode := values.get("mode"):
            device._mode = mode

    device.represent = MagicMock(side_effect=_represent)
    device.update_status = AsyncMock()
    device.set = AsyncMock(side_effect=_set)
    device.set_zone = AsyncMock()
    device.set_holiday = AsyncMock()
    device.set_advanced_mode = AsyncMock()
    device.set_streamer = AsyncMock()

    with patch(
        "homeassistant.components.daikin.DaikinFactory",
        new=AsyncMock(return_value=device),
    ):
        yield device


BRP069_HOST = "192.0.2.20"
BRP069_MAC = "aabbccddeeff"

_BRP069_CONTROL = (
    "ret=OK,pow=1,mode={mode},adv=,stemp={shown},shum=0,dt1=25.0,dt2=M,"
    "dt3=25.0,dt4={stemp},dt5={stemp},dt7=25.0,dh1=0,dh2=50,dh3=0,dh4=0,dh5=0,"
    "dh7=0,dhh=50,b_mode={mode},b_stemp={shown},b_shum=0,alert=255,f_rate=A,"
    "b_f_rate=A,dfr1=A,dfr2=A,dfr3=A,dfr4=A,dfr5=A,dfr6=A,dfr7=A,dfrh=A,"
    "f_dir=0,b_f_dir=0,dfd1=0,dfd2=0,dfd3=0,dfd4=0,dfd5=0,dfd6=0,dfd7=0,dfdh=0"
)

# What adapters report as stemp in dry and fan mode, which have no setpoint
_NO_SETPOINT_STEMP = {"2": "M", "6": "--"}


class FakeBRP069:
    """A stateful BRP069 adapter behind the aiohttp client mock.

    It answers like a real adapter: a unit without half-degree support
    rejects a half degree with PARAM NG, and an optional range is clamped
    silently, as BRP069 adapters do. In dry and fan mode it reports stemp
    as M or --, unless echo_stemp is set.
    """

    def __init__(
        self,
        *,
        half_degree: bool,
        clamp: tuple[int, int] | None = None,
    ) -> None:
        """Initialize the fake adapter."""
        self.half_degree = half_degree
        self.clamp = clamp
        self.echo_stemp = False
        self.mode = "4"
        self.stemp = "22.0"
        self.writes: list[str] = []
        self.fail_writes: Exception | None = None

    async def handle(
        self, method: str, url: URL, data: Any
    ) -> AiohttpClientMockResponse:
        """Answer one request like the adapter."""
        return AiohttpClientMockResponse(method, url, text=self._reply(url))

    def _reply(self, url: URL) -> str:
        path = url.path
        if path == "/common/basic_info":
            return (
                "ret=OK,type=aircon,reg=eu,ver=1_14_88,pow=1,err=0,"
                "name=%44%61%69%6b%69%6e,"
                f"method=home only,adp_kind=3,mac={BRP069_MAC},adp_mode=run,en_hol=0"
            )
        if path == "/aircon/get_model_info":
            return (
                "ret=OK,model=0FC1,type=N,humd=0,s_humd=0,en_frate=1,en_fdir=1,s_fdir=3"
            )
        if path == "/aircon/get_sensor_info":
            return "ret=OK,htemp=22.0,hhum=-,otemp=8.0,err=0,cmpfreq=20"
        if path == "/common/get_datetime":
            return "ret=OK,sta=1,cur=2026/11/5 10:00:00,reg=eu,dst=1,zone=0"
        if path == "/aircon/get_control_info":
            shown = self.stemp
            if not self.echo_stemp:
                shown = _NO_SETPOINT_STEMP.get(self.mode, shown)
            return _BRP069_CONTROL.format(mode=self.mode, stemp=self.stemp, shown=shown)
        if path == "/aircon/set_control_info":
            if self.fail_writes is not None:
                raise self.fail_writes
            stemp = url.query["stemp"]
            self.writes.append(stemp)
            if stemp.endswith(".5") and not self.half_degree:
                return "ret=PARAM NG"
            if self.clamp is not None:
                low, high = self.clamp
                stemp = f"{min(max(float(stemp), low), high):.1f}"
            self.mode = url.query["mode"]
            self.stemp = stemp
            return "ret=OK"
        return "ret=OK"


@pytest.fixture
def brp069_factory() -> Generator[None]:
    """Create a real pydaikin BRP069 for every config entry setup."""

    async def _factory(host: str, session: Any, **kwargs: Any) -> DaikinBRP069:
        device = DaikinBRP069(host, session=session)
        await device.init()
        return device

    with patch("homeassistant.components.daikin.DaikinFactory", side_effect=_factory):
        yield


def register_brp069(aioclient_mock: AiohttpClientMocker, fake: FakeBRP069) -> None:
    """Route all requests to the adapter's address to the fake adapter.

    HTTPS is routed too, so a BRP072C, which speaks the same protocol over
    HTTPS, can use the same fake.
    """
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        re.compile(rf"https?://{re.escape(BRP069_HOST)}/.*"), side_effect=fake.handle
    )
