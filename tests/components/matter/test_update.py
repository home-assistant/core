"""Test Matter number entities."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock

from chip.clusters import Objects as clusters
from chip.clusters.ClusterObjects import ClusterAttributeDescriptor
from freezegun.api import FrozenDateTimeFactory
from matter_server.client.models.node import MatterNode
from matter_server.common.errors import UpdateCheckError, UpdateError
from matter_server.common.models import MatterSoftwareVersion, UpdateSource
import pytest
from pytest_homeassistant.common import (
    async_fire_time_changed,
    async_mock_restore_state_shutdown_restart,
    mock_restore_cache_with_extra_data,
)
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.homeassistant import (
    DOMAIN as HA_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.matter.update import SCAN_INTERVAL
from homeassistant.components.update import (
    DOMAIN as UPDATE_DOMAIN,
    UpdateService,
    UpdateServiceArgument,
)
from homeassistant.const import STATE_OFF, STATE_ON, CommonServiceArgument, TargetKey
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.restore_state import STORAGE_KEY as RESTORE_STATE_KEY
from homeassistant.setup import async_setup_component

from .common import (
    set_node_attribute,
    setup_integration_with_node_fixture,
    trigger_subscription_callback,
)

TEST_SOFTWARE_VERSION = MatterSoftwareVersion(
    vid=65521,
    pid=32768,
    software_version=2,
    software_version_string="v2.0",
    firmware_information="",
    min_applicable_software_version=0,
    max_applicable_software_version=1,
    release_notes_url="http://home-assistant.io/non-existing-product",
    update_source=UpdateSource.LOCAL,
)


def set_node_attribute_typed(
    node: MatterNode,
    endpoint: int,
    attribute: ClusterAttributeDescriptor,
    value: Any,
) -> None:
    """Set a node attribute."""
    set_node_attribute(
        node, endpoint, attribute.cluster_id, attribute.attribute_id, value
    )


@pytest.fixture(name="check_node_update")
async def check_node_update_fixture(matter_client: MagicMock) -> AsyncMock:
    """Fixture to check for node updates."""
    matter_client.check_node_update = AsyncMock(return_value=None)
    return matter_client.check_node_update


@pytest.fixture(name="update_node")
async def update_node_fixture(matter_client: MagicMock) -> AsyncMock:
    """Fixture to install update."""
    matter_client.update_node = AsyncMock(return_value=None)
    return matter_client.update_node


@pytest.mark.parametrize("node_fixture", ["mock_dimmable_light"])
async def test_update_entity(
    hass: HomeAssistant,
    matter_client: MagicMock,
    check_node_update: AsyncMock,
    matter_node: MatterNode,
) -> None:
    """Test update entity exists and update check got made."""
    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_OFF

    assert matter_client.check_node_update.call_count == 1


@pytest.mark.parametrize("node_fixture", ["mock_dimmable_light"])
async def test_update_check_service(
    hass: HomeAssistant,
    matter_client: MagicMock,
    check_node_update: AsyncMock,
    matter_node: MatterNode,
) -> None:
    """Test check device update through service call."""
    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_OFF
    assert state.attributes.get("installed_version") == "v1.0"

    await async_setup_component(hass, HA_DOMAIN, {})

    check_node_update.return_value = MatterSoftwareVersion(
        vid=65521,
        pid=32768,
        software_version=2,
        software_version_string="v2.0",
        firmware_information="",
        min_applicable_software_version=0,
        max_applicable_software_version=1,
        release_notes_url="http://home-assistant.io/non-existing-product",
        update_source=UpdateSource.LOCAL,
    )

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {
            CommonServiceArgument.ENTITY_ID: "update.mock_dimmable_light_firmware",
        },
        blocking=True,
    )

    assert matter_client.check_node_update.call_count == 2

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_ON
    assert state.attributes.get("latest_version") == "v2.0"
    assert (
        state.attributes.get("release_url")
        == "http://home-assistant.io/non-existing-product"
    )


@pytest.mark.parametrize("node_fixture", ["mock_dimmable_light"])
async def test_update_check_with_same_version_string(
    hass: HomeAssistant,
    matter_client: MagicMock,
    check_node_update: AsyncMock,
    matter_node: MatterNode,
) -> None:
    """Test update detection when versions share the same display string."""
    set_node_attribute_typed(
        matter_node,
        0,
        clusters.BasicInformation.Attributes.SoftwareVersion,
        115,
    )
    set_node_attribute_typed(
        matter_node,
        0,
        clusters.BasicInformation.Attributes.SoftwareVersionString,
        "1.1.5",
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_OFF
    assert state.attributes.get("installed_version") == "1.1.5"

    await async_setup_component(hass, HA_DOMAIN, {})

    check_node_update.return_value = MatterSoftwareVersion(
        vid=65521,
        pid=32768,
        software_version=1150,
        software_version_string="1.1.5",
        firmware_information="",
        min_applicable_software_version=0,
        max_applicable_software_version=115,
        release_notes_url="http://home-assistant.io/non-existing-product",
        update_source=UpdateSource.LOCAL,
    )

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {
            CommonServiceArgument.ENTITY_ID: "update.mock_dimmable_light_firmware",
        },
        blocking=True,
    )

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_ON
    assert state.attributes.get("installed_version") == "1.1.5"
    assert state.attributes.get("latest_version") == "1.1.5 (1150)"
    assert (
        state.attributes.get("release_url")
        == "http://home-assistant.io/non-existing-product"
    )

    check_node_update.return_value = None

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {
            CommonServiceArgument.ENTITY_ID: "update.mock_dimmable_light_firmware",
        },
        blocking=True,
    )

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_OFF
    assert state.attributes.get("latest_version") == "1.1.5"
    assert state.attributes.get("release_url") is None


@pytest.mark.parametrize(
    ("update_source", "expected_source_warning"),
    [
        (UpdateSource.MAIN_NET_DCL, []),
        (
            UpdateSource.LOCAL,
            [
                {
                    "severity": "warning",
                    "message": (
                        "Update provided by local. Installing this update is at"
                        " your own risk and you may run into unexpected problems"
                        " such as the need to re-add and factory reset your device."
                    ),
                }
            ],
        ),
        (
            UpdateSource.TEST_NET_DCL,
            [
                {
                    "severity": "warning",
                    "message": (
                        "Update provided by test-net-dcl. Installing this update is"
                        " at your own risk and you may run into unexpected problems"
                        " such as the need to re-add and factory reset your device."
                    ),
                }
            ],
        ),
    ],
)
@pytest.mark.parametrize("node_fixture", ["mock_dimmable_light"])
async def test_release_notes(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    check_node_update: AsyncMock,
    matter_node: MatterNode,
    update_source: UpdateSource,
    expected_source_warning: list[dict[str, str]],
) -> None:
    """Test the release notes messages."""
    entity_id = "update.mock_dimmable_light_firmware"
    ws_client = await hass_ws_client(hass)

    # No messages while no update is available
    await ws_client.send_json(
        {"id": 1, "type": "update/release_notes", "entity_id": entity_id}
    )
    result = await ws_client.receive_json()
    assert result["success"] is True
    assert result["result"] == {"release_notes": None, "messages": []}

    check_node_update.return_value = MatterSoftwareVersion(
        vid=65521,
        pid=32768,
        software_version=2,
        software_version_string="v2.0",
        firmware_information="",
        min_applicable_software_version=0,
        max_applicable_software_version=1,
        release_notes_url="http://home-assistant.io/non-existing-product",
        update_source=update_source,
    )
    await async_setup_component(hass, HA_DOMAIN, {})
    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert hass.states.get(entity_id).state == STATE_ON

    await ws_client.send_json(
        {"id": 2, "type": "update/release_notes", "entity_id": entity_id}
    )
    result = await ws_client.receive_json()
    assert result["success"] is True
    assert result["result"] == {
        "release_notes": None,
        "messages": [
            *expected_source_warning,
            {
                "severity": "warning",
                "message": (
                    "Do not restart, remove power from, or otherwise interrupt the"
                    " device while the update is in progress."
                ),
            },
            {
                "severity": "info",
                "message": (
                    "The update process can take a while, especially for battery"
                    " powered devices. Please be patient and wait until the update"
                    " process is fully completed. The device may restart during the"
                    " update process and be unavailable for several minutes."
                ),
            },
        ],
    }


@pytest.mark.parametrize("node_fixture", ["mock_dimmable_light"])
async def test_update_check_with_same_numeric_version(
    hass: HomeAssistant,
    matter_client: MagicMock,
    check_node_update: AsyncMock,
    matter_node: MatterNode,
) -> None:
    """Test update detection when numeric version is unchanged."""
    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_OFF
    assert state.attributes.get("installed_version") == "v1.0"

    await async_setup_component(hass, HA_DOMAIN, {})

    check_node_update.return_value = MatterSoftwareVersion(
        vid=65521,
        pid=32768,
        software_version=1,
        software_version_string="1.0.0",
        firmware_information="",
        min_applicable_software_version=0,
        max_applicable_software_version=1,
        release_notes_url="http://home-assistant.io/non-existing-product",
        update_source=UpdateSource.LOCAL,
    )

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {
            CommonServiceArgument.ENTITY_ID: "update.mock_dimmable_light_firmware",
        },
        blocking=True,
    )

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_OFF
    assert state.attributes.get("installed_version") == "v1.0"
    assert state.attributes.get("latest_version") == "v1.0"


@pytest.mark.parametrize("node_fixture", ["mock_dimmable_light"])
async def test_update_info_kept_when_still_applicable(
    hass: HomeAssistant,
    matter_client: MagicMock,
    check_node_update: AsyncMock,
    update_node: AsyncMock,
    matter_node: MatterNode,
) -> None:
    """Test a still applicable update is kept when the device updates itself."""
    await async_setup_component(hass, HA_DOMAIN, {})

    check_node_update.return_value = MatterSoftwareVersion(
        vid=65521,
        pid=32768,
        software_version=3,
        software_version_string="v3.0",
        firmware_information="",
        min_applicable_software_version=0,
        max_applicable_software_version=2,
        release_notes_url="http://home-assistant.io/non-existing-product",
        update_source=UpdateSource.LOCAL,
    )

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {
            CommonServiceArgument.ENTITY_ID: "update.mock_dimmable_light_firmware",
        },
        blocking=True,
    )

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.attributes.get("latest_version") == "v3.0"
    assert (
        state.attributes.get("release_url")
        == "http://home-assistant.io/non-existing-product"
    )

    set_node_attribute_typed(
        matter_node,
        0,
        clusters.BasicInformation.Attributes.SoftwareVersion,
        2,
    )
    set_node_attribute_typed(
        matter_node,
        0,
        clusters.BasicInformation.Attributes.SoftwareVersionString,
        "v2.0",
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_ON
    assert state.attributes.get("installed_version") == "v2.0"
    assert state.attributes.get("latest_version") == "v3.0"
    assert (
        state.attributes.get("release_url")
        == "http://home-assistant.io/non-existing-product"
    )

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {
            TargetKey.ENTITY_ID: "update.mock_dimmable_light_firmware",
        },
        blocking=True,
    )

    assert update_node.call_count == 1
    assert update_node.call_args[1]["software_version"] == 3


@pytest.mark.parametrize("node_fixture", ["mock_dimmable_light"])
async def test_update_info_reset_when_device_catches_up(
    hass: HomeAssistant,
    matter_client: MagicMock,
    check_node_update: AsyncMock,
    update_node: AsyncMock,
    matter_node: MatterNode,
) -> None:
    """Test cached update info is reset when the device reaches that version."""
    await async_setup_component(hass, HA_DOMAIN, {})

    check_node_update.return_value = MatterSoftwareVersion(
        vid=65521,
        pid=32768,
        software_version=3,
        software_version_string="v3.0",
        firmware_information="",
        min_applicable_software_version=0,
        max_applicable_software_version=2,
        release_notes_url="http://home-assistant.io/non-existing-product",
        update_source=UpdateSource.LOCAL,
    )

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {
            CommonServiceArgument.ENTITY_ID: "update.mock_dimmable_light_firmware",
        },
        blocking=True,
    )

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.attributes.get("latest_version") == "v3.0"

    set_node_attribute_typed(
        matter_node,
        0,
        clusters.BasicInformation.Attributes.SoftwareVersion,
        3,
    )
    set_node_attribute_typed(
        matter_node,
        0,
        clusters.BasicInformation.Attributes.SoftwareVersionString,
        "v3.0",
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_OFF
    assert state.attributes.get("installed_version") == "v3.0"
    assert state.attributes.get("latest_version") == "v3.0"
    assert state.attributes.get("release_url") is None

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {
            TargetKey.ENTITY_ID: "update.mock_dimmable_light_firmware",
            UpdateServiceArgument.VERSION: "v3.0",
        },
        blocking=True,
    )

    # The cached update was cleared when the device caught up, so the
    # requested version string is passed through instead of the cached
    # integer version.
    assert update_node.call_count == 1
    assert update_node.call_args[1]["software_version"] == "v3.0"


@pytest.mark.parametrize(
    ("device_software_version", "device_software_version_string"),
    [
        pytest.param(2, "v2.0", id="device_reaches_cached_version"),
        pytest.param(3, "v3.0", id="device_passes_cached_version"),
    ],
)
@pytest.mark.parametrize("node_fixture", ["mock_dimmable_light"])
async def test_update_poll_ignores_stale_cached_update(
    hass: HomeAssistant,
    matter_client: MagicMock,
    check_node_update: AsyncMock,
    matter_node: MatterNode,
    device_software_version: int,
    device_software_version_string: str,
) -> None:
    """Test a poll returning a superseded update does not resurrect it."""
    await async_setup_component(hass, HA_DOMAIN, {})

    check_node_update.return_value = MatterSoftwareVersion(
        vid=65521,
        pid=32768,
        software_version=2,
        software_version_string="v2.0",
        firmware_information="",
        min_applicable_software_version=0,
        max_applicable_software_version=1,
        release_notes_url="http://home-assistant.io/non-existing-product",
        update_source=UpdateSource.LOCAL,
    )

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {
            CommonServiceArgument.ENTITY_ID: "update.mock_dimmable_light_firmware",
        },
        blocking=True,
    )

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_ON
    assert state.attributes.get("latest_version") == "v2.0"
    assert (
        state.attributes.get("release_url")
        == "http://home-assistant.io/non-existing-product"
    )

    set_node_attribute_typed(
        matter_node,
        0,
        clusters.BasicInformation.Attributes.SoftwareVersion,
        device_software_version,
    )
    set_node_attribute_typed(
        matter_node,
        0,
        clusters.BasicInformation.Attributes.SoftwareVersionString,
        device_software_version_string,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_OFF
    assert state.attributes.get("installed_version") == device_software_version_string
    assert state.attributes.get("latest_version") == device_software_version_string
    assert state.attributes.get("release_url") is None

    # The server can keep returning the cached update after the device
    # updated itself outside Home Assistant.
    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {
            CommonServiceArgument.ENTITY_ID: "update.mock_dimmable_light_firmware",
        },
        blocking=True,
    )

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_OFF
    assert state.attributes.get("installed_version") == device_software_version_string
    assert state.attributes.get("latest_version") == device_software_version_string
    assert state.attributes.get("release_url") is None


@pytest.mark.parametrize("node_fixture", ["mock_dimmable_light"])
async def test_latest_version_synced_with_separate_version_reports(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test latest_version is synced when version attributes arrive separately."""
    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.attributes.get("latest_version") == "v1.0"

    set_node_attribute_typed(
        matter_node,
        0,
        clusters.BasicInformation.Attributes.SoftwareVersion,
        2,
    )
    await trigger_subscription_callback(hass, matter_client)

    set_node_attribute_typed(
        matter_node,
        0,
        clusters.BasicInformation.Attributes.SoftwareVersionString,
        "v2.0",
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.attributes.get("installed_version") == "v2.0"
    assert state.attributes.get("latest_version") == "v2.0"


@pytest.mark.parametrize("node_fixture", ["mock_dimmable_light"])
async def test_cached_update_latest_version_reformatted_on_separate_string_report(
    hass: HomeAssistant,
    matter_client: MagicMock,
    check_node_update: AsyncMock,
    matter_node: MatterNode,
) -> None:
    """Test latest_version is reformatted when the string arrives separately."""
    await async_setup_component(hass, HA_DOMAIN, {})

    check_node_update.return_value = MatterSoftwareVersion(
        vid=65521,
        pid=32768,
        software_version=3,
        software_version_string="v2.0",
        firmware_information="",
        min_applicable_software_version=0,
        max_applicable_software_version=2,
        release_notes_url="http://home-assistant.io/non-existing-product",
        update_source=UpdateSource.LOCAL,
    )

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {
            CommonServiceArgument.ENTITY_ID: "update.mock_dimmable_light_firmware",
        },
        blocking=True,
    )

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.attributes.get("latest_version") == "v2.0"

    set_node_attribute_typed(
        matter_node,
        0,
        clusters.BasicInformation.Attributes.SoftwareVersion,
        2,
    )
    await trigger_subscription_callback(hass, matter_client)

    set_node_attribute_typed(
        matter_node,
        0,
        clusters.BasicInformation.Attributes.SoftwareVersionString,
        "v2.0",
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_ON
    assert state.attributes.get("installed_version") == "v2.0"
    assert state.attributes.get("latest_version") == "v2.0 (3)"
    assert (
        state.attributes.get("release_url")
        == "http://home-assistant.io/non-existing-product"
    )


@pytest.mark.parametrize("node_fixture", ["mock_dimmable_light"])
async def test_cached_update_kept_when_installed_version_unknown(
    hass: HomeAssistant,
    matter_client: MagicMock,
    check_node_update: AsyncMock,
    matter_node: MatterNode,
) -> None:
    """Test a cached update is kept when the numeric installed version is unknown."""
    await async_setup_component(hass, HA_DOMAIN, {})

    check_node_update.return_value = MatterSoftwareVersion(
        vid=65521,
        pid=32768,
        software_version=3,
        software_version_string="v3.0",
        firmware_information="",
        min_applicable_software_version=0,
        max_applicable_software_version=2,
        release_notes_url="http://home-assistant.io/non-existing-product",
        update_source=UpdateSource.LOCAL,
    )

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {
            CommonServiceArgument.ENTITY_ID: "update.mock_dimmable_light_firmware",
        },
        blocking=True,
    )

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.attributes.get("latest_version") == "v3.0"

    set_node_attribute_typed(
        matter_node,
        0,
        clusters.BasicInformation.Attributes.SoftwareVersion,
        None,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_ON
    assert state.attributes.get("latest_version") == "v3.0"
    assert (
        state.attributes.get("release_url")
        == "http://home-assistant.io/non-existing-product"
    )


@pytest.mark.parametrize(
    ("update_state", "expected_in_progress"),
    [
        pytest.param(None, False, id="none"),
        pytest.param(
            clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum.kUnknown,
            False,
            id="unknown",
        ),
        pytest.param(
            clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum.kIdle,
            False,
            id="idle",
        ),
        pytest.param(
            clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum.kQuerying,
            True,
            id="querying",
        ),
        pytest.param(
            clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum.kDelayedOnQuery,
            True,
            id="delayed_on_query",
        ),
        pytest.param(
            clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum.kDownloading,
            True,
            id="downloading",
        ),
        pytest.param(
            clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum.kApplying,
            True,
            id="applying",
        ),
        pytest.param(
            clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum.kDelayedOnApply,
            True,
            id="delayed_on_apply",
        ),
        pytest.param(
            clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum.kRollingBack,
            True,
            id="rolling_back",
        ),
        pytest.param(
            clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum.kDelayedOnUserConsent,
            True,
            id="delayed_on_user_consent",
        ),
        pytest.param(
            clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum.kUnknownEnumValue,
            False,
            id="unknown_enum_value",
        ),
    ],
)
@pytest.mark.parametrize("node_fixture", ["mock_dimmable_light"])
async def test_update_in_progress_state(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    update_state: clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum | None,
    expected_in_progress: bool,
) -> None:
    """Test the in progress state follows the device update state."""
    set_node_attribute_typed(
        matter_node,
        0,
        clusters.OtaSoftwareUpdateRequestor.Attributes.UpdateState,
        update_state,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.attributes["in_progress"] is expected_in_progress


@pytest.mark.parametrize("node_fixture", ["mock_dimmable_light"])
async def test_update_install(
    hass: HomeAssistant,
    matter_client: MagicMock,
    check_node_update: AsyncMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test device update with Matter attribute changes influence progress."""
    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_OFF
    assert state.attributes.get("installed_version") == "v1.0"

    check_node_update.return_value = MatterSoftwareVersion(
        vid=65521,
        pid=32768,
        software_version=2,
        software_version_string="v2.0",
        firmware_information="",
        min_applicable_software_version=0,
        max_applicable_software_version=1,
        release_notes_url="http://home-assistant.io/non-existing-product",
        update_source=UpdateSource.LOCAL,
    )

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert matter_client.check_node_update.call_count == 2

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_ON
    assert state.attributes.get("latest_version") == "v2.0"
    assert (
        state.attributes.get("release_url")
        == "http://home-assistant.io/non-existing-product"
    )

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {
            TargetKey.ENTITY_ID: "update.mock_dimmable_light_firmware",
        },
        blocking=True,
    )

    set_node_attribute_typed(
        matter_node,
        0,
        clusters.OtaSoftwareUpdateRequestor.Attributes.UpdateState,
        clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum.kDownloading,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_ON
    assert state.attributes["in_progress"] is True
    assert state.attributes["update_percentage"] is None

    set_node_attribute_typed(
        matter_node,
        0,
        clusters.OtaSoftwareUpdateRequestor.Attributes.UpdateStateProgress,
        50,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_ON
    assert state.attributes["in_progress"] is True
    assert state.attributes["update_percentage"] == 50

    set_node_attribute_typed(
        matter_node,
        0,
        clusters.OtaSoftwareUpdateRequestor.Attributes.UpdateState,
        clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum.kIdle,
    )
    set_node_attribute_typed(
        matter_node,
        0,
        clusters.BasicInformation.Attributes.SoftwareVersion,
        2,
    )
    set_node_attribute_typed(
        matter_node,
        0,
        clusters.BasicInformation.Attributes.SoftwareVersionString,
        "v2.0",
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state.state == STATE_OFF
    assert state.attributes.get("installed_version") == "v2.0"


@pytest.mark.parametrize("node_fixture", ["mock_dimmable_light"])
async def test_update_install_failure(
    hass: HomeAssistant,
    matter_client: MagicMock,
    check_node_update: AsyncMock,
    update_node: AsyncMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test update entity service call errors."""
    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_OFF
    assert state.attributes.get("installed_version") == "v1.0"

    check_node_update.return_value = MatterSoftwareVersion(
        vid=65521,
        pid=32768,
        software_version=2,
        software_version_string="v2.0",
        firmware_information="",
        min_applicable_software_version=0,
        max_applicable_software_version=1,
        release_notes_url="http://home-assistant.io/non-existing-product",
        update_source=UpdateSource.LOCAL,
    )

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert matter_client.check_node_update.call_count == 2

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_ON
    assert state.attributes.get("latest_version") == "v2.0"
    assert (
        state.attributes.get("release_url")
        == "http://home-assistant.io/non-existing-product"
    )

    update_node.side_effect = UpdateCheckError("Error finding applicable update")

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {
                TargetKey.ENTITY_ID: "update.mock_dimmable_light_firmware",
                UpdateServiceArgument.VERSION: "v3.0",
            },
            blocking=True,
        )

    update_node.side_effect = UpdateError("Error updating node")

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {
                TargetKey.ENTITY_ID: "update.mock_dimmable_light_firmware",
                UpdateServiceArgument.VERSION: "v3.0",
            },
            blocking=True,
        )


@pytest.mark.parametrize("node_fixture", ["mock_dimmable_light"])
async def test_update_state_save_and_restore(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    matter_client: MagicMock,
    check_node_update: AsyncMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test latest update information is retained across reload/restart."""
    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_OFF
    assert state.attributes.get("installed_version") == "v1.0"

    check_node_update.return_value = TEST_SOFTWARE_VERSION

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert matter_client.check_node_update.call_count == 2

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_ON
    assert state.attributes.get("latest_version") == "v2.0"
    await hass.async_block_till_done()
    await async_mock_restore_state_shutdown_restart(hass)

    assert len(hass_storage[RESTORE_STATE_KEY]["data"]) == 1
    state = hass_storage[RESTORE_STATE_KEY]["data"][0]["state"]
    assert state["entity_id"] == "update.mock_dimmable_light_firmware"
    extra_data = hass_storage[RESTORE_STATE_KEY]["data"][0]["extra_data"]

    # Check that the extra data has the format we expect.
    assert extra_data == {
        "software_update": {
            "vid": 65521,
            "pid": 32768,
            "software_version": 2,
            "software_version_string": "v2.0",
            "firmware_information": "",
            "min_applicable_software_version": 0,
            "max_applicable_software_version": 1,
            "release_notes_url": "http://home-assistant.io/non-existing-product",
            "update_source": "local",
        }
    }


async def test_update_state_restore(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    matter_client: MagicMock,
    check_node_update: AsyncMock,
    update_node: AsyncMock,
) -> None:
    """Test latest update information extra data is restored."""
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State(
                    "update.mock_dimmable_light_firmware",
                    STATE_ON,
                    {
                        "auto_update": False,
                        "installed_version": "v1.0",
                        "in_progress": False,
                        "latest_version": "v2.0",
                    },
                ),
                {"software_update": TEST_SOFTWARE_VERSION.as_dict()},
            ),
        ),
    )
    await setup_integration_with_node_fixture(
        hass, "mock_dimmable_light", matter_client
    )

    assert check_node_update.call_count == 0

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_ON
    assert state.attributes.get("latest_version") == "v2.0"

    # The update source warning is based on the restored extra data
    ws_client = await hass_ws_client(hass)
    await ws_client.send_json(
        {
            "id": 1,
            "type": "update/release_notes",
            "entity_id": "update.mock_dimmable_light_firmware",
        }
    )
    result = await ws_client.receive_json()
    assert result["success"] is True
    assert result["result"]["messages"][0] == {
        "severity": "warning",
        "message": (
            "Update provided by local. Installing this update is at your own risk"
            " and you may run into unexpected problems such as the need to re-add"
            " and factory reset your device."
        ),
    }

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {
            TargetKey.ENTITY_ID: "update.mock_dimmable_light_firmware",
        },
        blocking=True,
    )

    # Validate that the integer software version from the extra data is passed
    # to the update_node call.
    assert update_node.call_count == 1
    assert (
        update_node.call_args[1]["software_version"]
        == TEST_SOFTWARE_VERSION.software_version
    )


@pytest.mark.parametrize(
    (
        "restored_installed_version",
        "restored_latest_version",
        "extra_data",
        "override_attributes",
        "expected_installed_version",
    ),
    [
        pytest.param(
            "v0.9",
            "v0.9",
            {"software_update": None},
            None,
            "v1.0",
            id="no_cached_update",
        ),
        pytest.param(
            "v1.0",
            "v2.0",
            {"software_update": TEST_SOFTWARE_VERSION.as_dict()},
            {"0/40/9": 3, "0/40/10": "v3.0"},
            "v3.0",
            id="cached_update_passed",
        ),
    ],
)
async def test_update_state_restore_reconciles_latest_version(
    hass: HomeAssistant,
    matter_client: MagicMock,
    check_node_update: AsyncMock,
    restored_installed_version: str,
    restored_latest_version: str,
    extra_data: dict[str, Any],
    override_attributes: dict[str, Any] | None,
    expected_installed_version: str,
) -> None:
    """Test restored latest_version is reconciled with the installed version."""
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State(
                    "update.mock_dimmable_light_firmware",
                    STATE_ON,
                    {
                        "auto_update": False,
                        "installed_version": restored_installed_version,
                        "in_progress": False,
                        "latest_version": restored_latest_version,
                    },
                ),
                extra_data,
            ),
        ),
    )
    await setup_integration_with_node_fixture(
        hass, "mock_dimmable_light", matter_client, override_attributes
    )

    assert check_node_update.call_count == 0

    state = hass.states.get("update.mock_dimmable_light_firmware")
    assert state
    assert state.state == STATE_OFF
    assert state.attributes.get("installed_version") == expected_installed_version
    assert state.attributes.get("latest_version") == expected_installed_version
    assert state.attributes.get("release_url") is None
