"""Test Enphase Envoy runtime."""

import asyncio
from datetime import timedelta
import logging
from random import randint
from typing import Any
from unittest.mock import DEFAULT, AsyncMock, MagicMock, PropertyMock, call, patch

from freezegun.api import FrozenDateTimeFactory
from pyenphase import (
    Envoy,
    EnvoyAuthenticationError,
    EnvoyClientClosedError,
    EnvoyError,
    EnvoyTokenAuth,
)
from pyenphase.auth import EnvoyLegacyAuth
from pyenphase.const import EnvoyOptions
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)
from pytest_homeassistant.typing import WebSocketGenerator
import respx

from homeassistant.components.enphase_envoy import DOMAIN
from homeassistant.components.enphase_envoy.const import (
    CONF_NO_SOLAR,
    OPERATIONAL_RETRY_TIMEOUT,
    OPTION_DIAGNOSTICS_INCLUDE_FIXTURES,
    OPTION_DISABLE_KEEP_ALIVE,
    SETUP_RETRY_TIMEOUT,
    Platform,
)
from homeassistant.components.enphase_envoy.coordinator import (
    FIRMWARE_REFRESH_INTERVAL,
    MAC_VERIFICATION_DELAY,
    SCAN_INTERVAL,
    TOKEN_REPAIR_ID,
)
from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_USERNAME,
    STATE_UNAVAILABLE,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.update_coordinator import REQUEST_REFRESH_DEFAULT_COOLDOWN
from homeassistant.setup import async_setup_component

from . import envoy_token, setup_integration

GENERATOR_EXERCISE_DAY_ENTITY = "select.generator_1234_exercise_day"
GENERATOR_EXERCISE_DURATION_ENTITY = "number.generator_1234_exercise_duration"


async def test_with_pre_v7_firmware(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
) -> None:
    """Test enphase_envoy coordinator with pre V7 firmware."""
    mock_envoy.firmware = "5.1.1"
    mock_envoy.auth = EnvoyLegacyAuth(
        "127.0.0.1", username="test-username", password="test-password"
    )
    await setup_integration(hass, config_entry)

    assert (entity_state := hass.states.get("sensor.inverter_1"))
    assert entity_state.state == "116"


async def test_token_in_config_file(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
) -> None:
    """Test coordinator with token provided from config."""
    token = envoy_token()
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="45a36e55aaddb2007c5f6602e0c38e72",
        title="Envoy 1234",
        unique_id="1234",
        data={
            CONF_HOST: "1.1.1.1",
            CONF_NAME: "Envoy 1234",
            CONF_USERNAME: "test-username",
            CONF_PASSWORD: "test-password",
            CONF_TOKEN: token,
        },
    )
    mock_envoy.auth = EnvoyTokenAuth("127.0.0.1", token=token, envoy_serial="1234")
    await setup_integration(hass, entry)

    assert (entity_state := hass.states.get("sensor.inverter_1"))
    assert entity_state.state == "116"


@respx.mock
async def test_expired_token_in_config(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
) -> None:
    """Test coordinator with expired token provided from config."""
    current_token = envoy_token(-1)

    # mock envoy with expired token in config
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="45a36e55aaddb2007c5f6602e0c38e72",
        title="Envoy 1234",
        unique_id="1234",
        data={
            CONF_HOST: "1.1.1.1",
            CONF_NAME: "Envoy 1234",
            CONF_USERNAME: "test-username",
            CONF_PASSWORD: "test-password",
            CONF_TOKEN: current_token,
        },
    )
    # Make sure to mock pyenphase.auth.EnvoyTokenAuth._obtain_token
    # when specifying username and password in EnvoyTokenauth
    mock_envoy.auth = EnvoyTokenAuth(
        "127.0.0.1",
        token=current_token,
        envoy_serial="1234",
        cloud_username="test_username",
        cloud_password="test_password",
    )
    await setup_integration(hass, entry)

    assert (entity_state := hass.states.get("sensor.inverter_1"))
    assert entity_state.state == "116"


