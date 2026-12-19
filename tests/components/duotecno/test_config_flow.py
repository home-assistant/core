"""Test the duotecno config flow."""

from unittest.mock import AsyncMock, patch

from duotecno.exceptions import InvalidPassword
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.duotecno.const import DOMAIN
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .conftest import GATEWAY_ID, USER_INPUT

pytestmark = pytest.mark.usefixtures("mock_setup_entry")


async def test_form(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_controller: dict[str, AsyncMock],
) -> None:
    """Test we get the form and create an entry keyed on the gateway."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "1.1.1.1"
    assert result["data"] == USER_INPUT
    assert result["result"].unique_id == GATEWAY_ID
    assert len(mock_setup_entry.mock_calls) == 1
    mock_controller["disconnect"].assert_awaited_once()


@pytest.mark.parametrize(
    ("test_side_effect", "test_error"),
    [
        (InvalidPassword, "invalid_auth"),
        (ConnectionError, "cannot_connect"),
        (TimeoutError, "cannot_connect"),
        (OSError, "cannot_connect"),
        (Exception, "unknown"),
    ],
)
async def test_invalid(
    hass: HomeAssistant,
    mock_controller: dict[str, AsyncMock],
    test_side_effect: type[Exception],
    test_error: str,
) -> None:
    """Test all side_effects on the controller.connect via parameters."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    mock_controller["connect"].side_effect = test_side_effect
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": test_error}
    mock_controller["disconnect"].assert_awaited_once()

    mock_controller["connect"].side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_PASSWORD: "test-password2"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "1.1.1.1"
    assert result["data"] == {**USER_INPUT, CONF_PASSWORD: "test-password2"}


@pytest.mark.usefixtures("mock_controller")
async def test_second_gateway(hass: HomeAssistant) -> None:
    """Test a second, different gateway can be added."""
    MockConfigEntry(
        domain=DOMAIN, unique_id="185649", data={**USER_INPUT, CONF_HOST: "2.2.2.2"}
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == GATEWAY_ID
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2


@pytest.mark.usefixtures("mock_controller")
async def test_same_gateway_new_address(hass: HomeAssistant) -> None:
    """Test the same gateway is not added twice and gets its new address."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=GATEWAY_ID,
        data={
            CONF_HOST: "9.9.9.9",
            CONF_PORT: 5001,
            CONF_PASSWORD: "old-password",
        },
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == "1.1.1.1"
    assert entry.data[CONF_PORT] == 1234
    assert entry.data[CONF_PASSWORD] == USER_INPUT[CONF_PASSWORD]


@pytest.mark.parametrize("gateway_id", [None])
@pytest.mark.usefixtures("mock_controller")
async def test_gateway_without_id(hass: HomeAssistant) -> None:
    """Test a gateway without a hardware address is matched on its address."""
    MockConfigEntry(domain=DOMAIN, data=USER_INPUT).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_uses_shared_session(hass: HomeAssistant) -> None:
    """Test the library gets Home Assistant's shared aiohttp session."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with patch(
        "homeassistant.components.duotecno.config_flow.PyDuotecno", autospec=True
    ) as mock_controller:
        mock_controller.return_value.gateway_id = GATEWAY_ID
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == GATEWAY_ID
    mock_controller.assert_called_once_with(session=async_get_clientsession(hass))


@pytest.mark.usefixtures("mock_controller")
async def test_entry_without_gateway_id(hass: HomeAssistant) -> None:
    """Test an entry without a gateway id is matched on its address and updated."""
    entry = MockConfigEntry(
        domain=DOMAIN, data={**USER_INPUT, CONF_PASSWORD: "old-password"}
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_PASSWORD] == USER_INPUT[CONF_PASSWORD]


@pytest.mark.usefixtures("mock_controller")
async def test_other_gateway_at_old_address(hass: HomeAssistant) -> None:
    """Test a gateway is added at an address a known other gateway used."""
    MockConfigEntry(domain=DOMAIN, unique_id="185649", data=USER_INPUT).add_to_hass(
        hass
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == GATEWAY_ID
