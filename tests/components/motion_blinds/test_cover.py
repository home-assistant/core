"""Test the Motionblinds cover platform."""

from collections.abc import Generator
from unittest.mock import AsyncMock, Mock, patch

from motionblinds import DEVICE_TYPES_GATEWAY, BlindType
from motionblinds.motion_blinds import DEVICE_TYPE_BLIND
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverDeviceClass,
    CoverEntityCapabilityAttribute,
    CoverEntityStateAttribute,
    CoverService,
    CoverServiceArgument,
    CoverState,
)
from homeassistant.components.motion_blinds.const import (
    DEFAULT_INTERFACE,
    DOMAIN,
    MotionBlindsService,
    MotionBlindsServiceArgument,
)
from homeassistant.const import ATTR_DEVICE_CLASS, CONF_API_KEY, CONF_HOST, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import async_update_entity

TEST_HOST = "1.2.3.4"
TEST_API_KEY = "12ab345c-d67e-8f"
TEST_GATEWAY_MAC = "abcdefghijkl"
TEST_BLIND_MAC = "abcdefghijkl0001"


@pytest.fixture(name="blind_type")
def blind_type_fixture() -> BlindType:
    """Return the type of the mocked blind."""
    return BlindType.RollerBlind


@pytest.fixture(name="max_angle")
def max_angle_fixture() -> int:
    """Return the rotation range of the slats of the mocked blind."""
    return 180


@pytest.fixture(name="mock_blind")
def mock_blind_fixture(blind_type: BlindType, max_angle: int) -> Mock:
    """Return a mocked blind which is fully up."""
    blind = Mock()
    blind.mac = TEST_BLIND_MAC
    blind.device_type = DEVICE_TYPE_BLIND
    blind.type = blind_type
    blind.blind_type = blind_type.name
    blind.wireless_name = "RF"
    blind.battery_voltage = 0
    blind.limit_status = "Limit2Detected"
    blind.position = 0
    blind.angle = 0
    blind.max_angle = max_angle
    blind.RSSI = -50
    return blind


@pytest.fixture(name="mock_connect", autouse=True)
def mock_connect_fixture(mock_blind: Mock) -> Generator[None]:
    """Mock the connection to the Motion gateway."""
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
        yield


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
    ("blind_type", "user_device_class", "inverted"),
    [
        pytest.param(BlindType.RollerBlind, None, False, id="shade"),
        pytest.param(BlindType.Awning, None, True, id="awning"),
        pytest.param(
            BlindType.RollerBlind,
            CoverDeviceClass.AWNING,
            True,
            id="shade-overridden-to-awning",
        ),
        pytest.param(
            BlindType.Awning,
            CoverDeviceClass.SHADE,
            False,
            id="awning-overridden-to-shade",
        ),
    ],
)
async def test_cover_direction(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_blind: Mock,
    blind_type: BlindType,
    user_device_class: CoverDeviceClass | None,
    inverted: bool,
) -> None:
    """Test position and open/close are inverted for an awning.

    The device class set by the user must take precedence over the device
    class derived from the blind type.
    """
    mock_blind.type = blind_type
    mock_blind.blind_type = blind_type.name

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=TEST_GATEWAY_MAC,
        data={CONF_HOST: TEST_HOST, CONF_API_KEY: TEST_API_KEY},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        COVER_DOMAIN, DOMAIN, TEST_BLIND_MAC
    )
    assert entity_id is not None

    if user_device_class is not None:
        # Before the override the direction follows the blind type
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == (CoverState.OPEN if inverted else CoverState.CLOSED)

        entity_registry.async_update_entity(entity_id, device_class=user_device_class)
        await hass.async_block_till_done()

    # The blind is fully up: a shade is open, an awning is retracted (closed)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == (CoverState.CLOSED if inverted else CoverState.OPEN)
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == (
        0 if inverted else 100
    )
    if user_device_class is not None:
        assert state.attributes[ATTR_DEVICE_CLASS] == user_device_class

    # The blind is fully down: a shade is closed, an awning is extended (open)
    mock_blind.position = 100
    await async_update_entity(hass, entity_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == (CoverState.OPEN if inverted else CoverState.CLOSED)
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == (
        100 if inverted else 0
    )

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    open_command = mock_blind.Close if inverted else mock_blind.Open
    close_command = mock_blind.Open if inverted else mock_blind.Close
    open_command.assert_called_once_with()
    close_command.assert_not_called()
    open_command.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    close_command.assert_called_once_with()
    open_command.assert_not_called()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {TargetKey.ENTITY_ID: entity_id, CoverServiceArgument.POSITION: 30},
        blocking=True,
    )
    mock_blind.Set_position.assert_called_once_with(30 if inverted else 70, None, False)
    mock_blind.Set_position.reset_mock()

    await hass.services.async_call(
        DOMAIN,
        MotionBlindsService.SET_ABSOLUTE_POSITION,
        {
            TargetKey.ENTITY_ID: entity_id,
            MotionBlindsServiceArgument.ABSOLUTE_POSITION: 30,
        },
        blocking=True,
    )
    mock_blind.Set_position.assert_called_once_with(30 if inverted else 70, None, False)


@pytest.mark.parametrize("blind_type", [BlindType.VenetianBlind])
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
    mock_blind.angle = 90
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


@pytest.mark.parametrize("blind_type", [BlindType.VenetianBlind])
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


@pytest.mark.parametrize("blind_type", [BlindType.VenetianBlind])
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
    mock_blind.position = 100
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
