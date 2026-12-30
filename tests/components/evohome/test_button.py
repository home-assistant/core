"""The tests for the button platform of evohome."""

from collections.abc import Callable, Generator
from unittest.mock import patch

from evohomeasync2 import ControlSystem, exceptions as evo_exc
import pytest
from pytest_homeassistant.common import snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.evohome.const import DOMAIN
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

pytestmark = pytest.mark.usefixtures("button_only", "evohome")


@pytest.fixture
def button_only() -> Generator[None]:
    """Set up only the button platform."""
    with patch("homeassistant.components.evohome.PLATFORMS", [Platform.BUTTON]):
        yield


@pytest.fixture
def registered_button(entity_registry: er.EntityRegistry) -> None:
    """Register the system reset button, as it was before it had a device."""

    entity_registry.async_get_or_create(
        BUTTON_DOMAIN,
        DOMAIN,
        "3432522_reset",
        suggested_object_id="reset_my_home",
    )


@pytest.fixture
def system_button_id(
    tcs: ControlSystem, entity_id: Callable[[Platform, str], str]
) -> str:
    """Return the entity_id of the system reset button."""

    return entity_id(Platform.BUTTON, f"{tcs.id}_reset")


@pytest.fixture
def dhw_button_id(tcs: ControlSystem, entity_id: Callable[[Platform, str], str]) -> str:
    """Return the entity_id of the DHW reset button."""

    assert tcs.hotwater is not None, "Fixture has no DHW zone"

    return entity_id(Platform.BUTTON, f"{tcs.hotwater.id}_reset")


@pytest.fixture
def zone_button_id(
    tcs: ControlSystem, entity_id: Callable[[Platform, str], str]
) -> str:
    """Return the entity_id of the first zone's reset button."""

    return entity_id(Platform.BUTTON, f"{tcs.zones[0].id}_reset")


# in h032585, the zone has the same id as its controller
@pytest.mark.parametrize("install", ["h032585", "sys_006"])
async def test_setup_platform(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the buttons created after setup of evohome."""

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.usefixtures("registered_button")  # is set up before evohome
async def test_registered_entity_id_is_kept(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a button registered before it had a device keeps its entity_id."""

    entry = entity_registry.async_get("button.reset_my_home")
    assert entry is not None
    assert entry.device_id is not None
    assert hass.states.get("button.reset_my_home") is not None
    assert hass.states.get("button.my_home_reset_system") is None


@pytest.mark.parametrize("install", ["default"])
async def test_system_reset_button_press(
    hass: HomeAssistant,
    system_button_id: str,
) -> None:
    """Test ButtonService.PRESS on the system reset button."""

    with patch("evohomeasync2.control_system.ControlSystem.reset") as mock_fcn:
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: system_button_id},
            blocking=True,
        )

        mock_fcn.assert_awaited_once_with()


@pytest.mark.parametrize("install", ["default"])
async def test_zone_reset_button_press(
    hass: HomeAssistant,
    zone_button_id: str,
) -> None:
    """Test ButtonService.PRESS on a zone reset button."""

    with patch("evohomeasync2.zone.Zone.reset") as mock_fcn:
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: zone_button_id},
            blocking=True,
        )

        mock_fcn.assert_awaited_once_with()


@pytest.mark.parametrize("install", ["default"])
async def test_dhw_reset_button_press(
    hass: HomeAssistant,
    dhw_button_id: str,
) -> None:
    """Test ButtonService.PRESS on the DHW reset button."""

    with patch("evohomeasync2.hotwater.HotWater.reset") as mock_fcn:
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: dhw_button_id},
            blocking=True,
        )

        mock_fcn.assert_awaited_once_with()


@pytest.mark.parametrize("install", ["default"])
async def test_button_press_api_call_failed(
    hass: HomeAssistant,
    system_button_id: str,
) -> None:
    """Test ButtonService.PRESS raises HomeAssistantError if the vendor's API call fails."""

    with (
        patch(
            "evohomeasync2.control_system.ControlSystem.reset",
            side_effect=evo_exc.ApiCallFailedError("API call failed"),
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: system_button_id},
            blocking=True,
        )

    assert exc_info.value.translation_key == "api_request_failed"


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.parametrize(
    ("button_fixture", "translation_key"),
    [
        pytest.param("system_button_id", "reset_system_mode", id="system"),
        pytest.param("dhw_button_id", "clear_dhw_override", id="dhw"),
        pytest.param("zone_button_id", "clear_zone_override", id="zone"),
    ],
)
async def test_reset_button_translation_key(
    entity_registry: er.EntityRegistry,
    request: pytest.FixtureRequest,
    button_fixture: str,
    translation_key: str,
) -> None:
    """Test each reset button has the translation_key that its icon is keyed by."""

    entry = entity_registry.async_get(request.getfixturevalue(button_fixture))
    assert entry is not None
    assert entry.translation_key == translation_key
