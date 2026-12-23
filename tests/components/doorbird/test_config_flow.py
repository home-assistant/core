"""Test the DoorBird config flow."""

from ipaddress import ip_address
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
from doorbirdpy import DoorBird
import pytest
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value

from homeassistant import config_entries
from homeassistant.components.doorbird.const import (
    CONF_EVENTS,
    DEFAULT_DOORBELL_EVENT,
    DEFAULT_MOTION_EVENT,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from . import (
    VALID_CONFIG,
    get_mock_doorbird_api,
    mock_not_found_exception,
    mock_unauthorized_exception,
)
from .conftest import DoorbirdMockerType, patch_doorbird_api_entry_points


async def test_user_form(hass: HomeAssistant, doorbird_api: DoorBird) -> None:
    """Test we get the user form."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    with (
        patch(
            "homeassistant.components.doorbird.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.doorbird.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            VALID_CONFIG,
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "1.2.3.4"
    assert result2["data"] == {
        "host": "1.2.3.4",
        "name": "mydoorbird",
        "password": "password",
        "username": "friend",
    }
    assert result2["options"] == {
        CONF_EVENTS: [DEFAULT_DOORBELL_EVENT, DEFAULT_MOTION_EVENT]
    }
    assert result2["result"].unique_id == "1234ABCD"
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


async def test_form_zeroconf_wrong_oui(hass: HomeAssistant) -> None:
    """Test we abort when we get the wrong OUI via zeroconf."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=ip_address("192.168.1.8"),
            ip_addresses=[ip_address("192.168.1.8")],
            hostname="mock_hostname",
            name="Doorstation - abc123._axis-video._tcp.local.",
            port=None,
            properties={"macaddress": "notdoorbirdoui"},
            type="mock_type",
        ),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_doorbird_device"


