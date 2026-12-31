"""Define tests for the Daikin init."""

from datetime import timedelta
from http import HTTPStatus
from typing import Any
from unittest.mock import AsyncMock, PropertyMock, patch

from aiohttp import ClientConnectionError
from aiohttp.web_exceptions import HTTPForbidden
from freezegun.api import FrozenDateTimeFactory
from pydaikin.daikin_airbase import DaikinAirBase
from pydaikin.daikin_base import Appliance
from pydaikin.daikin_brp069 import DaikinBRP069
from pydaikin.daikin_brp072c import DaikinBRP072C
from pydaikin.daikin_skyfi import DaikinSkyFi
from pydaikin.exceptions import DaikinException, DaikinUnsupportedError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from homeassistant.components.daikin import update_unique_id
from homeassistant.components.daikin.const import DOMAIN, KEY_MAC
from homeassistant.components.daikin.coordinator import DaikinConfigEntry
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_PASSWORD,
    CONF_UUID,
    STATE_UNAVAILABLE,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .test_config_flow import HOST, MAC


@pytest.fixture
def mock_daikin():
    """Mock pydaikin."""

    async def mock_daikin_factory(*args, **kwargs):
        """Mock the init function in pydaikin."""
        return Appliance

    with patch("homeassistant.components.daikin.DaikinFactory") as Appliance:
        Appliance.side_effect = mock_daikin_factory
        type(Appliance).update_status = AsyncMock()
        type(Appliance).enable_monitor_data = AsyncMock(return_value=False)
        type(Appliance).device_ip = PropertyMock(return_value=HOST)
        type(Appliance).inside_temperature = PropertyMock(return_value=22)
        type(Appliance).target_temperature = PropertyMock(return_value=22)
        type(Appliance).zones = PropertyMock(return_value=[("Zone 1", "0", 0)])
        type(Appliance).fan_rate = PropertyMock(return_value=[])
        type(Appliance).swing_modes = PropertyMock(return_value=[])
        yield Appliance


DATA = {
    "ver": "1_1_8",
    "name": "DaikinAP00000",
    "mac": MAC,
    "model": "NOTSUPPORT",
}


INVALID_DATA = {**DATA, "name": None, "mac": HOST}

SKYFI_URLS = [f"http://{HOST}:2000/ac.cgi", f"http://{HOST}:2000/zones.cgi"]
SKYFI_STATUS = (
    "opmode=0&units=.&settemp=24.0&fanspeed=3&fanflags=1&acmode=16&tonact=0"
    "&toffact=0&prog=0&time=23:36&day=6&roomtemp=23&outsidetemp=0&louvre=1"
    "&zone=0&flt=0&test=0&errdata=146&sensors=1"
)

