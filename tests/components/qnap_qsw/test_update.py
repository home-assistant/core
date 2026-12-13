"""The sensor tests for the QNAP QSW platform."""

from unittest.mock import patch

from aioqsw.const import API_ERROR_CODE, API_ERROR_MESSAGE, API_RESULT, API_VERSION
from pytest_homeassistant.common import snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.update import (
    DOMAIN as UPDATE_DOMAIN,
    UpdateEntityStateAttribute,
    UpdateService,
    UpdateServiceArgument,
)
from homeassistant.const import STATE_OFF, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .util import (
    FIRMWARE_UPDATE_CHECK_MOCK,
    USERS_VERIFICATION_MOCK,
    async_init_integration,
    init_config_entry,
)

FIRMWARE_UPDATE_LIVE_MOCK = {
    API_ERROR_CODE: 200,
    API_ERROR_MESSAGE: "OK",
    API_RESULT: "None",
}


async def test_qnap_qsw_update(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test creation of update entities."""

    config_entry = init_config_entry(hass)
    with patch("homeassistant.components.qnap_qsw.PLATFORMS", [Platform.UPDATE]):
        await async_init_integration(hass, config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)

    with (
        patch(
            "homeassistant.components.qnap_qsw.QnapQswApi.get_firmware_update_check",
            return_value=FIRMWARE_UPDATE_CHECK_MOCK,
        ) as mock_firmware_update_check,
        patch(
            "homeassistant.components.qnap_qsw.QnapQswApi.get_users_verification",
            return_value=USERS_VERIFICATION_MOCK,
        ) as mock_users_verification,
        patch(
            "homeassistant.components.qnap_qsw.QnapQswApi.post_firmware_update_live",
            return_value=FIRMWARE_UPDATE_LIVE_MOCK,
        ) as mock_firmware_update_live,
    ):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {
                UpdateServiceArgument.BACKUP: False,
                TargetKey.ENTITY_ID: "update.qsw_m408_4c_firmware",
            },
            blocking=True,
        )

        mock_firmware_update_check.assert_called_once()
        mock_firmware_update_live.assert_called_once()
        mock_users_verification.assert_called()

    update = hass.states.get("update.qsw_m408_4c_firmware")
    assert update is not None
    assert update.state == STATE_OFF
    assert (
        update.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION]
        == FIRMWARE_UPDATE_CHECK_MOCK[API_RESULT][API_VERSION]
    )
    assert (
        update.attributes[UpdateEntityStateAttribute.LATEST_VERSION]
        == FIRMWARE_UPDATE_CHECK_MOCK[API_RESULT][API_VERSION]
    )
    assert update.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
