"""Test KNX init."""

from datetime import timedelta
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from xknx.exceptions import (
    CommunicationError,
    InvalidSecureConfiguration,
    IPSecureAuthenticationError,
)
from xknx.io import (
    DEFAULT_MCAST_GRP,
    DEFAULT_MCAST_PORT,
    ConnectionConfig,
    ConnectionType,
    SecureConfig,
)

from homeassistant.components.knx.config_flow import (
    DEFAULT_ENTRY_DATA,
    DEFAULT_ROUTING_IA,
)
from homeassistant.components.knx.const import (
    CONF_KNX_AUTOMATIC,
    CONF_KNX_CONNECTION_TYPE,
    CONF_KNX_DEFAULT_RATE_LIMIT,
    CONF_KNX_DEFAULT_STATE_UPDATER,
    CONF_KNX_INDIVIDUAL_ADDRESS,
    CONF_KNX_KNXKEY_FILENAME,
    CONF_KNX_KNXKEY_PASSWORD,
    CONF_KNX_LOCAL_IP,
    CONF_KNX_MCAST_GRP,
    CONF_KNX_MCAST_PORT,
    CONF_KNX_RATE_LIMIT,
    CONF_KNX_ROUTE_BACK,
    CONF_KNX_ROUTING,
    CONF_KNX_ROUTING_BACKBONE_KEY,
    CONF_KNX_ROUTING_SECURE,
    CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE,
    CONF_KNX_SECURE_DEVICE_AUTHENTICATION,
    CONF_KNX_SECURE_USER_ID,
    CONF_KNX_SECURE_USER_PASSWORD,
    CONF_KNX_STATE_UPDATER,
    CONF_KNX_TELEGRAM_DB_BACKEND,
    CONF_KNX_TELEGRAM_DB_LOAD_HOURS,
    CONF_KNX_TELEGRAM_DB_RETENTION_DAYS,
    CONF_KNX_TUNNELING,
    CONF_KNX_TUNNELING_TCP,
    CONF_KNX_TUNNELING_TCP_SECURE,
    DOMAIN,
    KNX_TELEGRAM_BACKEND_SQLITE,
    KNX_TELEGRAM_DB_RETENTION_DEFAULT,
    KNX_TELEGRAM_LOAD_HOURS_DEFAULT,
    KNXConfigEntryData,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from . import KnxEntityGenerator
from .conftest import KNXTestKit


@pytest.mark.parametrize(
    ("config_entry_data", "connection_config"),
    [
        (
            {
                CONF_KNX_CONNECTION_TYPE: CONF_KNX_AUTOMATIC,
                CONF_KNX_RATE_LIMIT: CONF_KNX_DEFAULT_RATE_LIMIT,
                CONF_KNX_STATE_UPDATER: CONF_KNX_DEFAULT_STATE_UPDATER,
                CONF_KNX_MCAST_PORT: DEFAULT_MCAST_PORT,
                CONF_KNX_MCAST_GRP: DEFAULT_MCAST_GRP,
                CONF_KNX_INDIVIDUAL_ADDRESS: DEFAULT_ROUTING_IA,
            },
            ConnectionConfig(threaded=True),
        ),
        (
            {
                CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING,
                CONF_KNX_LOCAL_IP: "192.168.1.1",
                CONF_KNX_RATE_LIMIT: CONF_KNX_DEFAULT_RATE_LIMIT,
                CONF_KNX_STATE_UPDATER: CONF_KNX_DEFAULT_STATE_UPDATER,
                CONF_KNX_MCAST_PORT: DEFAULT_MCAST_PORT,
                CONF_KNX_MCAST_GRP: DEFAULT_MCAST_GRP,
                CONF_KNX_INDIVIDUAL_ADDRESS: DEFAULT_ROUTING_IA,
            },
            ConnectionConfig(
                connection_type=ConnectionType.ROUTING,
                individual_address=DEFAULT_ROUTING_IA,
                multicast_group=DEFAULT_MCAST_GRP,
                multicast_port=DEFAULT_MCAST_PORT,
                local_ip="192.168.1.1",
                threaded=True,
            ),
        ),
        (
            {
                CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING,
                CONF_HOST: "192.168.0.2",
                CONF_PORT: 3675,
                CONF_KNX_ROUTE_BACK: False,
                CONF_KNX_LOCAL_IP: "192.168.1.112",
                CONF_KNX_RATE_LIMIT: CONF_KNX_DEFAULT_RATE_LIMIT,
                CONF_KNX_STATE_UPDATER: CONF_KNX_DEFAULT_STATE_UPDATER,
                CONF_KNX_MCAST_PORT: DEFAULT_MCAST_PORT,
                CONF_KNX_MCAST_GRP: DEFAULT_MCAST_GRP,
                CONF_KNX_INDIVIDUAL_ADDRESS: DEFAULT_ROUTING_IA,
            },
            ConnectionConfig(
                connection_type=ConnectionType.TUNNELING,
                route_back=False,
                gateway_ip="192.168.0.2",
                gateway_port=3675,
                local_ip="192.168.1.112",
                auto_reconnect=True,
                threaded=True,
            ),
        ),
        (
            {
                CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING_TCP,
                CONF_HOST: "192.168.0.2",
                CONF_PORT: 3675,
                CONF_KNX_RATE_LIMIT: CONF_KNX_DEFAULT_RATE_LIMIT,
                CONF_KNX_STATE_UPDATER: CONF_KNX_DEFAULT_STATE_UPDATER,
                CONF_KNX_MCAST_PORT: DEFAULT_MCAST_PORT,
                CONF_KNX_MCAST_GRP: DEFAULT_MCAST_GRP,
                CONF_KNX_INDIVIDUAL_ADDRESS: DEFAULT_ROUTING_IA,
                CONF_KNX_KNXKEY_FILENAME: "knx/keyring.knxkeys",
                CONF_KNX_KNXKEY_PASSWORD: "password",
            },
            ConnectionConfig(
                connection_type=ConnectionType.TUNNELING_TCP,
                gateway_ip="192.168.0.2",
                gateway_port=3675,
                auto_reconnect=True,
                secure_config=SecureConfig(
                    knxkeys_file_path="keyring.knxkeys", knxkeys_password="password"
                ),
                threaded=True,
            ),
        ),
        (
            {
                CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING_TCP_SECURE,
                CONF_HOST: "192.168.0.2",
                CONF_PORT: 3675,
                CONF_KNX_RATE_LIMIT: CONF_KNX_DEFAULT_RATE_LIMIT,
                CONF_KNX_STATE_UPDATER: CONF_KNX_DEFAULT_STATE_UPDATER,
                CONF_KNX_MCAST_PORT: DEFAULT_MCAST_PORT,
                CONF_KNX_MCAST_GRP: DEFAULT_MCAST_GRP,
                CONF_KNX_INDIVIDUAL_ADDRESS: DEFAULT_ROUTING_IA,
                CONF_KNX_KNXKEY_FILENAME: "knx/testcase.knxkeys",
                CONF_KNX_KNXKEY_PASSWORD: "password",
            },
            ConnectionConfig(
                connection_type=ConnectionType.TUNNELING_TCP_SECURE,
                gateway_ip="192.168.0.2",
                gateway_port=3675,
                secure_config=SecureConfig(
                    knxkeys_file_path="testcase.knxkeys", knxkeys_password="password"
                ),
                auto_reconnect=True,
                threaded=True,
            ),
        ),
        (
            {
                CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING_TCP_SECURE,
                CONF_HOST: "192.168.0.2",
                CONF_PORT: 3675,
                CONF_KNX_RATE_LIMIT: CONF_KNX_DEFAULT_RATE_LIMIT,
                CONF_KNX_STATE_UPDATER: CONF_KNX_DEFAULT_STATE_UPDATER,
                CONF_KNX_MCAST_PORT: DEFAULT_MCAST_PORT,
                CONF_KNX_MCAST_GRP: DEFAULT_MCAST_GRP,
                CONF_KNX_INDIVIDUAL_ADDRESS: DEFAULT_ROUTING_IA,
                CONF_KNX_SECURE_USER_ID: 2,
                CONF_KNX_SECURE_USER_PASSWORD: "password",
                CONF_KNX_SECURE_DEVICE_AUTHENTICATION: "device_auth",
            },
            ConnectionConfig(
                connection_type=ConnectionType.TUNNELING_TCP_SECURE,
                gateway_ip="192.168.0.2",
                gateway_port=3675,
                secure_config=SecureConfig(
                    device_authentication_password="device_auth",
                    user_password="password",
                    user_id=2,
                ),
                auto_reconnect=True,
                threaded=True,
            ),
        ),
        (
            {
                CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING_SECURE,
                CONF_KNX_LOCAL_IP: "192.168.1.1",
                CONF_KNX_RATE_LIMIT: CONF_KNX_DEFAULT_RATE_LIMIT,
                CONF_KNX_STATE_UPDATER: CONF_KNX_DEFAULT_STATE_UPDATER,
                CONF_KNX_MCAST_PORT: DEFAULT_MCAST_PORT,
                CONF_KNX_MCAST_GRP: DEFAULT_MCAST_GRP,
                CONF_KNX_INDIVIDUAL_ADDRESS: DEFAULT_ROUTING_IA,
                CONF_KNX_ROUTING_BACKBONE_KEY: "bbaacc44bbaacc44bbaacc44bbaacc44",
                CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: 2000,
            },
            ConnectionConfig(
                connection_type=ConnectionType.ROUTING_SECURE,
                individual_address=DEFAULT_ROUTING_IA,
                multicast_group=DEFAULT_MCAST_GRP,
                multicast_port=DEFAULT_MCAST_PORT,
                secure_config=SecureConfig(
                    backbone_key="bbaacc44bbaacc44bbaacc44bbaacc44",
                    latency_ms=2000,
                ),
                local_ip="192.168.1.1",
                threaded=True,
            ),
        ),
    ],
)
async def test_init_connection_handling(
    hass: HomeAssistant,
    knx: KNXTestKit,
    config_entry_data: KNXConfigEntryData,
    connection_config: ConnectionConfig,
) -> None:
    """Test correctly generating connection config."""

    config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        data=config_entry_data,
    )
    knx.mock_config_entry = config_entry
    await knx.setup_integration()

    assert hass.data.get(DOMAIN) is not None

    original_connection_config = hass.data[DOMAIN].connection_config().__dict__.copy()
    del original_connection_config["secure_config"]

    connection_config_dict = connection_config.__dict__.copy()
    del connection_config_dict["secure_config"]

    assert original_connection_config == connection_config_dict

    if connection_config.secure_config is not None:
        assert (
            hass.data[DOMAIN].connection_config().secure_config.knxkeys_password
            == connection_config.secure_config.knxkeys_password
        )
        assert (
            hass.data[DOMAIN].connection_config().secure_config.user_password
            == connection_config.secure_config.user_password
        )
        assert (
            hass.data[DOMAIN].connection_config().secure_config.user_id
            == connection_config.secure_config.user_id
        )
        assert (
            hass.data[DOMAIN]
            .connection_config()
            .secure_config.device_authentication_password
            == connection_config.secure_config.device_authentication_password
        )
        if connection_config.secure_config.knxkeys_file_path is not None:
            assert (
                connection_config.secure_config.knxkeys_file_path
                in hass.data[DOMAIN].connection_config().secure_config.knxkeys_file_path
            )