async def test_form_zeroconf_link_local_ignored(hass: HomeAssistant) -> None:
    """Test we abort when we get a link local address via zeroconf."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=ip_address("169.254.103.61"),
            ip_addresses=[ip_address("169.254.103.61")],
            hostname="mock_hostname",
            name="Doorstation - abc123._axis-video._tcp.local.",
            port=None,
            properties={"macaddress": "1CCAE3DOORBIRD"},
            type="mock_type",
        ),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "link_local_address"


async def test_form_zeroconf_ipv4_address(
    hass: HomeAssistant, doorbird_api: DoorBird
) -> None:
    """Test we abort and update the ip address from zeroconf with an ipv4 address."""

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="1CCAE3AAAAAA",
        data=VALID_CONFIG,
        options={CONF_EVENTS: ["event1", "event2", "event3"]},
    )
    config_entry.add_to_hass(hass)

    # Mock the API to return the correct MAC when validating
    doorbird_api.info.return_value = {
        "PRIMARY_MAC_ADDR": "1CCAE3AAAAAA",
        "WIFI_MAC_ADDR": "1CCAE3BBBBBB",
    }

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=ip_address("4.4.4.4"),
            ip_addresses=[ip_address("4.4.4.4")],
            hostname="mock_hostname",
            name="Doorstation - abc123._axis-video._tcp.local.",
            port=None,
            properties={"macaddress": "1CCAE3AAAAAA"},
            type="mock_type",
        ),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert config_entry.data[CONF_HOST] == "4.4.4.4"


@pytest.mark.parametrize(
    ("info_side_effect", "initial_state"),
    [
        pytest.param(None, ConfigEntryState.LOADED, id="loaded"),
        pytest.param(OSError, ConfigEntryState.SETUP_RETRY, id="setup_retry"),
    ],
)
async def test_form_zeroconf_new_ip_address_reloads_entry(
    hass: HomeAssistant,
    doorbird_mocker: DoorbirdMockerType,
    doorbird_info: dict[str, Any],
    info_side_effect: type[Exception] | None,
    initial_state: ConfigEntryState,
) -> None:
    """Test a discovered ip address change reloads the entry once."""
    doorbird_entry = await doorbird_mocker(
        info={**doorbird_info, "PRIMARY_MAC_ADDR": "1CCAE3AAAAAA"},
        info_side_effect=info_side_effect,
    )
    entry = doorbird_entry.entry
    api = doorbird_entry.api
    assert entry.state is initial_state

    api.info.side_effect = None
    with (
        patch_doorbird_api_entry_points(api),
        patch(
            "homeassistant.components.doorbird.DoorBird", return_value=api
        ) as mock_setup_doorbird,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=ZeroconfServiceInfo(
                ip_address=ip_address("4.4.4.4"),
                ip_addresses=[ip_address("4.4.4.4")],
                hostname="mock_hostname",
                name="Doorstation - abc123._axis-video._tcp.local.",
                port=None,
                properties={"macaddress": "1CCAE3AAAAAA"},
                type="mock_type",
            ),
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == "4.4.4.4"
    assert entry.state is ConfigEntryState.LOADED
    mock_setup_doorbird.assert_called_once()
    assert mock_setup_doorbird.call_args.args[0] == "4.4.4.4"


async def test_form_zeroconf_ignored_entry(
    hass: HomeAssistant, doorbird_api: DoorBird
) -> None:
    """Test we abort when the entry was ignored, without attempting to connect."""

    config_entry = MockConfigEntry(
        source=config_entries.SOURCE_IGNORE,
        domain=DOMAIN,
        unique_id="1CCAE3AAAAAA",
        data={},
        options={},
    )
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=ip_address("4.4.4.4"),
            ip_addresses=[ip_address("4.4.4.4")],
            hostname="mock_hostname",
            name="Doorstation - abc123._axis-video._tcp.local.",
            port=None,
            properties={"macaddress": "1CCAE3AAAAAA"},
            type="mock_type",
        ),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_form_zeroconf_ipv4_address_wrong_device(
    hass: HomeAssistant, doorbird_api: DoorBird
) -> None:
    """Test we abort when the device MAC doesn't match during zeroconf update."""

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="1CCAE3AAAAAA",
        data=VALID_CONFIG,
        options={CONF_EVENTS: ["event1", "event2", "event3"]},
    )
    config_entry.add_to_hass(hass)

    # Mock the API to return a different MAC (wrong device)
    doorbird_api.info.return_value = {
        "PRIMARY_MAC_ADDR": "1CCAE3DIFFERENT",  # Different MAC!
        "WIFI_MAC_ADDR": "1CCAE3BBBBBB",
    }

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=ip_address("4.4.4.4"),
            ip_addresses=[ip_address("4.4.4.4")],
            hostname="mock_hostname",
            name="Doorstation - abc123._axis-video._tcp.local.",
            port=None,
            properties={"macaddress": "1CCAE3AAAAAA"},
            type="mock_type",
        ),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"
    # Host should not be updated since it's the wrong device
    assert config_entry.data[CONF_HOST] == "1.2.3.4"


async def test_form_zeroconf_ipv4_address_cannot_connect(
    hass: HomeAssistant, doorbird_api: DoorBird
) -> None:
    """Test we abort when we cannot connect to validate during zeroconf update."""

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="1CCAE3AAAAAA",
        data=VALID_CONFIG,
        options={CONF_EVENTS: ["event1", "event2", "event3"]},
    )
    config_entry.add_to_hass(hass)

    # Mock the API to fail connection (e.g., wrong credentials or network error)
    doorbird_api.info.side_effect = mock_unauthorized_exception()

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=ip_address("4.4.4.4"),
            ip_addresses=[ip_address("4.4.4.4")],
            hostname="mock_hostname",
            name="Doorstation - abc123._axis-video._tcp.local.",
            port=None,
            properties={"macaddress": "1CCAE3AAAAAA"},
            type="mock_type",
        ),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"
    # Host should not be updated since we couldn't validate
    assert config_entry.data[CONF_HOST] == "1.2.3.4"


