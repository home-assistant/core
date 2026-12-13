"""Test the Motionblinds cover platform."""

from collections.abc import Generator
from unittest.mock import AsyncMock, Mock, patch

from motionblinds import DEVICE_TYPES_GATEWAY, BlindType
from motionblinds.motion_blinds import DEVICE_TYPE_BLIND
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverEntityCapabilityAttribute,
    CoverEntityStateAttribute,
    CoverService,
    CoverServiceArgument,
)
from homeassistant.components.motion_blinds.const import DEFAULT_INTERFACE, DOMAIN
from homeassistant.const import CONF_API_KEY, CONF_HOST, TargetKey
from homeassistant.core import HomeAssistant

TEST_HOST = "1.2.3.4"
TEST_API_KEY = "12ab345c-d67e-8f"
TEST_GATEWAY_MAC = "abcdefghijkl"
TEST_BLIND_MAC = "abcdefghijkl0001"


@pytest.fixture(name="blind_type")
def blind_type_fixture() -> BlindType:
    """Return the type of the mocked blind."""
    return BlindType.VenetianBlind


@pytest.fixture(name="max_angle")
def max_angle_fixture() -> int:
    """Return the rotation range of the slats of the mocked blind."""
    return 180


@pytest.fixture(name="mock_blind")
def mock_blind_fixture(blind_type: BlindType, max_angle: int) -> Mock:
    """Return a mocked blind."""
    blind = Mock()
    blind.mac = TEST_BLIND_MAC
    blind.device_type = DEVICE_TYPE_BLIND
    blind.type = blind_type
    blind.blind_type = blind_type.name
    blind.wireless_name = "RF"
    blind.battery_voltage = 0
    blind.limit_status = "Limit2Detected"
    blind.position = 100
    blind.angle = 90
    blind.max_angle = max_angle
    blind.RSSI = -50
    return blind


@pytest.fixture(name="mock_gateway", autouse=True)
def mock_gateway_fixture(mock_blind: Mock) -> Generator[Mock]:
    """Mock the connection to a Motion gateway with a single blind."""
    gateway = Mock()
    gateway.mac = TEST_GATEWAY_MAC
    gateway.device_type = DEVICE_TYPES_GATEWAY[0]
    gateway.firmware = "1.0.0"
    gateway.protocol = "1.0"
    gateway.device_list = {TEST_BLIND_MAC: mock_blind}
    gateway.blind_type_list = {TEST_BLIND_MAC: mock_blind.type.value}
    mock_blind._gateway = gateway

    with (
        patch(
            "homeassistant.components.motion_blinds.coordinator.UPDATE_DELAY_BLIND", 0
        ),
        patch(
            "homeassistant.components.motion_blinds.AsyncMotionMulticast"
        ) as multicast_class,
        patch(
            "homeassistant.components.motion_blinds.ConnectMotionGateway"
        ) as connect_class,
    ):
        multicast_class.return_value.Start_listen = AsyncMock()
        connect = connect_class.return_value
        connect.async_check_interface = AsyncMock(return_value=DEFAULT_INTERFACE)
        connect.async_connect_gateway = AsyncMock(return_value=True)
        connect.gateway_device = gateway
        yield gateway


async def _setup(hass: HomeAssistant) -> None:
    """Set up the Motionblinds integration."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=TEST_GATEWAY_MAC,
        data={CONF_HOST: TEST_HOST, CONF_API_KEY: TEST_API_KEY},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    (
        "max_angle",
        "open_tilt_position",
        "closed_tilt_positions",
        "tilt_end_angle",
        "open_angle",
    ),
    [
        pytest.param(180, 50, [0, 100], 90, 90, id="180-degrees"),
        pytest.param(90, 100, [0], 0, 0, id="90-degrees"),
    ],
)
async def test_tilt(
    hass: HomeAssistant,
    mock_blind: Mock,
    open_tilt_position: int,
    closed_tilt_positions: list[int],
    tilt_end_angle: int,
    open_angle: int,
) -> None:
    """Test the tilt of a blind follows the rotation range of its slats."""
    entity_id = "cover.venetianblind_0001"
    await _setup(hass)

    state = hass.states.get(entity_id)
    assert state is not None
    attributes = state.attributes
    assert attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 50
    assert (
        attributes[CoverEntityCapabilityAttribute.OPEN_TILT_POSITION]
        == open_tilt_position
    )
    assert (
        attributes[CoverEntityCapabilityAttribute.CLOSED_TILT_POSITIONS]
        == closed_tilt_positions
    )
    assert attributes[CoverEntityCapabilityAttribute.TILT_START_ANGLE] == -90
    assert attributes[CoverEntityCapabilityAttribute.TILT_END_ANGLE] == tilt_end_angle

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN_TILT,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_blind.Set_angle.assert_called_once_with(open_angle)
    mock_blind.Set_angle.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE_TILT,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_blind.Set_angle.assert_called_once_with(180)
    mock_blind.Set_angle.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_TILT_POSITION,
        {TargetKey.ENTITY_ID: entity_id, CoverServiceArgument.TILT_POSITION: 25},
        blocking=True,
    )
    mock_blind.Set_angle.assert_called_once_with(135)


@pytest.mark.parametrize("angle", [0, 180])
async def test_close_tilt_already_closed(
    hass: HomeAssistant, mock_blind: Mock, angle: int
) -> None:
    """Test closed slats that rotate 180 degrees are left where they are."""
    mock_blind.angle = angle
    await _setup(hass)

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE_TILT,
        {TargetKey.ENTITY_ID: "cover.venetianblind_0001"},
        blocking=True,
    )
    mock_blind.Set_angle.assert_not_called()


async def test_close_tilt_while_moving(hass: HomeAssistant, mock_blind: Mock) -> None:
    """Test closing the slats while they are opening from a closed position.

    The blind still reports the closed angle it started from, the close
    command should not be skipped.
    """
    entity_id = "cover.venetianblind_0001"
    mock_blind.angle = 180
    await _setup(hass)

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN_TILT,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_blind.Set_angle.assert_called_once_with(90)
    mock_blind.Set_angle.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE_TILT,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_blind.Set_angle.assert_called_once_with(180)


@pytest.mark.parametrize("blind_type", [BlindType.WoodShutter])
async def test_tilt_only(hass: HomeAssistant, mock_blind: Mock) -> None:
    """Test a tilt only blind is closed at tilt 0 and open at tilt 100."""
    entity_id = "cover.woodshutter_0001"
    await _setup(hass)

    state = hass.states.get(entity_id)
    assert state is not None
    attributes = state.attributes
    assert attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 0
    assert attributes[CoverEntityCapabilityAttribute.OPEN_TILT_POSITION] == 100
    assert attributes[CoverEntityCapabilityAttribute.CLOSED_TILT_POSITIONS] == [0]
    assert CoverEntityCapabilityAttribute.TILT_START_ANGLE not in attributes
    assert CoverEntityCapabilityAttribute.TILT_END_ANGLE not in attributes

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN_TILT,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_blind.Open.assert_called_once_with()