async def _init_switch_and_wait_for_first_state_updater_run(
    hass: HomeAssistant,
    knx: KNXTestKit,
    create_ui_entity: KnxEntityGenerator,
    freezer: FrozenDateTimeFactory,
    config_entry_data: KNXConfigEntryData,
) -> None:
    """Return a config entry with default data."""
    config_entry = MockConfigEntry(title="KNX", domain=DOMAIN, data=config_entry_data)
    knx.mock_config_entry = config_entry
    await knx.setup_integration()
    await create_ui_entity(
        platform=Platform.SWITCH,
        knx_data={
            "ga_switch": {"write": "1/1/1", "state": "2/2/2"},
            "respond_to_read": True,
            "sync_state": True,  # True uses xknx default state updater
            "invert": False,
        },
    )
    # created entity sends read-request to KNX bus on connection
    await knx.assert_read("2/2/2")
    await knx.receive_response("2/2/2", True)

    freezer.tick(timedelta(minutes=59))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    await hass.async_block_till_done()
    await knx.assert_no_telegram()

    freezer.tick(timedelta(minutes=1))  # 60 minutes passed
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("start_error", "expected_state", "expected_flow_sources"),
    [
        pytest.param(
            CommunicationError("unreachable"),
            ConfigEntryState.SETUP_RETRY,
            [],
            id="communication_error",
        ),
        pytest.param(
            IPSecureAuthenticationError("authentication failed"),
            ConfigEntryState.SETUP_ERROR,
            [SOURCE_REAUTH],
            id="authentication_error",
        ),
        pytest.param(
            InvalidSecureConfiguration("invalid keyring password"),
            ConfigEntryState.SETUP_ERROR,
            [SOURCE_REAUTH],
            id="invalid_secure_configuration",
        ),
        pytest.param(
            FileNotFoundError("keyring.knxkeys"),
            ConfigEntryState.SETUP_ERROR,
            [SOURCE_REAUTH],
            id="keyring_file_missing",
        ),
    ],
)
async def test_setup_entry_connection_error(
    hass: HomeAssistant,
    start_error: Exception,
    expected_state: ConfigEntryState,
    expected_flow_sources: list[str],
) -> None:
    """Test unusable IP Secure keys start a reauth flow instead of retrying."""
    config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=2,
        minor_version=2,
        data={
            **DEFAULT_ENTRY_DATA,
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING_SECURE,
            CONF_KNX_ROUTING_BACKBONE_KEY: "bbaacc44bbaacc44bbaacc44bbaacc44",
        },
    )
    config_entry.add_to_hass(hass)
    with patch("homeassistant.components.knx.KNXModule") as knx_module_mock:
        knx_module_mock.return_value.start.side_effect = start_error
        await async_setup_component(hass, DOMAIN, {DOMAIN: {}})
        await hass.async_block_till_done()

    assert config_entry.state is expected_state
    assert [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ] == expected_flow_sources


