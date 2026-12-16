"""Conftest for Picnic tests."""

from collections.abc import Awaitable, Callable
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, load_json_object_fixture
from pytest_homeassistant.typing import WebSocketGenerator
from python_picnic_api2.models import Cart, DeliverySummary, Eta, User

from homeassistant.components.picnic import CONF_COUNTRY_CODE, DOMAIN
from homeassistant.components.picnic.const import CONF_PICNIC_DEVICE_ID
from homeassistant.const import CONF_ACCESS_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

ENTITY_ID = "todo.mock_title_shopping_cart"

type SetupDeliveryFixture = Callable[
    [str, tuple[timedelta, timedelta] | None, tuple[timedelta, timedelta]],
    Awaitable[DeliverySummary],
]


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return the default mocked config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_ACCESS_TOKEN: "x-original-picnic-auth-token",
            CONF_COUNTRY_CODE: "NL",
            CONF_PICNIC_DEVICE_ID: "0123456789ABCDEF",
        },
        unique_id="295-6y3-1nf4",
        minor_version=2,
    )


@pytest.fixture
def mock_picnic_api():
    """Return a mocked PicnicAPI client."""
    with patch("homeassistant.components.picnic.PicnicAPI") as mock:
        client = mock.return_value
        client.session.auth_token = "3q29fpwhulzes"
        client.get_cart.return_value = Cart.from_api(
            load_json_object_fixture("picnic/cart.json")
        )
        client.get_user.return_value = User.from_api(
            load_json_object_fixture("picnic/user.json")
        )
        client.get_deliveries.return_value = [
            DeliverySummary.from_api(load_json_object_fixture("picnic/delivery.json"))
        ]
        client.get_delivery_position.return_value = {}
        yield client


@pytest.fixture
def setup_delivery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_picnic_api: MagicMock,
) -> SetupDeliveryFixture:
    """Return a factory to set up the integration with the delivery in a given state."""

    async def _setup(
        status: str,
        eta2: tuple[timedelta, timedelta] | None,
        slot_window: tuple[timedelta, timedelta],
    ) -> DeliverySummary:
        delivery = mock_picnic_api.get_deliveries.return_value[0]
        delivery.status = status
        # delivery_time isn't a modelled field; it lives on the raw payload
        delivery.raw["delivery_time"] = None
        # eta2 is the API's field name for the route-planning ETA
        delivery.eta2 = eta2 and Eta(
            start=(dt_util.utcnow() + eta2[0]).isoformat(),
            end=(dt_util.utcnow() + eta2[1]).isoformat(),
        )
        delivery.slot.window_start = (dt_util.utcnow() + slot_window[0]).isoformat()
        delivery.slot.window_end = (dt_util.utcnow() + slot_window[1]).isoformat()

        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        return delivery

    return _setup


@pytest.fixture
async def init_integration(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_picnic_api: MagicMock
) -> MockConfigEntry:
    """Set up the Picnic integration for testing."""
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    return mock_config_entry


@pytest.fixture
async def get_items(
    hass_ws_client: WebSocketGenerator,
) -> Callable[[], Awaitable[dict[str, str]]]:
    """Fixture to fetch items from the todo websocket."""

    async def get() -> list[dict[str, str]]:
        # Fetch items using To-do platform
        client = await hass_ws_client()
        await client.send_json_auto_id(
            {
                "id": id,
                "type": "todo/item/list",
                "entity_id": ENTITY_ID,
            }
        )
        resp = await client.receive_json()
        assert resp.get("success")
        return resp.get("result", {}).get("items", [])

    return get
