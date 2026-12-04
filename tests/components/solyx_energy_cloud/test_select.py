"""Tests for the Solyx Energy Cloud select platform."""

from datetime import timedelta
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from solyx_energy_api.exceptions import (
    SolyxEnergyAuthError,
    SolyxEnergyTokenError,
    SolyxEnergyWriteError,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.components.solyx_energy_cloud.const import (
    ATTRIBUTE_OPERATING_MODE,
    DATA_SETTLE_SECONDS,
    DOMAIN,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .const import NYMO_DEVICE_ID


@pytest.mark.parametrize(
    "load_platforms",
    [[Platform.SELECT]],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
) -> None:
    """Test all select entities."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)


@pytest.mark.parametrize(
    "settled_mode", ["MUTED", "DIRECT"], ids=["confirmed", "corrected"]
)
async def test_select_option(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
    mock_solyx_api_client: AsyncMock,
    settled_mode: str,
) -> None:
    """Selecting an operating mode writes it to the cloud and applies optimistically; the settle refresh replaces the state with whatever the cloud actually reports."""
    entity_id = entity_registry.async_get_entity_id(
        SELECT_DOMAIN, DOMAIN, f"{NYMO_DEVICE_ID}-operating_mode"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "direct"

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {TargetKey.ENTITY_ID: entity_id, SelectServiceArgument.OPTION: "muted"},
        blocking=True,
    )
    mock_solyx_api_client.async_set_asset_attribute.assert_awaited_once_with(
        NYMO_DEVICE_ID, ATTRIBUTE_OPERATING_MODE, "MUTED"
    )
    # The new mode shows directly, without waiting for the settle refresh.
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "muted"

    # After the write settles, the actual data is retrieved through the API client.
    assets = mock_solyx_api_client.async_get_assets.return_value
    next(asset for asset in assets if asset["id"] == NYMO_DEVICE_ID)["attributes"][
        "operatingMode"
    ] = {"value": settled_mode}
    freezer.tick(timedelta(seconds=DATA_SETTLE_SECONDS + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_solyx_api_client.async_get_assets.await_count == 2
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == settled_mode.lower()


@pytest.mark.parametrize(
    ("side_effect", "translation_key", "starts_reauth"),
    [
        pytest.param(
            SolyxEnergyWriteError("write failed"),
            "write_failed",
            False,
            id="write_error",
        ),
        pytest.param(
            SolyxEnergyTokenError("token failed"),
            "write_failed",
            False,
            id="token_error",
        ),
        pytest.param(
            SolyxEnergyAuthError("unauthorized"),
            "authentication_failed",
            True,
            id="auth_error",
        ),
    ],
)
async def test_select_option_error(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
    mock_solyx_api_client: AsyncMock,
    side_effect: Exception,
    translation_key: str,
    starts_reauth: bool,
) -> None:
    """A failed write surfaces as an error; auth failures also start reauthentication."""
    entity_id = entity_registry.async_get_entity_id(
        SELECT_DOMAIN, DOMAIN, f"{NYMO_DEVICE_ID}-operating_mode"
    )
    assert entity_id is not None

    mock_solyx_api_client.async_set_asset_attribute.side_effect = side_effect

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {TargetKey.ENTITY_ID: entity_id, SelectServiceArgument.OPTION: "muted"},
            blocking=True,
        )
    assert exc_info.value.translation_key == translation_key
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "direct"

    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)

    # Auth failures start a reauth flow; other write errors do not.
    assert [flow["context"]["source"] for flow in flows] == ["reauth"] * starts_reauth