async def test_default_state_updater_enabled(
    hass: HomeAssistant,
    knx: KNXTestKit,
    create_ui_entity: KnxEntityGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test default state updater is applied to xknx device instances."""
    config_entry = DEFAULT_ENTRY_DATA | KNXConfigEntryData(
        connection_type=CONF_KNX_AUTOMATIC,  # missing in default data
        state_updater=True,
    )
    await _init_switch_and_wait_for_first_state_updater_run(
        hass, knx, create_ui_entity, freezer, config_entry
    )
    await knx.assert_read("2/2/2")
    await knx.receive_response("2/2/2", True)


async def test_default_state_updater_disabled(
    hass: HomeAssistant,
    knx: KNXTestKit,
    create_ui_entity: KnxEntityGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test default state updater is applied to xknx device instances."""
    config_entry = DEFAULT_ENTRY_DATA | KNXConfigEntryData(
        connection_type=CONF_KNX_AUTOMATIC,  # missing in default data
        state_updater=False,
    )
    await _init_switch_and_wait_for_first_state_updater_run(
        hass, knx, create_ui_entity, freezer, config_entry
    )
    await knx.assert_no_telegram()


async def test_async_remove_entry(
    hass: HomeAssistant,
    knx: KNXTestKit,
) -> None:
    """Test async_setup_entry (for coverage)."""
    config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        data={
            CONF_KNX_KNXKEY_FILENAME: "knx/testcase.knxkeys",
        },
    )
    knx.mock_config_entry = config_entry
    await knx.setup_integration()

    with (
        patch("pathlib.Path.unlink") as unlink_mock,
        patch("pathlib.Path.rmdir") as rmdir_mock,
    ):
        assert await hass.config_entries.async_remove(config_entry.entry_id)
        assert unlink_mock.call_count == 6
        rmdir_mock.assert_called_once()

    assert hass.config_entries.async_entries() == []
    assert config_entry.state is ConfigEntryState.NOT_LOADED