@pytest.mark.parametrize(
    ("config_entry"),
    [("manual")],
    indirect=True,
)
@respx.mock
async def test_not_expired_token_with_manual_token(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test coordinator with 365 day token in config and manual token option on."""
    mock_envoy.auth = EnvoyTokenAuth(
        "127.0.0.1",
        token=config_entry.data[CONF_TOKEN],
        envoy_serial="1234",
    )

    await setup_integration(hass, config_entry)

    assert (
        "Envoy 1234: 365 days remaining on token, fresh=True, manual token mode=True"
        in caplog.text
    )
    assert (entity_state := hass.states.get("sensor.inverter_1"))
    assert entity_state.state == "116"


@pytest.mark.parametrize(
    ("config_entry"),
    [["manual", 25]],  # expires in 25 days
    indirect=True,
)
@respx.mock
async def test_almost_expired_token_with_manual_token(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test coordinator with token within warning time in config and manual token option on."""
    events = async_capture_events(hass, ir.EVENT_REPAIRS_ISSUE_REGISTRY_UPDATED)

    # Make sure to mock pyenphase.auth.EnvoyTokenAuth._obtain_token
    # when specifying username and password in EnvoyTokenauth
    mock_envoy.auth = EnvoyTokenAuth(
        "127.0.0.1",
        token=config_entry.data[CONF_TOKEN],
        envoy_serial="1234",
    )
    await setup_integration(
        hass,
        config_entry,
    )
    assert (
        "Envoy 1234: 25 days remaining on token, fresh=False, manual token mode=True"
        in caplog.text
    )

    # verify repair was issued
    issue_id = f"{TOKEN_REPAIR_ID}_{config_entry.entry_id}"
    assert len(events) == 1
    assert events[0].data == {
        "action": "create",
        "domain": DOMAIN,
        "issue_id": issue_id,
    }
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.config_entry_id == config_entry.entry_id

    assert (entity_state := hass.states.get("sensor.inverter_1"))
    assert entity_state.state == "116"

    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.parametrize(
    ("config_entry", "expected_issue"),
    [
        pytest.param(["manual", 25], True, id="token_expiring"),
        pytest.param(["manual", 365], False, id="token_fresh"),
        # The entry switched from manual to automatic token entry
        pytest.param(["auto", 365], False, id="automatic_token"),
    ],
    indirect=["config_entry"],
)
async def test_legacy_token_repair_issue_removed(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    expected_issue: bool,
) -> None:
    """Test stale token repair issues are removed, including those keyed by serial."""
    for issue_id in (
        f"{TOKEN_REPAIR_ID}_1234",
        f"{TOKEN_REPAIR_ID}_{config_entry.entry_id}",
    ):
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="token_expiry",
            translation_placeholders={"token_lifetime": "25", "name": "Envoy 1234"},
        )
    mock_envoy.auth = EnvoyTokenAuth(
        "127.0.0.1",
        token=config_entry.data[CONF_TOKEN],
        envoy_serial="1234",
    )
    await setup_integration(hass, config_entry)

    assert issue_registry.async_get_issue(DOMAIN, f"{TOKEN_REPAIR_ID}_1234") is None
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"{TOKEN_REPAIR_ID}_{config_entry.entry_id}"
        )
        is not None
    ) is expected_issue


