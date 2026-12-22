"""Tests for Fritz!Tools."""

from copy import deepcopy
from datetime import timedelta
import re
from typing import Any
from unittest.mock import MagicMock, patch
from xml.etree.ElementTree import ParseError

from freezegun.api import FrozenDateTimeFactory
from fritzconnection.lib.fritzstatus import FritzStatus
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from requests.exceptions import ReadTimeout

from homeassistant import core
from homeassistant.components.device_tracker import (
    CONF_CONSIDER_HOME,
    DEFAULT_CONSIDER_HOME,
)
from homeassistant.components.fritz.const import (
    DEFAULT_SSL,
    DOMAIN,
    FRITZ_AUTH_EXCEPTIONS,
    FRITZ_SETUP_EXCEPTIONS,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_SSL, TargetKey
from homeassistant.core import HomeAssistant

from .const import MOCK_FB_SERVICES, MOCK_USER_DATA


async def test_setup(
    hass: HomeAssistant,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test setup and unload of Fritz!Tools."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_setup_missing_ssl_option(hass: HomeAssistant) -> None:
    """Test a missing ssl option is added to older config entries on setup."""
    entry_data = deepcopy(MOCK_USER_DATA)
    entry_data.pop(CONF_SSL)
    entry = MockConfigEntry(domain=DOMAIN, data=entry_data)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_SSL] is DEFAULT_SSL


async def test_options_reload(
    hass: HomeAssistant,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test reload of Fritz!Tools, when options changed."""

    entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_USER_DATA,
        options={CONF_CONSIDER_HOME: DEFAULT_CONSIDER_HOME.total_seconds()},
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.config_entries.ConfigEntries.async_reload",
        return_value=None,
    ) as mock_reload:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED

        result = await hass.config_entries.options.async_init(entry.entry_id)
        await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={CONF_CONSIDER_HOME: 60},
        )
        await hass.async_block_till_done()
        mock_reload.assert_called_once()


@pytest.mark.parametrize(
    "error",
    FRITZ_AUTH_EXCEPTIONS,
)
async def test_setup_auth_fail(hass: HomeAssistant, error) -> None:
    """Test starting a flow by user with an already configured device."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.fritz.coordinator.FritzConnectionCached",
        side_effect=error,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR


@pytest.mark.parametrize(
    "error",
    [*FRITZ_SETUP_EXCEPTIONS, ReadTimeout],
)
async def test_setup_fail(hass: HomeAssistant, error) -> None:
    """Test setup is retried when connecting to the device fails."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.fritz.coordinator.FritzConnectionCached",
        side_effect=error,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.state.recoverable is True
    assert entry.error_reason_translation_key == "error_connecting"


@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_setup_retry_after_timeout_loading_descriptions(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test setup is retried and recovers when loading the descriptions times out."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.fritz.coordinator.FritzConnectionCached",
        side_effect=ReadTimeout("Read timed out. (read timeout=60.0)"),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_key == "error_connecting"

    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("fh_class_mock", "fs_class_mock")
async def test_setup_retry_after_timeout_upnp_check(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, fc_class_mock: MagicMock
) -> None:
    """Test a timeout in the UPnP service call is retried and recovers."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    fc_class_mock().override_services(
        {
            **MOCK_FB_SERVICES,
            "X_AVM-DE_UPnP1": {
                "GetInfo": ReadTimeout("Read timed out. (read timeout=60.0)")
            },
        }
    )
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_key == "error_connecting"

    fc_class_mock().override_services(MOCK_FB_SERVICES)
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED


async def test_setup_fail_parse_error(hass: HomeAssistant, fc_class_mock) -> None:
    """Test setup failure due to parse error while fetching device data."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.fritz.coordinator.FritzStatus.get_device_info"
        ) as fs_mock,
    ):
        fs_mock.side_effect = ParseError("boom")
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_key == "error_parse_device_info"


@pytest.mark.parametrize(
    "upnp_config",
    [
        pytest.param({"NewEnable": False}, id="disabled"),
        pytest.param({}, id="missing_key"),
    ],
)
async def test_upnp_missing(
    hass: HomeAssistant,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
    upnp_config: dict[str, bool],
) -> None:
    """Test UPNP configuration is missing."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.fritz.coordinator.AvmWrapper.async_get_upnp_configuration",
            return_value=upnp_config,
        ),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.state.recoverable is True
    assert entry.error_reason_translation_key == "error_upnp_disabled"


async def test_execute_action_while_shutdown(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test Fritz!Tools actions executed during shutdown of HomeAssistant."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    hass.set_state(core.CoreState.stopping)
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: "switch.mock_title_wi_fi_guest"},
        blocking=True,
    )

    assert re.search(
        r"Cannot execute (.+): HomeAssistant is shutting down", caplog.text
    )


def _without_services(*names: str) -> dict[str, dict[str, Any]]:
    """Return the mocked services without the given ones."""
    return {
        service: actions
        for service, actions in deepcopy(MOCK_FB_SERVICES).items()
        if service not in names
    }


@pytest.mark.parametrize("fc_data", [_without_services("WANIPConn1")])
@pytest.mark.usefixtures("fh_class_mock", "fs_class_mock")
async def test_setup_retry_while_igd_services_missing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fc_class_mock: MagicMock,
) -> None:
    """Test setup waits for the IGD services a booting router has not loaded yet."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_key == "error_igd_services_missing"
    assert hass.states.get("sensor.mock_title_external_ip") is None

    # the box has finished booting and now offers all services
    fc_class_mock.return_value.override_services(deepcopy(MOCK_FB_SERVICES))

    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.mock_title_external_ip")


@pytest.mark.parametrize(
    "fc_data", [_without_services("WANIPConn1", "Layer3Forwarding1")]
)
@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_setup_without_igd_services_without_wan_support(
    hass: HomeAssistant,
) -> None:
    """Test a device without WAN support does not need the IGD services."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("fc_data", [_without_services("WANIPConn1")])
@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_setup_without_igd_services_in_ip_client_mode(
    hass: HomeAssistant,
) -> None:
    """Test a device with WAN support but WAN disabled does not need IGD services."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch.object(FritzStatus, "has_wan_enabled", False):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("fc_data", [_without_services("WANIPConn1")])
@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_upnp_disabled_is_reported_before_missing_igd_services(
    hass: HomeAssistant,
) -> None:
    """Test a box with UPnP disabled gets the UPnP message, not the IGD one."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.fritz.coordinator.AvmWrapper.async_get_upnp_configuration",
        return_value={"NewEnable": False},
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_key == "error_upnp_disabled"