async def test_async_migrate_entry_v1_to_v2(hass: HomeAssistant) -> None:
    """Test KNX config entry migration from v1 to v2."""
    config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=1,
        data={
            "telegram_log_size": 1000,
            "other_setting": "some_value",
            CONF_KNX_STATE_UPDATER: True,
            CONF_KNX_RATE_LIMIT: 30,
        },
    )
    config_entry.add_to_hass(hass)

    assert config_entry.version == 1

    with patch("homeassistant.components.knx.async_setup_entry", return_value=None):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

    assert config_entry.version == 2
    assert "telegram_log_size" not in config_entry.data
    assert CONF_KNX_STATE_UPDATER not in config_entry.data
    assert CONF_KNX_RATE_LIMIT not in config_entry.data
    assert CONF_KNX_TELEGRAM_DB_RETENTION_DAYS not in config_entry.data
    assert CONF_KNX_TELEGRAM_DB_LOAD_HOURS not in config_entry.data

    assert config_entry.options[CONF_KNX_STATE_UPDATER] is True
    assert config_entry.options[CONF_KNX_RATE_LIMIT] == 30
    assert (
        config_entry.options[CONF_KNX_TELEGRAM_DB_RETENTION_DAYS]
        == KNX_TELEGRAM_DB_RETENTION_DEFAULT
    )
    assert (
        config_entry.options[CONF_KNX_TELEGRAM_DB_LOAD_HOURS]
        == KNX_TELEGRAM_LOAD_HOURS_DEFAULT
    )
    assert config_entry.data["other_setting"] == "some_value"