async def test_form_zeroconf_non_ipv4_ignored(hass: HomeAssistant) -> None:
    """Test we abort when we get a non ipv4 address via zeroconf."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=ip_address("fd00::b27c:63bb:cc85:4ea0"),
            ip_addresses=[ip_address("fd00::b27c:63bb:cc85:4ea0")],
            hostname="mock_hostname",
            name="Doorstation - abc123._axis-video._tcp.local.",
            port=None,
            properties={"macaddress": "1CCAE3DOORBIRD"},
            type="mock_type",
        ),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_ipv4_address"


async def test_form_zeroconf_correct_oui(
    hass: HomeAssistant, doorbird_api: DoorBird
) -> None:
    """Test we can setup from zeroconf with the correct OUI source."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=ip_address("192.168.1.5"),
            ip_addresses=[ip_address("192.168.1.5")],
            hostname="mock_hostname",
            name="Doorstation - abc123._axis-video._tcp.local.",
            port=None,
            properties={"macaddress": "1CCAE3DOORBIRD"},
            type="mock_type",
        ),
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    with (
        patch("homeassistant.components.logbook.async_setup", return_value=True),
        patch(
            "homeassistant.components.doorbird.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.doorbird.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"], VALID_CONFIG
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "1.2.3.4"
    assert result2["data"] == {
        "host": "1.2.3.4",
        "name": "mydoorbird",
        "password": "password",
        "username": "friend",
    }
    assert result2["result"].unique_id == "1234ABCD"
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    "doorbell_state_side_effect",
    [
        aiohttp.ClientResponseError(request_info=Mock(), history=Mock(), status=404),
        OSError,
        None,
    ],
)
async def test_form_zeroconf_correct_oui_wrong_device(
    hass: HomeAssistant,
    doorbird_api: DoorBird,
    doorbell_state_side_effect: Exception | None,
) -> None:
    """Test setup from zeroconf with the correct OUI source but not a doorstation."""
    doorbirdapi = get_mock_doorbird_api(info={"WIFI_MAC_ADDR": "macaddr"})
    type(doorbirdapi).doorbell_state = AsyncMock(side_effect=doorbell_state_side_effect)

    with patch(
        "homeassistant.components.doorbird.config_flow.DoorBird",
        return_value=doorbirdapi,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=ZeroconfServiceInfo(
                ip_address=ip_address("192.168.1.5"),
                ip_addresses=[ip_address("192.168.1.5")],
                hostname="mock_hostname",
                name="Doorstation - abc123._axis-video._tcp.local.",
                port=None,
                properties={"macaddress": "1CCAE3DOORBIRD"},
                type="mock_type",
            ),
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_doorbird_device"


@pytest.mark.usefixtures("doorbird_api")
async def test_form_user_cannot_connect(hass: HomeAssistant) -> None:
    """Test we handle cannot connect error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    doorbirdapi = get_mock_doorbird_api(info_side_effect=OSError)
    with patch(
        "homeassistant.components.doorbird.config_flow.DoorBird",
        return_value=doorbirdapi,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            VALID_CONFIG,
        )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "cannot_connect"}

    with (
        patch("homeassistant.components.doorbird.async_setup", return_value=True),
        patch(
            "homeassistant.components.doorbird.async_setup_entry",
            return_value=None,
        ),
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result2["flow_id"], VALID_CONFIG
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("doorbird_api")
async def test_form_user_invalid_auth(hass: HomeAssistant) -> None:
    """Test we handle cannot invalid auth error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    mock_error = mock_unauthorized_exception()
    doorbirdapi = get_mock_doorbird_api(info_side_effect=mock_error)
    with patch(
        "homeassistant.components.doorbird.config_flow.DoorBird",
        return_value=doorbirdapi,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            VALID_CONFIG,
        )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "invalid_auth"}

    with (
        patch("homeassistant.components.doorbird.async_setup", return_value=True),
        patch(
            "homeassistant.components.doorbird.async_setup_entry",
            return_value=None,
        ),
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result2["flow_id"], VALID_CONFIG
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY


async def test_form_user_doorbird_not_found(
    doorbird_api: DoorBird, hass: HomeAssistant
) -> None:
    """Test handling unable to connect to the device."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    mock_error = mock_not_found_exception()
    doorbirdapi = get_mock_doorbird_api(info_side_effect=mock_error)
    with patch(
        "homeassistant.components.doorbird.config_flow.DoorBird",
        return_value=doorbirdapi,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            VALID_CONFIG,
        )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "cannot_connect"}

    with (
        patch(
            "homeassistant.components.doorbird.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.doorbird.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result2["flow_id"], VALID_CONFIG
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert result3["title"] == "1.2.3.4"
    assert result3["data"] == {
        "host": "1.2.3.4",
        "name": "mydoorbird",
        "password": "password",
        "username": "friend",
    }
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


async def test_form_user_doorbird_unknown_exception(
    doorbird_api: DoorBird, hass: HomeAssistant
) -> None:
    """Test handling unable an unknown exception."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    doorbirdapi = get_mock_doorbird_api(info_side_effect=ValueError)
    with patch(
        "homeassistant.components.doorbird.config_flow.DoorBird",
        return_value=doorbirdapi,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            VALID_CONFIG,
        )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "unknown"}

    with (
        patch(
            "homeassistant.components.doorbird.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.doorbird.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result2["flow_id"], VALID_CONFIG
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert result3["title"] == "1.2.3.4"
    assert result3["data"] == {
        "host": "1.2.3.4",
        "name": "mydoorbird",
        "password": "password",
        "username": "friend",
    }
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    ("user_input", "expected_events"),
    [
        pytest.param(
            "eventa,   eventc,    eventq", ["eventa", "eventc", "eventq"], id="events"
        ),
        pytest.param("", [], id="cleared"),
        pytest.param("eventa, ,eventc,", ["eventa", "eventc"], id="empty_entries"),
    ],
)
async def test_options_flow(
    hass: HomeAssistant, user_input: str, expected_events: list[str]
) -> None:
    """Test config flow options."""

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="abcde12345",
        data=VALID_CONFIG,
        options={CONF_EVENTS: ["event1", "event2", "event3"]},
    )
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.doorbird.async_setup_entry", return_value=None
    ):
        result = await hass.config_entries.options.async_init(config_entry.entry_id)

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "init"

        result = await hass.config_entries.options.async_configure(
            result["flow_id"], user_input={CONF_EVENTS: user_input}
        )

        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert config_entry.options == {CONF_EVENTS: expected_events}


