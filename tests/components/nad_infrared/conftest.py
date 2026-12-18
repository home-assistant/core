"""Common fixtures for the NAD Infrared tests."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

from infrared_protocols.codes.nad.amplifier import NADAmplifierCode
from infrared_protocols.codes.nad.cd import NADCDCode
from infrared_protocols.codes.nad.tape import NADTapeCode
from infrared_protocols.codes.nad.tuner import NADTunerCode
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.infrared import (
    EMITTER_ENTITY_ID as MOCK_INFRARED_EMITTER_ENTITY_ID,
    RECEIVER_ENTITY_ID as MOCK_INFRARED_RECEIVER_ENTITY_ID,
)
from pytest_homeassistant.components.infrared.common import (
    MockInfraredEmitterEntity,
    MockInfraredReceiverEntity,
)

from homeassistant.components.nad_infrared import PLATFORMS
from homeassistant.components.nad_infrared.const import (
    CONF_DEVICE_TYPE,
    CONF_INFRARED_ENTITY_ID,
    CONF_INFRARED_RECEIVER_ENTITY_ID,
    DEVICE_NAMES,
    DOMAIN,
    NADDeviceType,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant


@pytest.fixture
def device_type(request: pytest.FixtureRequest) -> NADDeviceType:
    """Return the NAD device type to use for the config entry.

    Override with ``@pytest.mark.parametrize("device_type", [...], indirect=True)``.
    """
    return getattr(request, "param", NADDeviceType.RECEIVER)


@pytest.fixture
def has_receiver_entity() -> bool:
    """Return whether the mock config entry has an infrared receiver entity."""
    return False


@pytest.fixture
def mock_config_entry(
    device_type: NADDeviceType, has_receiver_entity: bool
) -> MockConfigEntry:
    """Return a mock config entry."""
    data = {
        CONF_DEVICE_TYPE: device_type,
        CONF_INFRARED_ENTITY_ID: MOCK_INFRARED_EMITTER_ENTITY_ID,
    }
    if has_receiver_entity:
        data[CONF_INFRARED_RECEIVER_ENTITY_ID] = MOCK_INFRARED_RECEIVER_ENTITY_ID

    return MockConfigEntry(
        domain=DOMAIN,
        entry_id="01JTEST0000000000000000000",
        title=DEVICE_NAMES[device_type],
        data=data,
    )


@pytest.fixture
def platforms() -> list[Platform]:
    """Return platforms to set up."""
    return PLATFORMS


@pytest.fixture
def mock_nad_to_command() -> Generator[MagicMock]:
    """Patch ``to_command`` on the NAD code enums to return the code itself.

    This lets tests assert on the code enum value rather than on raw timings.
    """
    with (
        patch.object(
            NADAmplifierCode, "to_command", autospec=True, side_effect=lambda self: self
        ) as mock,
        patch.object(
            NADCDCode, "to_command", autospec=True, side_effect=lambda self: self
        ),
        patch.object(
            NADTapeCode, "to_command", autospec=True, side_effect=lambda self: self
        ),
        patch.object(
            NADTunerCode, "to_command", autospec=True, side_effect=lambda self: self
        ),
    ):
        yield mock


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
    mock_nad_to_command: MagicMock,
    platforms: list[Platform],
) -> MockConfigEntry:
    """Set up the NAD Infrared integration for testing."""
    mock_config_entry.add_to_hass(hass)

    with patch("homeassistant.components.nad_infrared.PLATFORMS", platforms):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    return mock_config_entry
