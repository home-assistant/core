"""Test setting up the Rainforest Eagle integration."""

from datetime import timedelta

import aiohttp
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.core import HomeAssistant

HTTPS_URL = "https://192.168.1.55/cgi-bin/post_manager"
HTTP_URL = "http://192.168.1.55/cgi-bin/post_manager"

DEVICE_QUERY = """
<Device>
  <DeviceDetails>
    <HardwareAddress>mock-hw-address</HardwareAddress>
    <ConnectionStatus>Connected</ConnectionStatus>
  </DeviceDetails>
  <Components><Component><Variables>
    <Variable>
      <Name>zigbee:InstantaneousDemand</Name><Value>1.152000</Value>
    </Variable>
    <Variable>
      <Name>zigbee:CurrentSummationDelivered</Name><Value>45251.285000</Value>
    </Variable>
  </Variables></Component></Components>
</Device>
"""


@pytest.mark.parametrize(
    ("https_response", "expected_urls"),
    [
        pytest.param({"text": DEVICE_QUERY}, [HTTPS_URL, HTTPS_URL], id="https"),
        pytest.param(
            {"exc": aiohttp.ClientConnectionError()},
            [HTTPS_URL, HTTP_URL, HTTP_URL],
            id="http",
        ),
    ],
)
async def test_protocol(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    config_entry_200: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    https_response: dict[str, str | Exception],
    expected_urls: list[str],
) -> None:
    """Test polling keeps using the protocol the gateway answered on."""
    aioclient_mock.post(HTTPS_URL, **https_response)
    aioclient_mock.post(HTTP_URL, text=DEVICE_QUERY)

    assert await hass.config_entries.async_setup(config_entry_200.entry_id)
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.eagle_200_power_demand").state == "1.152000"
    assert [str(call[1]) for call in aioclient_mock.mock_calls] == expected_urls
