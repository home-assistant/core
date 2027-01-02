"""Tests for the ScreenLogic data update coordinator."""

from copy import deepcopy
from datetime import timedelta
from unittest.mock import DEFAULT, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from screenlogicpy import ScreenLogicGateway

from homeassistant.components.screenlogic.const import DEFAULT_SCAN_INTERVAL
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant

from . import DATA_FULL_CHEM, GATEWAY_DISCOVERY_IMPORT_PATH, stub_async_connect


@pytest.mark.parametrize(
    ("update_method", "data_path", "new_value", "entity_id", "old_state", "new_state"),
    [
        pytest.param(
            "async_get_status",
            ("circuit", 502),
            1,
            "light.pentair_dd_ee_ff_pool_light",
            STATE_OFF,
            STATE_ON,
            id="status",
        ),
        pytest.param(
            "async_get_chemistry",
            ("intellichem", "sensor", "orp_now"),
            700,
            "sensor.pentair_dd_ee_ff_orp_now",
            "0",
            "700",
            id="chemistry",
        ),
    ],
)
async def test_poll_corrects_missed_push(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    update_method: str,
    data_path: tuple[str | int, ...],
    new_value: int,
    entity_id: str,
    old_state: str,
    new_state: str,
) -> None:
    """Test a change without a push message is picked up by the next poll."""
    data = deepcopy(DATA_FULL_CHEM)

    def stub_connect(*args, **kwargs):
        return stub_async_connect(data, *args, **kwargs)

    mock_config_entry.add_to_hass(hass)

    with (
        patch(GATEWAY_DISCOVERY_IMPORT_PATH, return_value={}),
        patch.multiple(
            ScreenLogicGateway,
            async_connect=stub_connect,
            is_connected=True,
            is_client=True,
            _async_connected_request=DEFAULT,
        ),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        assert (state := hass.states.get(entity_id))
        assert state.state == old_state

        def update_data() -> None:
            item = data
            for key in data_path:
                item = item[key]
            item["value"] = new_value

        with patch.object(ScreenLogicGateway, update_method, side_effect=update_data):
            freezer.tick(timedelta(seconds=DEFAULT_SCAN_INTERVAL))
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

        assert (state := hass.states.get(entity_id))
        assert state.state == new_state
