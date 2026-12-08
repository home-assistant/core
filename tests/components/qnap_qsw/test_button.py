"""The sensor tests for the QNAP QSW platform."""

from unittest.mock import patch

from pytest_homeassistant.common import snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .util import (
    SYSTEM_COMMAND_MOCK,
    USERS_VERIFICATION_MOCK,
    async_init_integration,
    init_config_entry,
)


async def test_qnap_buttons(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test buttons."""

    config_entry = init_config_entry(hass)
    with patch("homeassistant.components.qnap_qsw.PLATFORMS", [Platform.BUTTON]):
        await async_init_integration(hass, config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)

    with (
        patch(
            "homeassistant.components.qnap_qsw.QnapQswApi.get_users_verification",
            return_value=USERS_VERIFICATION_MOCK,
        ) as mock_users_verification,
        patch(
            "homeassistant.components.qnap_qsw.QnapQswApi.post_system_command",
            return_value=SYSTEM_COMMAND_MOCK,
        ) as mock_post_system_command,
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.qsw_m408_4c_restart"},
            blocking=True,
        )
        await hass.async_block_till_done()

        mock_users_verification.assert_called_once()
        mock_post_system_command.assert_called_once()