BRP072C_MAC = "020000DA1C72"
BRP072C_REGISTER = "/common/register_terminal"
BRP072C_RESPONSES = {
    BRP072C_REGISTER: "ret=OK",
    "/common/get_datetime": (
        "ret=OK,sta=2,cur=2023/8/27 21:54:1,reg=eu,dst=1,zone=313"
    ),
    "/common/basic_info": (
        "ret=OK,type=aircon,reg=eu,dst=1,ver=1_2_54,rev=203DE8C,pow=1,err=0"
        ",location=0,name=%44%61%69%6b%69%6e,icon=3,method=home only,port=30050,id="
        ",pw=,lpw_flag=0,adp_kind=3,pv=3.20,cpv=3,cpv_minor=20,led=1,en_setzone=1"
        ",mac=020000DA1C72,adp_mode=run,en_hol=0,ssid1=network"
        ",radio1=-35,grp_name=,en_grp=0"
    ),
    "/aircon/get_sensor_info": ("ret=OK,htemp=25.0,hhum=-,otemp=21.0,err=0,cmpfreq=40"),
    "/aircon/get_model_info": (
        "ret=OK,model=0000,type=N,pv=3.20,cpv=3,cpv_minor=20,mid=NA,humd=0"
        ",s_humd=0,acled=0,land=0,elec=1,temp=1,temp_rng=0,m_dtct=1,ac_dst=--"
        ",disp_dry=0,dmnd=1,en_scdltmr=1,en_frate=1,en_fdir=1,s_fdir=3"
        ",en_rtemp_a=0,en_spmode=7,en_ipw_sep=1,en_mompow=0,hmlmt_l=10.0"
    ),
    "/aircon/get_control_info": (
        "ret=OK,pow=1,mode=2,adv=,stemp=M,shum=50,dt1=25.0,dt2=M,dt3=25.0"
        ",dt4=25.0,dt5=25.0,dt7=25.0,dh1=AUTO,dh2=50,dh3=0,dh4=0,dh5=0,dh7=AUTO"
        ",dhh=50,b_mode=2,b_stemp=M,b_shum=50,alert=255,f_rate=A,f_dir=0"
        ",b_f_rate=5,b_f_dir=0,dfr1=5,dfr2=5,dfr3=A,dfr4=5,dfr5=5,dfr6=3,dfr7=5"
        ",dfrh=5,dfd1=0,dfd2=0,dfd3=2,dfd4=0,dfd5=0,dfd6=2,dfd7=0,dfdh=0"
        ",dmnd_run=0,en_demand=0"
    ),
    "/aircon/get_day_power_ex": (
        "ret=OK,curr_day_heat=0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0"
        ",prev_1day_heat=0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0"
        ",curr_day_cool=0/0/0/0/0/0/0/0/0/0/1/0/0/0/0/0/0/0/0/0/0/0/0/0"
        ",prev_1day_cool=0/1/0/1/0/1/0/1/0/2/3/2/3/1/0/0/0/0/5/1/0/1/1/0"
    ),
    "/aircon/get_week_power": (
        # The adapter names the field this way
        "ret=OK,today_runtime=38,datas=5700/4000/6100/3900/2200/3400/400"  # codespell:ignore datas
    ),
    "/aircon/get_year_power": (
        "ret=OK,previous_year=7/0/1/0/1/21/57/24/2/0/0/2,this_year=4/0/0/0/1/18/40/53"
    ),
}


async def test_duplicate_removal(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    mock_daikin,
) -> None:
    """Test duplicate device removal."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=HOST,
        title=None,
        data={CONF_HOST: HOST, KEY_MAC: HOST},
    )
    config_entry.add_to_hass(hass)

    type(mock_daikin).mac = PropertyMock(return_value=HOST)
    type(mock_daikin).values = PropertyMock(return_value=INVALID_DATA)

    with patch(
        "homeassistant.components.daikin.async_migrate_unique_id", return_value=None
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

        assert config_entry.unique_id != MAC

        type(mock_daikin).mac = PropertyMock(return_value=MAC)
        type(mock_daikin).values = PropertyMock(return_value=DATA)

        assert await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done()

        assert (
            device_registry.async_get_device_by_connection(
                (KEY_MAC, MAC), config_entry.entry_id
            ).name
            == "DaikinAP00000"
        )

        assert (
            device_registry.async_get_device_by_connection(
                (KEY_MAC, HOST), config_entry.entry_id
            ).name
            is None
        )

        assert entity_registry.async_get("climate.daikin_127_0_0_1").unique_id == HOST
        assert entity_registry.async_get("switch.zone_1").unique_id.startswith(HOST)

        assert entity_registry.async_get("climate.daikinap00000").unique_id == MAC
        assert entity_registry.async_get(
            "switch.daikinap00000_zone_1"
        ).unique_id.startswith(MAC)

    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        device_registry.async_get_device_by_connection(
            (KEY_MAC, MAC), config_entry.entry_id
        ).name
        == "DaikinAP00000"
    )

    assert entity_registry.async_get("climate.daikinap00000") is None
    assert entity_registry.async_get("switch.daikinap00000_zone_1") is None

    assert entity_registry.async_get("climate.daikin_127_0_0_1").unique_id == MAC
    assert entity_registry.async_get("switch.zone_1").unique_id.startswith(MAC)


async def test_unique_id_migrate(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    mock_daikin,
) -> None:
    """Test unique id migration."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=HOST,
        title=None,
        data={CONF_HOST: HOST, KEY_MAC: HOST},
    )
    config_entry.add_to_hass(hass)

    type(mock_daikin).mac = PropertyMock(return_value=HOST)
    type(mock_daikin).values = PropertyMock(return_value=INVALID_DATA)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.unique_id == HOST

    assert (
        device_registry.async_get_device_by_connection(
            (KEY_MAC, HOST), config_entry.entry_id
        ).name
        is None
    )

    entity = entity_registry.async_get("climate.daikin_127_0_0_1")
    assert entity.unique_id == HOST
    assert update_unique_id(entity, MAC) is not None

    assert entity_registry.async_get("switch.zone_1").unique_id.startswith(HOST)

    type(mock_daikin).mac = PropertyMock(return_value=MAC)
    type(mock_daikin).values = PropertyMock(return_value=DATA)

    assert config_entry.unique_id != MAC

    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.unique_id == MAC

    assert (
        device_registry.async_get_device_by_connection(
            (KEY_MAC, MAC), config_entry.entry_id
        ).name
        == "DaikinAP00000"
    )

    entity = entity_registry.async_get("climate.daikin_127_0_0_1")
    assert entity.unique_id == MAC
    assert update_unique_id(entity, MAC) is None

    assert entity_registry.async_get("switch.zone_1").unique_id.startswith(MAC)


