"""Tests for Fritz!Tools services."""

from copy import deepcopy
from unittest.mock import MagicMock, PropertyMock, patch

from freezegun.api import FrozenDateTimeFactory
from fritzconnection.core.exceptions import (
    FritzActionError,
    FritzActionFailedError,
    FritzConnectionException,
    FritzServiceError,
)
from probatio import MultipleInvalid
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockUser,
    async_fire_time_changed,
)

from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_READ_ONLY
from homeassistant.components.fritz.const import (
    CONF_ALLOW_MESH_INFO_NON_ADMIN,
    CONF_FEATURE_DEVICE_TRACKING,
    CONF_OLD_DISCOVERY,
    DOMAIN,
    SCAN_INTERVAL,
    MeshRoles,
)
from homeassistant.components.fritz.services import FritzService
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
    UnknownUser,
)
from homeassistant.helpers import device_registry as dr

from .const import (
    MOCK_HOST_ATTRIBUTES_DATA,
    MOCK_MESH_DATA,
    MOCK_SERIAL_NUMBER,
    MOCK_USER_DATA,
)


async def test_setup_services(
    hass: HomeAssistant, fc_class_mock, fh_class_mock
) -> None:
    """Test setup of Fritz!Tools services."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    services = hass.services.async_services_for_domain(DOMAIN)
    assert services
    assert FritzService.SET_GUEST_WIFI_PASSWORD in services
    assert FritzService.DIAL in services


async def test_service_set_guest_wifi_password(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
    fc_class_mock,
    fh_class_mock,
) -> None:
    """Test service set_guest_wifi_password."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert device
    with patch(
        "homeassistant.components.fritz.coordinator.AvmWrapper.async_trigger_set_guest_password"
    ) as mock_async_trigger_set_guest_password:
        await hass.services.async_call(
            DOMAIN, FritzService.SET_GUEST_WIFI_PASSWORD, {"device_id": device.id}
        )
        assert mock_async_trigger_set_guest_password.called