@pytest.mark.parametrize(
    ("config_entry"),
    [["manual", -1]],  # expired yesterday
    indirect=True,
)
@respx.mock
async def test_expired_token_with_manual_token(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test coordinator with expired token in config and manual token option on."""

    # manual token mode has no option to use username/pw to refresh token
    mock_envoy.authenticate.side_effect = EnvoyAuthenticationError(
        "fail authentication"
    )
    # setup should fail with expired token
    await setup_integration(
        hass, config_entry, expected_state=ConfigEntryState.SETUP_ERROR
    )


async def test_coordinator_update_error(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test coordinator update error handling."""
    await setup_integration(hass, config_entry)

    assert (entity_state := hass.states.get("sensor.inverter_1"))
    original_state = entity_state

    # force HA to detect changed data by changing raw
    mock_envoy.data.raw = {"I": "am changed 1"}
    mock_envoy.update.side_effect = EnvoyError

    # Move time to next update
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (entity_state := hass.states.get("sensor.inverter_1"))
    assert entity_state.state == STATE_UNAVAILABLE

    mock_envoy.reset_mock(return_value=True, side_effect=True)

    mock_envoy.data.raw = {"I": "am changed 2"}

    # Move time to next update
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (entity_state := hass.states.get("sensor.inverter_1"))
    assert entity_state.state == original_state.state


async def test_coordinator_update_authentication_error(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test enphase_envoy coordinator update authentication error handling."""
    with patch("homeassistant.components.enphase_envoy.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, config_entry)

    # force HA to detect changed data by changing raw
    mock_envoy.data.raw = {"I": "am changed 1"}
    mock_envoy.update.side_effect = EnvoyAuthenticationError("This must fail")

    # Move time to next update
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (entity_state := hass.states.get("sensor.inverter_1"))
    assert entity_state.state == STATE_UNAVAILABLE


async def test_coordinator_token_refresh_error(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
) -> None:
    """Test coordinator with expired token and failure to refresh."""
    token = envoy_token(-1)
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="45a36e55aaddb2007c5f6602e0c38e72",
        title="Envoy 1234",
        unique_id="1234",
        data={
            CONF_HOST: "1.1.1.1",
            CONF_NAME: "Envoy 1234",
            CONF_USERNAME: "test-username",
            CONF_PASSWORD: "test-password",
            CONF_TOKEN: token,
        },
    )
    # override fresh token in conftest mock_envoy.auth
    mock_envoy.auth = EnvoyTokenAuth("127.0.0.1", token=token, envoy_serial="1234")
    # force token refresh to fail.
    with patch(
        "pyenphase.auth.EnvoyTokenAuth._obtain_token",
        side_effect=EnvoyError,
    ):
        await setup_integration(hass, entry)

    assert (entity_state := hass.states.get("sensor.inverter_1"))
    assert entity_state.state == "116"


@respx.mock
async def test_coordinator_first_update_auth_error(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
) -> None:
    """Test coordinator update error handling."""
    current_token = envoy_token()
    # mock envoy with expired token in config
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="45a36e55aaddb2007c5f6602e0c38e72",
        title="Envoy 1234",
        unique_id="1234",
        data={
            CONF_HOST: "1.1.1.1",
            CONF_NAME: "Envoy 1234",
            CONF_USERNAME: "test-username",
            CONF_PASSWORD: "test-password",
            CONF_TOKEN: current_token,
        },
    )
    mock_envoy.auth = EnvoyTokenAuth(
        "127.0.0.1",
        token=current_token,
        envoy_serial="1234",
        cloud_username="test_username",
        cloud_password="test_password",
    )
    mock_envoy.authenticate.side_effect = EnvoyAuthenticationError("Failing test")
    await setup_integration(hass, entry, ConfigEntryState.SETUP_ERROR)


async def test_config_no_unique_id(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
) -> None:
    """Test enphase_envoy init if config entry has no unique id."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="45a36e55aaddb2007c5f6602e0c38e72",
        title="Envoy 1234",
        unique_id=None,
        data={
            CONF_HOST: "1.1.1.1",
            CONF_NAME: "Envoy 1234",
            CONF_USERNAME: "test-username",
            CONF_PASSWORD: "test-password",
        },
    )
    await setup_integration(hass, entry)
    assert entry.unique_id == mock_envoy.serial_number


async def test_config_different_unique_id(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
) -> None:
    """Test enphase_envoy init if config entry has different unique id."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="45a36e55aaddb2007c5f6602e0c38e72",
        title="Envoy 1234",
        unique_id="4321",
        data={
            CONF_HOST: "1.1.1.1",
            CONF_NAME: "Envoy 1234",
            CONF_USERNAME: "test-username",
            CONF_PASSWORD: "test-password",
        },
    )
    await setup_integration(hass, entry, expected_state=ConfigEntryState.SETUP_RETRY)


@pytest.mark.parametrize(
    ("mock_envoy"),
    [
        "envoy_metered_batt_relay",
    ],
    indirect=["mock_envoy"],
)
async def test_remove_config_entry_device(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removing enphase_envoy config entry device."""
    assert await async_setup_component(hass, "config", {})
    await setup_integration(hass, config_entry)

    # use client to send remove_device command
    hass_client = await hass_ws_client(hass)

    # add device that will pass remove test
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, "delete_this_device")},
    )
    response = await hass_client.remove_device(device_entry.id)
    assert response["success"]

    # inverters are not allowed to be removed
    entity = entity_registry.entities["sensor.inverter_1"]
    device_entry = device_registry.async_get(entity.device_id)
    response = await hass_client.remove_device(device_entry.id)
    assert not response["success"]

    # envoy itself is not allowed to be removed
    entity = entity_registry.entities["sensor.envoy_1234_current_power_production"]
    device_entry = device_registry.async_get(entity.device_id)
    response = await hass_client.remove_device(device_entry.id)
    assert not response["success"]

    # encharge can not be removed
    entity = entity_registry.entities["sensor.encharge_123456_power"]
    device_entry = device_registry.async_get(entity.device_id)
    response = await hass_client.remove_device(device_entry.id)
    assert not response["success"]

    # enpower can not be removed
    entity = entity_registry.entities["sensor.enpower_654321_temperature"]
    device_entry = device_registry.async_get(entity.device_id)
    response = await hass_client.remove_device(device_entry.id)
    assert not response["success"]

    # relays can be removed
    entity = entity_registry.entities["switch.nc1_fixture"]
    device_entry = device_registry.async_get(entity.device_id)
    response = await hass_client.remove_device(device_entry.id)
    assert response["success"]