async def test_client_update_connection_error(
    hass: HomeAssistant, mock_daikin, freezer: FrozenDateTimeFactory
) -> None:
    """Test client connection error on update."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MAC,
        data={CONF_HOST: HOST, KEY_MAC: MAC},
    )
    config_entry.add_to_hass(hass)

    type(mock_daikin).mac = PropertyMock(return_value=MAC)
    type(mock_daikin).values = PropertyMock(return_value=DATA)

    await hass.config_entries.async_setup(config_entry.entry_id)

    assert hass.states.get("climate.daikinap00000").state != STATE_UNAVAILABLE

    type(mock_daikin).update_status.side_effect = ClientConnectionError

    freezer.tick(timedelta(seconds=120))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("climate.daikinap00000").state == STATE_UNAVAILABLE

    assert mock_daikin.update_status.call_count == 2


async def test_client_connection_error(hass: HomeAssistant, mock_daikin) -> None:
    """Test client connection error on setup."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MAC,
        data={CONF_HOST: HOST, KEY_MAC: MAC},
    )
    config_entry.add_to_hass(hass)

    mock_daikin.side_effect = ClientConnectionError
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert config_entry.error_reason_translation_key == "cannot_connect"
    assert config_entry.error_reason_translation_placeholders == {"host": HOST}


async def test_timeout_error(hass: HomeAssistant, mock_daikin) -> None:
    """Test timeout error on setup."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MAC,
        data={CONF_HOST: HOST, KEY_MAC: MAC},
    )
    config_entry.add_to_hass(hass)

    mock_daikin.side_effect = TimeoutError
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert config_entry.error_reason_translation_key == "cannot_connect"
    assert config_entry.error_reason_translation_placeholders == {"host": HOST}


async def test_daikin_exception_retries(hass: HomeAssistant, mock_daikin) -> None:
    """Test that a DaikinException during setup triggers SETUP_RETRY.

    A DaikinException (e.g. "Empty values." from DaikinAirBase.init when the
    device HTTP endpoint returns an empty response) is a transient condition —
    the device is not yet ready, not a permanent configuration problem — so the
    entry must land in SETUP_RETRY rather than SETUP_ERROR.
    """
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MAC,
        data={CONF_HOST: HOST, KEY_MAC: MAC},
    )
    config_entry.add_to_hass(hass)

    mock_daikin.side_effect = DaikinException("Empty values.")
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert config_entry.error_reason_translation_key == "not_ready"
    assert config_entry.error_reason_translation_placeholders == {"host": HOST}


async def test_daikin_unsupported_error(hass: HomeAssistant, mock_daikin) -> None:
    """Test that a DaikinUnsupportedError during setup fails permanently."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MAC,
        data={CONF_HOST: HOST, KEY_MAC: MAC},
    )
    config_entry.add_to_hass(hass)

    mock_daikin.side_effect = DaikinUnsupportedError("not supported")
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert config_entry.error_reason_translation_key == "unsupported_device"