async def test_async_migrate_entry_already_v2(hass: HomeAssistant) -> None:
    """Test that migration does not run if already version 2."""
    config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=2,
        data={
            "other_setting": "some_value",
        },
    )
    config_entry.add_to_hass(hass)

    with patch("homeassistant.components.knx.async_setup_entry", return_value=None):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

    assert config_entry.version == 2
    assert config_entry.data == {"other_setting": "some_value"}


async def test_async_migrate_entry_future_version(hass: HomeAssistant) -> None:
    """Test that migration returns False for future versions."""
    config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=3,
        data={},
    )
    config_entry.add_to_hass(hass)

    with patch("homeassistant.components.knx.async_setup_entry", return_value=None):
        assert not await hass.config_entries.async_setup(config_entry.entry_id)


async def test_async_migrate_entry_v2_to_v2_2(hass: HomeAssistant) -> None:
    """Test KNX config entry migration from v2.x to v2.2."""
    config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=2,
        minor_version=1,
        data={
            "other_setting": "some_value",
        },
        options={
            "some_option": "value",
        },
    )
    config_entry.add_to_hass(hass)

    with patch("homeassistant.components.knx.async_setup_entry", return_value=None):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

    assert config_entry.version == 2
    assert config_entry.minor_version == 2
    assert (
        config_entry.options[CONF_KNX_TELEGRAM_DB_BACKEND]
        == KNX_TELEGRAM_BACKEND_SQLITE
    )