async def test_reauth(hass: HomeAssistant) -> None:
    """Test reauth flow."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "1.1.1.1",
            CONF_NAME: "DoorBird",
            CONF_USERNAME: "test-username",
            CONF_PASSWORD: "test-password",
        },
    )
    config_entry.add_to_hass(hass)
    config_entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    flow = flows[0]

    mock_error = mock_unauthorized_exception()
    doorbirdapi = get_mock_doorbird_api(info_side_effect=mock_error)
    with patch(
        "homeassistant.components.doorbird.config_flow.DoorBird",
        return_value=doorbirdapi,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            flow["flow_id"],
            {
                CONF_USERNAME: "test-username",
                CONF_PASSWORD: "test-password",
            },
        )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "invalid_auth"}

    doorbirdapi = get_mock_doorbird_api(info={"WIFI_MAC_ADDR": "macaddr"})
    with (
        patch(
            "homeassistant.components.doorbird.config_flow.DoorBird",
            return_value=doorbirdapi,
        ),
        patch(
            "homeassistant.components.doorbird.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.doorbird.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            flow["flow_id"],
            {
                CONF_USERNAME: "test-username",
                CONF_PASSWORD: "test-password",
            },
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "reauth_successful"
    assert len(mock_setup_entry.mock_calls) == 1
    assert len(mock_setup.mock_calls) == 1


@pytest.mark.parametrize(
    ("info_side_effect", "initial_state"),
    [
        pytest.param(None, ConfigEntryState.LOADED, id="loaded"),
        pytest.param(OSError, ConfigEntryState.SETUP_RETRY, id="setup_retry"),
    ],
)
async def test_reconfigure(
    hass: HomeAssistant,
    doorbird_mocker: DoorbirdMockerType,
    doorbird_info: dict[str, Any],
    info_side_effect: type[Exception] | None,
    initial_state: ConfigEntryState,
) -> None:
    """Test reconfiguring the host reloads the entry once."""
    doorbird_entry = await doorbird_mocker(
        info={**doorbird_info, "PRIMARY_MAC_ADDR": "1CCAE3AAAAAA"},
        info_side_effect=info_side_effect,
    )
    entry = doorbird_entry.entry
    api = doorbird_entry.api
    assert entry.state is initial_state

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_HOST) == "1.2.3.4"
    )

    api.info.side_effect = None
    with (
        patch_doorbird_api_entry_points(api),
        patch(
            "homeassistant.components.doorbird.config_flow.DoorBird", return_value=api
        ) as mock_flow_doorbird,
        patch(
            "homeassistant.components.doorbird.DoorBird", return_value=api
        ) as mock_setup_doorbird,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "4.4.4.4"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_flow_doorbird.call_args.args == ("4.4.4.4", "friend", "password")
    assert entry.data == {**VALID_CONFIG, CONF_HOST: "4.4.4.4"}
    assert entry.state is ConfigEntryState.LOADED
    mock_setup_doorbird.assert_called_once()
    assert mock_setup_doorbird.call_args.args[0] == "4.4.4.4"


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(OSError, "cannot_connect", id="cannot_connect"),
        pytest.param(mock_unauthorized_exception(), "invalid_auth", id="invalid_auth"),
        pytest.param(ValueError, "unknown", id="unknown"),
    ],
)
async def test_reconfigure_errors(
    hass: HomeAssistant,
    doorbird_mocker: DoorbirdMockerType,
    doorbird_info: dict[str, Any],
    side_effect: Exception | type[Exception],
    error: str,
) -> None:
    """Test the reconfigure flow shows errors and can recover from them."""
    doorbird_entry = await doorbird_mocker(
        info={**doorbird_info, "PRIMARY_MAC_ADDR": "1CCAE3AAAAAA"}
    )
    entry = doorbird_entry.entry
    api = doorbird_entry.api
    result = await entry.start_reconfigure_flow(hass)

    with patch_doorbird_api_entry_points(api):
        api.info.side_effect = side_effect
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "4.4.4.4"}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reconfigure"
        assert result["errors"] == {"base": error}
        assert (
            get_schema_suggested_value(result["data_schema"].schema, CONF_HOST)
            == "4.4.4.4"
        )
        assert entry.data == VALID_CONFIG

        api.info.side_effect = None
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "4.4.4.4"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == "4.4.4.4"


async def test_reconfigure_wrong_device(
    hass: HomeAssistant,
    doorbird_mocker: DoorbirdMockerType,
    doorbird_info: dict[str, Any],
) -> None:
    """Test the reconfigure flow aborts when the host is another DoorBird."""
    doorbird_entry = await doorbird_mocker(
        info={**doorbird_info, "PRIMARY_MAC_ADDR": "1CCAE3BBBBBB"}
    )
    entry = doorbird_entry.entry
    result = await entry.start_reconfigure_flow(hass)

    with patch_doorbird_api_entry_points(doorbird_entry.api):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "4.4.4.4"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"
    assert entry.data == VALID_CONFIG