@pytest.mark.parametrize(
    ("credentials", "reauth"),
    [
        ({CONF_API_KEY: "key", CONF_UUID: "uuid"}, True),
        ({CONF_PASSWORD: "password"}, True),
        ({}, False),
    ],
    ids=["api_key", "password", "no_credentials"],
)
async def test_forbidden_starts_reauth(
    hass: HomeAssistant, mock_daikin, credentials: dict[str, str], reauth: bool
) -> None:
    """Test rejected credentials on setup start a reauth flow."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MAC,
        data={CONF_HOST: HOST, KEY_MAC: MAC, **credentials},
    )
    config_entry.add_to_hass(hass)

    mock_daikin.side_effect = HTTPForbidden
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = list(config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
    assert len(flows) == (1 if reauth else 0)
    if reauth:
        assert config_entry.error_reason_translation_key == "invalid_auth"
        assert config_entry.error_reason_translation_placeholders == {"host": HOST}


async def test_reauth_reloads_failed_entry(hass: HomeAssistant, mock_daikin) -> None:
    """Test a successful reauth loads the entry that failed to set up."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MAC,
        data={CONF_HOST: HOST, KEY_MAC: MAC, CONF_API_KEY: "old", CONF_UUID: "uuid"},
    )
    config_entry.add_to_hass(hass)
    type(mock_daikin).mac = PropertyMock(return_value=MAC)
    type(mock_daikin).values = PropertyMock(return_value=DATA)
    # The flow only accepts the adapter type that checks the key
    mock_daikin.__class__ = DaikinBRP072C

    async def mock_daikin_factory(*args, **kwargs):
        """Reject every key but the new one."""
        if kwargs["key"] != "new":
            raise HTTPForbidden
        return mock_daikin

    mock_daikin.side_effect = mock_daikin_factory
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = list(config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
    assert len(flows) == 1

    with patch(
        "homeassistant.components.daikin.config_flow.DaikinFactory", mock_daikin
    ):
        result = await hass.config_entries.flow.async_configure(
            flows[0]["flow_id"], user_input={CONF_API_KEY: "new"}
        )
        await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.data[CONF_API_KEY] == "new"
    assert config_entry.data[CONF_UUID] == "uuid"
    # Failed setup, validation in the flow, setup after the reload
    assert mock_daikin.call_count == 3


@pytest.mark.parametrize(
    ("adapter", "credentials"),
    [
        (DaikinBRP072C, {CONF_API_KEY: "old", CONF_UUID: "uuid"}),
        (DaikinSkyFi, {CONF_PASSWORD: "old"}),
    ],
    ids=["api_key", "password"],
)
async def test_forbidden_first_refresh_starts_reauth(
    hass: HomeAssistant,
    mock_daikin,
    adapter: type[Appliance],
    credentials: dict[str, str],
) -> None:
    """Test credentials rejected by the first refresh start a reauth flow."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MAC,
        data={CONF_HOST: HOST, KEY_MAC: MAC, **credentials},
    )
    config_entry.add_to_hass(hass)
    type(mock_daikin).mac = PropertyMock(return_value=MAC)
    type(mock_daikin).values = PropertyMock(return_value=DATA)
    mock_daikin.__class__ = adapter
    # The factory connects, the first update is rejected
    type(mock_daikin).update_status.side_effect = HTTPForbidden

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert config_entry.error_reason_translation_key == "invalid_auth"
    assert config_entry.error_reason_translation_placeholders == {"host": HOST}
    flows = list(config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
    assert len(flows) == 1


@pytest.mark.parametrize(
    ("adapter", "credentials", "field"),
    [
        (DaikinBRP072C, {CONF_API_KEY: "old", CONF_UUID: "uuid"}, CONF_API_KEY),
        (DaikinSkyFi, {CONF_PASSWORD: "old"}, CONF_PASSWORD),
    ],
    ids=["api_key", "password"],
)
async def test_forbidden_update_starts_reauth(
    hass: HomeAssistant,
    mock_daikin,
    freezer: FrozenDateTimeFactory,
    adapter: type[Appliance],
    credentials: dict[str, str],
    field: str,
) -> None:
    """Test credentials rejected while running start a reauth that reloads."""
    config_entry: DaikinConfigEntry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MAC,
        data={CONF_HOST: HOST, KEY_MAC: MAC, **credentials},
    )
    config_entry.add_to_hass(hass)
    type(mock_daikin).mac = PropertyMock(return_value=MAC)
    type(mock_daikin).values = PropertyMock(return_value=DATA)
    # The flow only accepts the adapter type that checks the credential
    mock_daikin.__class__ = adapter

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("climate.daikinap00000").state != STATE_UNAVAILABLE

    type(mock_daikin).update_status.side_effect = HTTPForbidden

    freezer.tick(timedelta(seconds=120))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("climate.daikinap00000").state == STATE_UNAVAILABLE
    assert config_entry.state is ConfigEntryState.LOADED
    error = config_entry.runtime_data.last_exception
    assert isinstance(error, ConfigEntryAuthFailed)
    assert error.translation_domain == DOMAIN
    assert error.translation_key == "invalid_auth"
    assert error.translation_placeholders == {"host": HOST}

    flows = list(config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
    assert len(flows) == 1

    type(mock_daikin).update_status.side_effect = None
    with patch(
        "homeassistant.components.daikin.config_flow.DaikinFactory", mock_daikin
    ):
        result = await hass.config_entries.flow.async_configure(
            flows[0]["flow_id"], user_input={field: "new"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.unique_id == MAC
    assert config_entry.data == {
        CONF_HOST: HOST,
        KEY_MAC: MAC,
        CONF_UUID: None,
        **credentials,
        field: "new",
    }
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("climate.daikinap00000").state != STATE_UNAVAILABLE
    assert not list(config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


@pytest.mark.parametrize(
    ("adapter", "credentials"),
    [
        (DaikinBRP069, {}),
        # The library found an adapter type that does not use the stored API key
        (DaikinBRP069, {CONF_API_KEY: "key", CONF_UUID: "uuid"}),
        (DaikinAirBase, {CONF_API_KEY: "key", CONF_UUID: "uuid"}),
        (DaikinBRP069, {CONF_PASSWORD: "password"}),
        (DaikinBRP072C, {CONF_PASSWORD: "password"}),
        (DaikinSkyFi, {CONF_API_KEY: "key", CONF_UUID: "uuid"}),
    ],
    ids=[
        "no_credentials",
        "api_key_brp069",
        "api_key_airbase",
        "password_brp069",
        "password_brp072c",
        "api_key_skyfi",
    ],
)
async def test_forbidden_update_without_reauth(
    hass: HomeAssistant,
    mock_daikin,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    adapter: type[Appliance],
    credentials: dict[str, str],
) -> None:
    """Test a refused update of an adapter that uses no credential starts no reauth."""
    config_entry: DaikinConfigEntry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MAC,
        data={CONF_HOST: HOST, KEY_MAC: MAC, **credentials},
    )
    config_entry.add_to_hass(hass)
    type(mock_daikin).mac = PropertyMock(return_value=MAC)
    type(mock_daikin).values = PropertyMock(return_value=DATA)
    mock_daikin.__class__ = adapter

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    type(mock_daikin).update_status.side_effect = HTTPForbidden

    freezer.tick(timedelta(seconds=120))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("climate.daikinap00000").state == STATE_UNAVAILABLE
    assert config_entry.state is ConfigEntryState.LOADED
    assert isinstance(config_entry.runtime_data.last_exception, HTTPForbidden)
    assert "Unexpected error fetching DaikinAP00000 data" in caplog.text
    assert not list(config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))

    # The adapter is still polled and recovers on its own
    type(mock_daikin).update_status.side_effect = None

    freezer.tick(timedelta(seconds=120))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("climate.daikinap00000").state != STATE_UNAVAILABLE


# The library pauses between the requests, which never ends with a frozen clock
@patch("pydaikin.daikin_skyfi.sleep", AsyncMock())
async def test_forbidden_update_from_library(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the library reports a password rejected while running as expected."""
    config_entry: DaikinConfigEntry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=HOST,
        data={CONF_HOST: HOST, KEY_MAC: HOST, CONF_PASSWORD: "old"},
    )
    config_entry.add_to_hass(hass)
    for url in SKYFI_URLS:
        aioclient_mock.get(url, params={"pass": "old"}, text=SKYFI_STATUS)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    coordinator = config_entry.runtime_data
    assert isinstance(coordinator.device, DaikinSkyFi)
    entity_id = entity_registry.async_get_entity_id(Platform.CLIMATE, DOMAIN, HOST)
    assert entity_id is not None
    assert hass.states.get(entity_id).state != STATE_UNAVAILABLE

    # The password of the adapter was changed
    aioclient_mock.clear_requests()
    for url in SKYFI_URLS:
        aioclient_mock.get(url, params={"pass": "new"}, text=SKYFI_STATUS)
        aioclient_mock.get(url, status=403)

    freezer.tick(timedelta(seconds=120))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert config_entry.state is ConfigEntryState.LOADED
    error = config_entry.runtime_data.last_exception
    assert isinstance(error, ConfigEntryAuthFailed)
    # The library raises the rejection itself, not a group of exceptions
    assert isinstance(error.__cause__, HTTPForbidden)
    flows = list(config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
    assert len(flows) == 1

    result = await hass.config_entries.flow.async_configure(
        flows[0]["flow_id"], user_input={CONF_PASSWORD: "new"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.unique_id == HOST
    assert config_entry.data[CONF_PASSWORD] == "new"
    assert config_entry.state is ConfigEntryState.LOADED
    # The entry was reloaded
    assert config_entry.runtime_data is not coordinator
    assert config_entry.runtime_data.device is not coordinator.device
    assert hass.states.get(entity_id).state != STATE_UNAVAILABLE


async def test_forbidden_update_from_library_brp072c(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the library reports a registration rejected while running as expected."""
    config_entry: DaikinConfigEntry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BRP072C_MAC,
        data={
            CONF_HOST: HOST,
            KEY_MAC: BRP072C_MAC,
            CONF_API_KEY: "old",
            CONF_UUID: "uuid",
        },
    )
    config_entry.add_to_hass(hass)
    accepted_key = "old"
    registered = False

    async def respond(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        """Answer only while the terminal is registered."""
        return AiohttpClientMockResponse(
            method,
            url,
            status=HTTPStatus.OK if registered else HTTPStatus.FORBIDDEN,
            text=BRP072C_RESPONSES[url.path],
        )

    async def register(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        """Register the terminal if the key is the accepted one."""
        nonlocal registered
        registered = url.query["key"] == accepted_key
        return await respond(method, url, data)

    aioclient_mock.get(f"https://{HOST}{BRP072C_REGISTER}", side_effect=register)
    for path in BRP072C_RESPONSES.keys() - {BRP072C_REGISTER}:
        aioclient_mock.get(f"https://{HOST}{path}", side_effect=respond)
    # Optional data this adapter does not have
    for path in ("/aircon/get_monitordata", "/aircon/get_demand_control"):
        aioclient_mock.get(f"https://{HOST}{path}", status=HTTPStatus.NOT_FOUND)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    coordinator = config_entry.runtime_data
    assert isinstance(coordinator.device, DaikinBRP072C)

    freezer.tick(timedelta(seconds=120))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("climate.daikin").state != STATE_UNAVAILABLE

    # The adapter got a new key and no longer knows the terminal
    accepted_key = "new"
    registered = False

    freezer.tick(timedelta(seconds=120))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("climate.daikin").state == STATE_UNAVAILABLE
    assert config_entry.state is ConfigEntryState.LOADED
    error = config_entry.runtime_data.last_exception
    assert isinstance(error, ConfigEntryAuthFailed)
    assert isinstance(error.__cause__, HTTPForbidden)
    flows = list(config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
    assert len(flows) == 1

    result = await hass.config_entries.flow.async_configure(
        flows[0]["flow_id"], user_input={CONF_API_KEY: "new"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.unique_id == BRP072C_MAC
    assert config_entry.data[CONF_API_KEY] == "new"
    assert config_entry.data[CONF_UUID] == "uuid"
    assert config_entry.state is ConfigEntryState.LOADED
    # The entry was reloaded
    assert config_entry.runtime_data is not coordinator
    assert config_entry.runtime_data.device is not coordinator.device
    assert hass.states.get("climate.daikin").state != STATE_UNAVAILABLE
    # Setup, validation in the flow and setup after the reload registered the
    # same terminal
    assert [
        (url.query["key"], headers)
        for _, url, _, headers in aioclient_mock.mock_calls
        if url.path == BRP072C_REGISTER
    ] == [
        ("old", {"X-Daikin-uuid": "uuid"}),
        ("new", {"X-Daikin-uuid": "uuid"}),
        ("new", {"X-Daikin-uuid": "uuid"}),
    ]