async def test_service_set_guest_wifi_password_unknown_parameter(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test service set_guest_wifi_password with unknown parameter."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert device

    with patch(
        "homeassistant.components.fritz.coordinator.AvmWrapper.async_trigger_set_guest_password",
        side_effect=FritzServiceError("boom"),
    ) as mock_async_trigger_set_guest_password:
        await hass.services.async_call(
            DOMAIN, FritzService.SET_GUEST_WIFI_PASSWORD, {"device_id": device.id}
        )
        assert mock_async_trigger_set_guest_password.called
        assert "HomeAssistantError: Action or parameter unknown" in caplog.text


async def test_service_set_guest_wifi_password_service_not_supported(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test service set_guest_wifi_password with connection error."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert device

    with patch(
        "homeassistant.components.fritz.coordinator.AvmWrapper.async_trigger_set_guest_password",
        side_effect=FritzConnectionException("boom"),
    ) as mock_async_trigger_set_guest_password:
        await hass.services.async_call(
            DOMAIN, FritzService.SET_GUEST_WIFI_PASSWORD, {"device_id": device.id}
        )
        assert mock_async_trigger_set_guest_password.called
        assert "HomeAssistantError: Action not supported" in caplog.text


async def test_service_set_guest_wifi_password_unloaded(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
    fc_class_mock,
    fh_class_mock,
) -> None:
    """Test service set_guest_wifi_password."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert device
    assert await hass.config_entries.async_unload(entry.entry_id)

    with patch(
        "homeassistant.components.fritz.coordinator.AvmWrapper.async_trigger_set_guest_password"
    ) as mock_async_trigger_set_guest_password:
        await hass.services.async_call(
            DOMAIN, FritzService.SET_GUEST_WIFI_PASSWORD, {"device_id": device.id}
        )
        assert not mock_async_trigger_set_guest_password.called
        assert (
            "ServiceValidationError: Failed to perform action"
            ' "set_guest_wifi_password".'
            " Config entry for target not found" in caplog.text
        )


async def test_service_dial(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test service dial."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert device
    with patch(
        "homeassistant.components.fritz.coordinator.AvmWrapper.async_trigger_dial"
    ) as mock_async_trigger_dial:
        await hass.services.async_call(
            DOMAIN,
            FritzService.DIAL,
            {"device_id": device.id, "number": "1234567890", "max_ring_seconds": 10},
        )
        assert mock_async_trigger_dial.called
        assert mock_async_trigger_dial.call_args.kwargs == {"max_ring_seconds": 10}
        assert mock_async_trigger_dial.call_args.args == ("1234567890",)


async def test_service_dial_unknown_parameter(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test service dial with unknown parameters."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert device

    with patch(
        "homeassistant.components.fritz.coordinator.AvmWrapper.async_trigger_dial",
        side_effect=FritzServiceError("boom"),
    ) as mock_async_trigger_dial:
        await hass.services.async_call(
            DOMAIN,
            FritzService.DIAL,
            {"device_id": device.id, "number": "1234567890", "max_ring_seconds": 10},
        )
        assert mock_async_trigger_dial.called
        assert "HomeAssistantError: Action or parameter unknown" in caplog.text


async def test_service_dial_wrong_parameter(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test service dial with unknown parameters."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert device

    with patch(
        "homeassistant.components.fritz.coordinator.AvmWrapper.async_trigger_dial",
    ) as mock_async_trigger_dial:
        with pytest.raises(MultipleInvalid):
            await hass.services.async_call(
                DOMAIN,
                FritzService.DIAL,
                {
                    "device_id": device.id,
                    "number": "1234567890",
                    "max_ring_seconds": "",
                },
            )
        assert not mock_async_trigger_dial.called
    with patch(
        "homeassistant.components.fritz.coordinator.AvmWrapper.async_trigger_dial",
    ) as mock_async_trigger_dial:
        with pytest.raises(MultipleInvalid):
            await hass.services.async_call(
                DOMAIN,
                FritzService.DIAL,
                {
                    "device_id": device.id,
                    "number": "1234567890",
                    "max_ring_seconds": 0,
                },
            )
        assert not mock_async_trigger_dial.called


async def test_service_dial_service_not_supported(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test service dial with connection error."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert device

    with patch(
        "homeassistant.components.fritz.coordinator.AvmWrapper.async_trigger_dial",
        side_effect=FritzConnectionException("boom"),
    ) as mock_async_trigger_dial:
        await hass.services.async_call(
            DOMAIN,
            FritzService.DIAL,
            {"device_id": device.id, "number": "1234567890", "max_ring_seconds": 10},
        )
        assert mock_async_trigger_dial.called
        assert "HomeAssistantError: Action not supported" in caplog.text


async def test_service_dial_failed(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test dial service when the dial help is disabled."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert device

    with patch(
        "homeassistant.components.fritz.coordinator.AvmWrapper.async_trigger_dial",
        side_effect=FritzActionFailedError("boom"),
    ) as mock_async_trigger_dial:
        await hass.services.async_call(
            DOMAIN,
            FritzService.DIAL,
            {"device_id": device.id, "number": "1234567890", "max_ring_seconds": 10},
        )
        assert mock_async_trigger_dial.called
        assert (
            "HomeAssistantError: Failed to dial, check if the"
            " click to dial service of the FRITZ!Box is activated" in caplog.text
        )


async def test_service_dial_unloaded(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test service dial."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert device
    assert await hass.config_entries.async_unload(entry.entry_id)

    with patch(
        "homeassistant.components.fritz.coordinator.AvmWrapper.async_trigger_dial"
    ) as mock_async_trigger_dial:
        await hass.services.async_call(
            DOMAIN,
            FritzService.DIAL,
            {"device_id": device.id, "number": "1234567890", "max_ring_seconds": 10},
        )
        assert not mock_async_trigger_dial.called
        assert (
            "ServiceValidationError: Failed to perform action"
            f' "{FritzService.DIAL}".'
            " Config entry for target not found" in caplog.text
        )


LIVE_HOSTS = [{"source": "live_hosts"}]


@pytest.mark.parametrize(
    ("options", "hosts_fetch_calls", "expected_hosts"),
    [
        pytest.param(
            {CONF_FEATURE_DEVICE_TRACKING: False},
            1,
            LIVE_HOSTS,
            id="no_device_tracking_hosts_fetched",
        ),
        pytest.param(
            {CONF_OLD_DISCOVERY: True},
            0,
            MOCK_HOST_ATTRIBUTES_DATA,
            id="old_discovery_hosts_cached",
        ),
    ],
)
@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_get_mesh_info_service_fetches_on_demand(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    options: dict[str, bool],
    hosts_fetch_calls: int,
    expected_hosts: list[dict[str, str]],
) -> None:
    """Test mesh info is fetched on demand when not collected by device tracking."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA, options=options)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    admin_group = await hass.auth.async_get_group(GROUP_ID_ADMIN)
    admin_user = MockUser(groups=[admin_group]).add_to_hass(hass)
    avm_wrapper = entry.runtime_data
    assert avm_wrapper.mesh_topology_raw is None

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert device

    # Data that differs from the default mock, so a live fetch is recognizable
    live_topology = {"source": "live_topology"}

    with (
        patch.object(
            avm_wrapper.fritz_hosts,
            "get_mesh_topology",
            return_value=live_topology,
        ) as mock_get_mesh_topology,
        patch.object(
            avm_wrapper.fritz_hosts,
            "get_hosts_attributes",
            return_value=LIVE_HOSTS,
        ) as mock_get_hosts_attributes,
    ):
        result = await hass.services.async_call(
            DOMAIN,
            FritzService.GET_MESH_INFO,
            {"device_id": device.id},
            blocking=True,
            return_response=True,
            context=Context(user_id=admin_user.id),
        )

    assert result == {
        "mesh_topology": live_topology,
        "hosts_attributes": expected_hosts,
    }
    mock_get_mesh_topology.assert_called_once()
    assert mock_get_hosts_attributes.call_count == hosts_fetch_calls


@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_get_mesh_info_service_uses_cached_data(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test cached mesh info is returned without a live fetch."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    avm_wrapper = entry.runtime_data
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert device

    # Cached data that differs from what a live fetch would return
    cached_topology = {"source": "cached_topology"}
    cached_hosts = [{"source": "cached_hosts"}]

    with (
        patch.object(
            type(avm_wrapper),
            "mesh_topology_raw",
            new_callable=PropertyMock,
            return_value=cached_topology,
        ),
        patch.object(
            type(avm_wrapper),
            "hosts_attributes_raw",
            new_callable=PropertyMock,
            return_value=cached_hosts,
        ),
        patch.object(
            avm_wrapper.fritz_hosts, "get_mesh_topology"
        ) as mock_get_mesh_topology,
        patch.object(
            avm_wrapper.fritz_hosts, "get_hosts_attributes"
        ) as mock_get_hosts_attributes,
    ):
        result = await hass.services.async_call(
            DOMAIN,
            FritzService.GET_MESH_INFO,
            {"device_id": device.id},
            blocking=True,
            return_response=True,
        )

    assert result == {
        "mesh_topology": cached_topology,
        "hosts_attributes": cached_hosts,
    }
    mock_get_mesh_topology.assert_not_called()
    mock_get_hosts_attributes.assert_not_called()


SCAN_TOPOLOGY = {"source": "scan_topology"}
LIVE_TOPOLOGY = {"source": "live_topology"}


@pytest.mark.parametrize(
    ("scan_topology_side_effect", "expected_topology"),
    [
        pytest.param(None, SCAN_TOPOLOGY, id="hosts_fetch_failed"),
        pytest.param(FritzActionError, LIVE_TOPOLOGY, id="topology_fetch_failed"),
    ],
)
@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_get_mesh_info_no_stale_data_after_failed_scan(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    scan_topology_side_effect: type[Exception] | None,
    expected_topology: dict[str, str],
) -> None:
    """Test a scan that fails part way does not leave data of an earlier scan cached."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    avm_wrapper = entry.runtime_data
    assert avm_wrapper.mesh_topology_raw == MOCK_MESH_DATA
    assert avm_wrapper.hosts_attributes_raw == MOCK_HOST_ATTRIBUTES_DATA
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert device

    with (
        patch.object(
            avm_wrapper.fritz_hosts,
            "get_mesh_topology",
            return_value=SCAN_TOPOLOGY,
            side_effect=scan_topology_side_effect,
        ),
        patch.object(
            avm_wrapper.fritz_hosts,
            "get_hosts_attributes",
            side_effect=FritzConnectionException,
        ),
    ):
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    with (
        patch.object(
            avm_wrapper.fritz_hosts, "get_mesh_topology", return_value=LIVE_TOPOLOGY
        ),
        patch.object(
            avm_wrapper.fritz_hosts, "get_hosts_attributes", return_value=LIVE_HOSTS
        ),
    ):
        result = await hass.services.async_call(
            DOMAIN,
            FritzService.GET_MESH_INFO,
            {"device_id": device.id},
            blocking=True,
            return_response=True,
        )

    assert result == {
        "mesh_topology": expected_topology,
        "hosts_attributes": LIVE_HOSTS,
    }


UNKNOWN_USER = "unknown_user"


@pytest.fixture
async def caller_context(
    hass: HomeAssistant, request: pytest.FixtureRequest
) -> Context:
    """Return a service call context for a user in the given group.

    A group of None returns a context without user, as for internal calls.
    UNKNOWN_USER returns a context for a user id that does not exist.
    """
    if request.param is None:
        return Context()
    if request.param == UNKNOWN_USER:
        return Context(user_id=UNKNOWN_USER)
    group = await hass.auth.async_get_group(request.param)
    user = MockUser(groups=[group]).add_to_hass(hass)
    return Context(user_id=user.id)


@pytest.mark.parametrize(
    ("caller_context", "expected_exception"),
    [
        pytest.param(GROUP_ID_READ_ONLY, Unauthorized, id="non_admin_not_allowed"),
        pytest.param(UNKNOWN_USER, UnknownUser, id="unknown_user"),
    ],
    indirect=["caller_context"],
)
@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_get_mesh_info_denied(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    caller_context: Context,
    expected_exception: type[Unauthorized],
) -> None:
    """Test get_mesh_info is denied for non-admin and unknown callers."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_USER_DATA,
        options={CONF_ALLOW_MESH_INFO_NON_ADMIN: False},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert device

    with pytest.raises(Unauthorized) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            FritzService.GET_MESH_INFO,
            {"device_id": device.id},
            blocking=True,
            return_response=True,
            context=caller_context,
        )
    # UnknownUser subclasses Unauthorized, so check the exact type
    assert type(exc_info.value) is expected_exception


@pytest.mark.parametrize(
    ("allow_non_admin", "caller_context"),
    [
        pytest.param(True, GROUP_ID_READ_ONLY, id="non_admin_allowed"),
        pytest.param(False, GROUP_ID_ADMIN, id="admin_always_allowed"),
        pytest.param(False, None, id="internal_call_always_allowed"),
    ],
    indirect=["caller_context"],
)
@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_get_mesh_info_allowed(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    allow_non_admin: bool,
    caller_context: Context,
) -> None:
    """Test get_mesh_info succeeds for permitted callers."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_USER_DATA,
        options={CONF_ALLOW_MESH_INFO_NON_ADMIN: allow_non_admin},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert device

    result = await hass.services.async_call(
        DOMAIN,
        FritzService.GET_MESH_INFO,
        {"device_id": device.id},
        blocking=True,
        return_response=True,
        context=caller_context,
    )
    assert result == {
        "mesh_topology": MOCK_MESH_DATA,
        "hosts_attributes": MOCK_HOST_ATTRIBUTES_DATA,
    }


@pytest.mark.usefixtures("fc_class_mock", "fs_class_mock")
async def test_get_mesh_info_slave_role_with_cached_topology(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    fh_class_mock: MagicMock,
) -> None:
    """Test get_mesh_info returns the cached topology when the box reports a slave role."""
    slave_mesh_data = deepcopy(MOCK_MESH_DATA)
    slave_mesh_data["nodes"][0]["mesh_role"] = MeshRoles.SLAVE
    fh_class_mock.get_mesh_topology.return_value = slave_mesh_data

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.mesh_role == MeshRoles.SLAVE

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert device

    result = await hass.services.async_call(
        DOMAIN,
        FritzService.GET_MESH_INFO,
        {"device_id": device.id},
        blocking=True,
        return_response=True,
    )
    assert result == {
        "mesh_topology": slave_mesh_data,
        "hosts_attributes": MOCK_HOST_ATTRIBUTES_DATA,
    }


@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock")
async def test_get_mesh_info_service_raises_on_invalid_entry(
    hass: HomeAssistant,
) -> None:
    """Service should raise when no matching device target is found."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            FritzService.GET_MESH_INFO,
            {"device_id": "non_existent_device_id"},
            blocking=True,
            return_response=True,
        )


@pytest.mark.parametrize(
    (
        "mesh_topology",
        "hosts_attributes",
        "has_mesh_support",
        "mesh_side_effect",
        "hosts_side_effect",
        "expected_key",
    ),
    [
        pytest.param(
            None,
            MOCK_HOST_ATTRIBUTES_DATA,
            False,
            None,
            None,
            "service_mesh_info_no_mesh_support",
            id="no_mesh_support",
        ),
        pytest.param(
            None,
            MOCK_HOST_ATTRIBUTES_DATA,
            True,
            FritzActionError("boom"),
            None,
            "service_mesh_info_slave_node",
            id="slave_node_on_demand",
        ),
        pytest.param(
            None,
            MOCK_HOST_ATTRIBUTES_DATA,
            True,
            FritzConnectionException("boom"),
            None,
            "service_mesh_info_fetch_failed",
            id="fetch_failed",
        ),
        pytest.param(
            {},
            MOCK_HOST_ATTRIBUTES_DATA,
            True,
            None,
            None,
            "service_mesh_info_fetch_failed",
            id="fetch_empty",
        ),
        pytest.param(
            MOCK_MESH_DATA,
            None,
            True,
            None,
            FritzConnectionException("boom"),
            "service_hosts_info_fetch_failed",
            id="hosts_fetch_failed",
        ),
    ],
)
@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_get_mesh_info_raises_on_missing_data(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mesh_topology: dict | None,
    hosts_attributes: list | None,
    has_mesh_support: bool,
    mesh_side_effect: Exception | None,
    hosts_side_effect: Exception | None,
    expected_key: str,
) -> None:
    """Test that missing mesh topology or host attributes raise a proper error."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_USER_DATA,
        options={CONF_FEATURE_DEVICE_TRACKING: False},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    avm_wrapper = entry.runtime_data
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL_NUMBER), entry.entry_id
    )
    assert device

    with (
        patch.object(
            avm_wrapper.fritz_hosts,
            "get_mesh_topology",
            return_value=mesh_topology,
            side_effect=mesh_side_effect,
        ),
        patch.object(
            avm_wrapper.fritz_hosts,
            "get_hosts_attributes",
            return_value=hosts_attributes,
            side_effect=hosts_side_effect,
        ),
        patch.object(
            type(avm_wrapper),
            "hosts_attributes_raw",
            new_callable=PropertyMock,
            return_value=None,
        ),
        patch.object(
            type(avm_wrapper.fritz_status),
            "device_has_mesh_support",
            new_callable=PropertyMock,
            return_value=has_mesh_support,
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN,
            FritzService.GET_MESH_INFO,
            {"device_id": device.id},
            blocking=True,
            return_response=True,
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == expected_key