@pytest.mark.parametrize(
    ("mock_envoy"),
    [
        "envoy_metered_batt_relay",
    ],
    indirect=["mock_envoy"],
)
@pytest.mark.usefixtures("mock_envoy")
async def test_dry_contact_relay_via_device(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the via_device chain relay -> Enpower -> Envoy is set up correctly."""
    await setup_integration(hass, config_entry)

    envoy_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "1234"), config_entry.entry_id
    )
    assert envoy_device is not None
    enpower_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "654321"), config_entry.entry_id
    )
    assert enpower_device is not None
    relay_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "NC1"), config_entry.entry_id
    )
    assert relay_device is not None

    assert enpower_device.via_device_id == envoy_device.id
    assert relay_device.via_device_id == enpower_device.id


@pytest.mark.parametrize(
    (
        "mock_envoy",
        "has_generator",
        "remove_config",
        "remove_schedule",
        "remove_mode",
    ),
    [
        ("envoy_metered_batt_relay", True, False, False, False),
        ("envoy_metered_batt_relay", True, True, False, False),
        ("envoy_metered_batt_relay", True, False, True, False),
        ("envoy_metered_batt_relay", True, False, False, True),
        ("envoy_metered_batt_relay", True, True, True, True),
        ("envoy", False, False, False, False),
    ],
    indirect=["mock_envoy"],
    ids=[
        "generator",
        "generator_no_config",
        "generator_no_schedule",
        "generator_no_mode",
        "generator_only",
        "no_generator",
    ],
)
async def test_generator_device(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    has_generator: bool,
    remove_config: bool,
    remove_schedule: bool,
    remove_mode: bool,
) -> None:
    """Test the standby generator device is created and can not be removed."""
    if remove_config:
        mock_envoy.data.generator_config = None
    if remove_schedule:
        mock_envoy.data.generator_schedule = None
    if remove_mode:
        mock_envoy.data.generator_mode = None
    assert await async_setup_component(hass, "config", {})
    await setup_integration(hass, config_entry)

    envoy_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "1234"), config_entry.entry_id
    )
    assert envoy_device is not None
    generator_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "1234_generator"), config_entry.entry_id
    )
    if has_generator:
        assert generator_device is not None
        assert generator_device.via_device_id == envoy_device.id
        assert generator_device.manufacturer == (None if remove_config else "Generac")
    else:
        assert generator_device is None

    if has_generator:
        hass_client = await hass_ws_client(hass)
        response = await hass_client.remove_device(generator_device.id)
        assert not response["success"]


@pytest.mark.parametrize("mock_envoy", ["envoy_acb_batt"], indirect=["mock_envoy"])
async def test_remove_config_entry_device_acb(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removing ACB devices is blocked while they are in the inventory."""
    assert await async_setup_component(hass, "config", {})
    await setup_integration(hass, config_entry)

    hass_client = await hass_ws_client(hass)

    # the ACB aggregate device can not be removed
    entity = entity_registry.entities["sensor.acb_1234_power"]
    device_entry = device_registry.async_get(entity.device_id)
    response = await hass_client.remove_device(device_entry.id)
    assert not response["success"]

    # an individual AC Battery device can not be removed
    entity = entity_registry.entities["sensor.ac_battery_121000000001_state_of_charge"]
    device_entry = device_registry.async_get(entity.device_id)
    response = await hass_client.remove_device(device_entry.id)
    assert not response["success"]


async def test_option_change_reload(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_envoy: AsyncMock,
) -> None:
    """Test options change will reload entity."""
    await setup_integration(hass, config_entry)
    # By default neither option is available
    assert config_entry.options == {}

    # option change will also take care of COV of init::async_reload_entry
    hass.config_entries.async_update_entry(
        config_entry,
        options={
            OPTION_DIAGNOSTICS_INCLUDE_FIXTURES: False,
            OPTION_DISABLE_KEEP_ALIVE: True,
        },
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.options == {
        OPTION_DIAGNOSTICS_INCLUDE_FIXTURES: False,
        OPTION_DISABLE_KEEP_ALIVE: True,
    }
    # flip em
    hass.config_entries.async_update_entry(
        config_entry,
        options={
            OPTION_DIAGNOSTICS_INCLUDE_FIXTURES: True,
            OPTION_DISABLE_KEEP_ALIVE: False,
        },
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.options == {
        OPTION_DIAGNOSTICS_INCLUDE_FIXTURES: True,
        OPTION_DISABLE_KEEP_ALIVE: False,
    }


def mock_envoy_setup(mock_envoy: AsyncMock):
    """Mock envoy.setup."""
    mock_envoy.firmware = "9.9.9999"


@patch(
    "homeassistant.components.enphase_envoy.coordinator.SCAN_INTERVAL",
    timedelta(days=1),
)
@respx.mock
async def test_coordinator_firmware_refresh(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_envoy: AsyncMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test coordinator scheduled firmware check."""
    await setup_integration(hass, config_entry)

    # Move time to next firmware check moment
    # SCAN_INTERVAL is patched to 1 day to disable it's firmware detection
    mock_envoy.setup.reset_mock()
    freezer.tick(FIRMWARE_REFRESH_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_envoy.setup.assert_called_once_with()
    mock_envoy.setup.reset_mock()

    envoy = config_entry.runtime_data.envoy
    assert envoy.firmware == "7.6.175"

    caplog.set_level(logging.WARNING)

    with patch(
        "homeassistant.components.enphase_envoy.Envoy.setup",
        MagicMock(return_value=mock_envoy_setup(mock_envoy)),
    ):
        freezer.tick(FIRMWARE_REFRESH_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        assert (
            "Envoy firmware changed from: 7.6.175 to: 9.9.9999,"
            " reloading config entry Envoy 1234" in caplog.text
        )
        envoy = config_entry.runtime_data.envoy
        assert envoy.firmware == "9.9.9999"


@respx.mock
async def test_coordinator_interface_information(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_envoy: AsyncMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test coordinator interface mac verification."""
    await setup_integration(hass, config_entry)

    logging.getLogger("homeassistant.components.enphase_envoy.coordinator").setLevel(
        logging.DEBUG
    )

    # move time forward so interface information is fetched
    freezer.tick(MAC_VERIFICATION_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # verify first time add of mac to connections is in log
    assert "added connection" in caplog.text

    # update options and reload
    hass.config_entries.async_update_entry(
        config_entry,
        options={
            OPTION_DIAGNOSTICS_INCLUDE_FIXTURES: False,
            OPTION_DISABLE_KEEP_ALIVE: True,
        },
    )
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert config_entry.state is ConfigEntryState.LOADED

    caplog.clear()
    # envoy reloaded and device registry still has connection info
    # force mac verification again to test existing connection is verified
    freezer.tick(MAC_VERIFICATION_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # verify existing connection is verified in log
    assert "connection verified as existing" in caplog.text


@respx.mock
async def test_coordinator_interface_information_no_device(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_envoy: AsyncMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test coordinator interface mac verification full code cov."""
    await setup_integration(hass, config_entry)

    logging.getLogger("homeassistant.components.enphase_envoy.coordinator").setLevel(
        logging.DEBUG
    )

    # update device to force no device found in mac verification
    envoy_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_envoy.serial_number),
        config_entry.entry_id,
    )
    device_registry.async_update_device(
        device_id=envoy_device.id,
        new_identifiers={(DOMAIN, "9999")},
    )

    # move time forward so interface information is fetched
    freezer.tick(MAC_VERIFICATION_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # verify no device found message in log
    assert "No envoy device found in device registry" in caplog.text


@respx.mock
async def test_coordinator_interface_information_mac_also_in_other_device(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_envoy: AsyncMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test coordinator interface mac verification with other device."""
    await setup_integration(hass, config_entry)

    logging.getLogger("homeassistant.components.enphase_envoy.coordinator").setLevel(
        logging.DEBUG
    )

    # add existing device with MAC and sparsely populated i.e. unifi that found envoy
    other_config_entry = MockConfigEntry(domain="test", data={})
    other_config_entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=other_config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "00:11:22:33:44:55")},
        manufacturer="Enphase Energy",
    )

    envoy_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_envoy.serial_number),
        config_entry.entry_id,
    )
    assert envoy_device

    # move time forward so interface information is fetched
    freezer.tick(MAC_VERIFICATION_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # verify mac was added
    assert "added connection: ('mac', '00:11:22:33:44:55') to Envoy 1234" in caplog.text

    # verify connection is now in envoy device
    envoy_device_refetched = device_registry.async_get(envoy_device.id)
    assert envoy_device_refetched
    assert envoy_device_refetched.name == "Envoy 1234"
    assert envoy_device_refetched.serial_number == "1234"
    assert envoy_device_refetched.connections == {
        (
            dr.CONNECTION_NETWORK_MAC,
            "00:11:22:33:44:55",
        )
    }


async def test_retry_timeout_settings(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test coordinator with token provided from config."""
    token = envoy_token()
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="45a36e55aaddb2007c5f6602e0c38e72",
        title="Envoy 1234",
        unique_id="1234",
        data={
            CONF_HOST: "1.1.1.1",
            CONF_NAME: "Envoy 1234",
            CONF_USERNAME: "test-username",
            CONF_PASSWORD: "test-password",
            CONF_TOKEN: token,
        },
    )
    mock_envoy.auth = EnvoyTokenAuth("127.0.0.1", token=token, envoy_serial="1234")
    await setup_integration(hass, entry)

    assert (entity_state := hass.states.get("sensor.inverter_1"))
    assert entity_state.state == "116"

    assert mock_envoy.mock_calls[0] == call.set_retry_policy(
        max_delay=SETUP_RETRY_TIMEOUT
    )
    assert mock_envoy.mock_calls[-1] == call.set_retry_policy(
        max_delay=OPERATIONAL_RETRY_TIMEOUT
    )


@respx.mock
async def test_background_task_cancel_at_unload(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_envoy: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test coordinator background tasks cancel at unload."""
    await setup_integration(hass, config_entry)
    logging.getLogger("homeassistant.components.enphase_envoy.coordinator").setLevel(
        logging.DEBUG
    )
    shared_event = asyncio.Event()

    async def mock_interface_settings() -> None:
        logging.getLogger("homeassistant.components.enphase_envoy.coordinator").debug(
            "Mock Interface settings start"
        )
        await shared_event.wait()
        # should not log if canceled while waiting
        logging.getLogger("homeassistant.components.enphase_envoy.coordinator").debug(
            "Mock Interface settings end"
        )

    mock_envoy.interface_settings.side_effect = mock_interface_settings
    freezer.tick(MAC_VERIFICATION_DELAY)
    async_fire_time_changed(hass)

    await hass.config_entries.async_unload(config_entry.entry_id)
    shared_event.set()

    await hass.async_block_till_done(wait_background_tasks=True)

    assert "Mock Interface settings start" in caplog.text
    assert "Mock Interface settings end" not in caplog.text


@pytest.mark.parametrize(
    ("test_target", "envoy_method", "exc", "msg"),
    [
        pytest.param(
            "_async_fetch_and_compare_mac",
            "interface_settings",
            RuntimeError,
            "Some other runtime error",
            id="mac_verification_runtimeerror",
        ),
        pytest.param(
            "_async_try_refresh_firmware",
            "setup",
            RuntimeError,
            "Some other runtime error",
            id="firmware_refresh_runtimeerror",
        ),
        pytest.param(
            "_async_fetch_and_compare_mac",
            "interface_settings",
            ValueError,
            "Some other error",
            id="mac_verification_valueerror",
        ),
        pytest.param(
            "_async_try_refresh_firmware",
            "setup",
            ValueError,
            "Some other error",
            id="firmware_refresh_valueerror",
        ),
    ],
)
@respx.mock
async def test_coordinator_background_tasks_reraised_error(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_envoy: AsyncMock,
    test_target: str,
    envoy_method: str,
    exc: type[Exception],
    msg: str,
) -> None:
    """Test coordinator background task handling raised error."""
    await setup_integration(hass, config_entry)
    coordinator = config_entry.runtime_data

    def raise_error() -> None:
        raise exc(msg)

    test_with = getattr(coordinator, test_target)
    setattr(mock_envoy, envoy_method, raise_error)
    with pytest.raises(exc, match=msg):
        await test_with()


@pytest.mark.parametrize(
    ("envoy_method", "exc", "msg", "time_step"),
    [
        pytest.param(
            "interface_settings",
            EnvoyClientClosedError("client closed before request"),
            "Client is closed when reading interface information",
            MAC_VERIFICATION_DELAY,
            id="mac_verification_envoyclientclosederror",
        ),
        pytest.param(
            "setup",
            EnvoyClientClosedError("client closed before request"),
            "Client is closed when reading firmware",
            FIRMWARE_REFRESH_INTERVAL,
            id="firmware_refresh_envoyclientclosederror",
        ),
        pytest.param(
            "setup",
            EnvoyError("some other envoy error"),
            "Error reading firmware",
            FIRMWARE_REFRESH_INTERVAL,
            id="firmware_refresh_envoyerror",
        ),
    ],
)
@respx.mock
async def test_coordinator_background_tasks_session_is_closed(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_envoy: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    envoy_method: str,
    exc: Exception,
    msg: str,
    time_step: timedelta,
) -> None:
    """Test coordinator background task handling RuntimeError."""
    await setup_integration(hass, config_entry)
    logging.getLogger("homeassistant.components.enphase_envoy.coordinator").setLevel(
        logging.DEBUG
    )

    def raise_error() -> None:
        raise exc

    with patch(
        "aiohttp.ClientSession.closed",
        new_callable=PropertyMock,
        return_value=True,
    ):
        caplog.clear()
        setattr(mock_envoy, envoy_method, raise_error)
        freezer.tick(time_step)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        assert msg in caplog.text


@pytest.mark.parametrize(
    ("envoy_method", "exc", "msg", "time_step"),
    [
        pytest.param(
            "interface_settings",
            RuntimeError("Session is closed"),
            "Client is closed when reading interface information",
            MAC_VERIFICATION_DELAY,
            id="mac_verification_sessionclosederror",
        ),
        pytest.param(
            "setup",
            RuntimeError("Session is closed"),
            "Client is closed when reading firmware",
            FIRMWARE_REFRESH_INTERVAL,
            id="firmware_refresh_sessionclosederror",
        ),
    ],
)
@respx.mock
async def test_coordinator_background_tasks_session_is_closed_not_loaded(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_envoy: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    envoy_method: str,
    exc: Exception,
    msg: str,
    time_step: timedelta,
) -> None:
    """Test coordinator background task handling RuntimeError when config is not LOADED."""
    await setup_integration(hass, config_entry)
    logging.getLogger("homeassistant.components.enphase_envoy.coordinator").setLevel(
        logging.DEBUG
    )

    def raise_error() -> None:
        raise exc

    with (
        patch(
            "aiohttp.ClientSession.closed",
            new_callable=PropertyMock,
            return_value=True,
        ),
        patch(
            "homeassistant.components.enphase_envoy.async_unload_entry",
            side_effect=ConfigEntryError,
        ) as mock_unload,
    ):
        await hass.config_entries.async_unload(config_entry.entry_id)
        mock_unload.assert_awaited_once()

        caplog.clear()
        setattr(mock_envoy, envoy_method, raise_error)
        freezer.tick(time_step)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        assert msg in caplog.text


@respx.mock
async def test_coordinator_background_task_start(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test coordinator startup sequence and background task starting."""
    await setup_integration(hass, config_entry)

    # verify regular start sequence with resulting background task starting on loaded event
    assert (
        f"setup completed: False, config state: {ConfigEntryState.SETUP_IN_PROGRESS}"
        in caplog.text
    )
    assert f"State changed for Envoy 1234: {ConfigEntryState.LOADED}" in caplog.text
    assert "Config entry loaded, starting background task timers" in caplog.text
    assert (entity_state := hass.states.get("sensor.inverter_1"))
    assert entity_state.state == "116"

    # verify reload sequence resulting with background tasks starting
    caplog.clear()
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        f"State changed for Envoy 1234: {ConfigEntryState.UNLOAD_IN_PROGRESS}"
        in caplog.text
    )
    assert (
        f"setup completed: False, config state: {ConfigEntryState.SETUP_IN_PROGRESS}"
        in caplog.text
    )
    assert f"State changed for Envoy 1234: {ConfigEntryState.LOADED}" in caplog.text
    assert "Config entry loaded, starting background task timers" in caplog.text
    assert (entity_state := hass.states.get("sensor.inverter_1"))
    assert entity_state.state == "116"

    # verify failed load triggered by reload does not start background task timers
    caplog.clear()
    mock_envoy.setup.side_effect = EnvoyAuthenticationError("test auth error"), True

    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        f"State changed for Envoy 1234: {ConfigEntryState.UNLOAD_IN_PROGRESS}"
        in caplog.text
    )
    assert (
        f"setup completed: False, config state: {ConfigEntryState.SETUP_IN_PROGRESS}"
        in caplog.text
    )
    assert (
        f"INVALID_AUTH_ERRORS test auth error, config state: {ConfigEntryState.SETUP_IN_PROGRESS}"
        in caplog.text
    )
    assert f"State changed for Envoy 1234: {ConfigEntryState.LOADED}" not in caplog.text
    assert "Config entry loaded, starting background task timers" not in caplog.text
    assert (entity_state := hass.states.get("sensor.inverter_1"))
    assert entity_state.state == "unavailable"

    # verify auth failure on update does not restart background task timers
    # previous test left config entry in SETUP_FAILED. first reload regularly
    caplog.clear()
    mock_envoy.setup.reset_mock(return_value=True, side_effect=True)
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        f"setup completed: False, config state: {ConfigEntryState.SETUP_IN_PROGRESS}"
        in caplog.text
    )
    assert f"State changed for Envoy 1234: {ConfigEntryState.LOADED}" in caplog.text
    assert "Config entry loaded, starting background task timers" in caplog.text

    # verify auth failure on update does not restart background task timers
    caplog.clear()
    mock_envoy.update.side_effect = [
        EnvoyAuthenticationError("test auth error at update"),
        DEFAULT,
    ]
    mock_envoy.update.wraps = Envoy.update
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        f"update on try 0, INVALID_AUTH_ERRORS test auth error at update, config state: {ConfigEntryState.LOADED}"
        in caplog.text
    )
    assert (
        f"update on try 0, setup was complete, retry, config state: {ConfigEntryState.LOADED}"
        in caplog.text
    )
    assert (
        f"update on try 1, setup completed: False, config state: {ConfigEntryState.LOADED}"
        in caplog.text
    )
    assert "Envoy setup complete for serial: 1234" in caplog.text

    assert "State changed for Envoy 1234" not in caplog.text
    assert "Config entry loaded, starting background task timers" not in caplog.text
    assert (entity_state := hass.states.get("sensor.inverter_1"))
    assert entity_state.state == "116"


@respx.mock
@patch("homeassistant.components.enphase_envoy.Envoy", autospec=True)
async def test_init_no_solar(
    mocked_envoy: Envoy,
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test envoy options are passed to class at load."""

    token = envoy_token()
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="45a36e55aaddb2007c5f6602e0c38e72",
        title="Envoy 1234",
        unique_id="1234",
        data={
            CONF_HOST: "1.1.1.1",
            CONF_NAME: "Envoy 1234",
            CONF_USERNAME: "test-username",
            CONF_PASSWORD: "test-password",
            CONF_TOKEN: token,
            CONF_NO_SOLAR: True,
        },
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    # load will fail as mock is incomplete
    assert entry.state is ConfigEntryState.SETUP_RETRY

    # verify class instantiation was called with expected parameters
    args, kwargs = mocked_envoy.call_args
    assert args[0] == "1.1.1.1"
    assert kwargs["envoy_options"] == EnvoyOptions.NO_SOLAR | EnvoyOptions.V2_ACB_MODE
    assert (
        f"Using options: {EnvoyOptions.V2_ACB_MODE.name} {EnvoyOptions.NO_SOLAR.name} for Envoy Envoy 1234"
        in caplog.text
    )

    caplog.clear()
    mocked_envoy.reset_mock()

    hass.config_entries.async_update_entry(
        entry,
        data={
            CONF_HOST: "1.1.1.1",
            CONF_NAME: "Envoy 1234",
            CONF_USERNAME: "test-username",
            CONF_PASSWORD: "test-password",
            CONF_TOKEN: token,
            CONF_NO_SOLAR: False,
        },
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    # load will fail as mock is incomplete
    assert entry.state is ConfigEntryState.SETUP_RETRY

    # verify class instantiation was called with expected parameters
    args, kwargs = mocked_envoy.call_args
    assert args[0] == "1.1.1.1"
    assert kwargs["envoy_options"] == EnvoyOptions.V2_ACB_MODE
    assert (
        f"Using options: {EnvoyOptions.V2_ACB_MODE.name} for Envoy Envoy 1234"
        in caplog.text
    )


@pytest.mark.parametrize(
    ("mock_envoy", "day", "duration"),
    [pytest.param("envoy_metered_batt_relay", "wed", 20, id="select_number")],
    indirect=["mock_envoy"],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_concurrent_control_writes_keep_both_changes(
    hass: HomeAssistant,
    mock_envoy: AsyncMock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    day: str,
    duration: int,
) -> None:
    """Test overlapping platform calls don't clutter data."""
    with patch(
        "homeassistant.components.enphase_envoy.PLATFORMS",
        [Platform.SELECT, Platform.NUMBER],
    ):
        await setup_integration(hass, config_entry)

    update_generator_schedule = mock_envoy.update_generator_schedule

    async def slow_update_generator_schedule(
        new_data: dict[str, Any], refresh: bool = False
    ) -> dict[str, Any]:
        """Write with a suspension point, which a real link has and a mock lacks."""
        exercise_day = mock_envoy.data.generator_schedule.exercise_day
        exercise_duration = mock_envoy.data.generator_schedule.exercise_duration
        await asyncio.sleep(0)
        mock_envoy.data.generator_schedule.exercise_day = exercise_day
        mock_envoy.data.generator_schedule.exercise_duration = exercise_duration
        # update raw to force coordinator data update
        mock_envoy.data.raw.update({randint(1, 100): {"target": new_data}})
        # mock the new values
        for key, value in new_data.items():
            if key == "exercise_day":
                mock_envoy.data.generator_schedule.exercise_day = value
            if key == "exercise_duration":
                mock_envoy.data.generator_schedule.exercise_duration = value
        await update_generator_schedule(new_data, refresh)
        # skip any debouncer time
        freezer.tick(timedelta(seconds=REQUEST_REFRESH_DEFAULT_COOLDOWN))
        async_fire_time_changed(hass)

    mock_envoy.update_generator_schedule = slow_update_generator_schedule

    await asyncio.gather(
        hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: GENERATOR_EXERCISE_DAY_ENTITY,
                SelectServiceArgument.OPTION: day,
            },
            blocking=True,
        ),
        hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: GENERATOR_EXERCISE_DURATION_ENTITY,
                NumberServiceArgument.VALUE: duration,
            },
            blocking=True,
        ),
    )

    state = hass.states.get(GENERATOR_EXERCISE_DAY_ENTITY)
    assert state is not None
    assert state.state == day

    state = hass.states.get(GENERATOR_EXERCISE_DURATION_ENTITY)
    assert state is not None
    assert state.state == str(duration)
