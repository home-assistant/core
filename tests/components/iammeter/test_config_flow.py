"""Test IamMeter setup and YAML import."""

from datetime import timedelta
from unittest.mock import MagicMock, patch

from iammeter.client import Client
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from requests import ConnectionError as RequestsConnectionError

from homeassistant.components.iammeter.const import DOMAIN
from homeassistant.config_entries import SOURCE_IMPORT, SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from . import MOCK_DATA, MOCK_INPUT


async def test_user_flow(hass: HomeAssistant, mock_meter: MagicMock) -> None:
    """Retry failed reads and set up a meter on a nonstandard port."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    mock_meter.side_effect = [
        RequestsConnectionError(),
        {**MOCK_DATA, "sn": ""},
        MOCK_DATA,
        MOCK_DATA,
    ]
    for _ in range(2):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], MOCK_INPUT
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "cannot_connect"}
    data = {**MOCK_INPUT, CONF_PORT: 8080}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], data)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == data
    assert result["result"].unique_id == "test-meter"
    await hass.async_block_till_done()
    assert result["result"].state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("mock_meter")
async def test_duplicate(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Reject the same serial number at a different address."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: "192.0.2.2", CONF_PORT: 80},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data == MOCK_INPUT


@pytest.mark.parametrize("unique_id", ["test-meter-0-2", "test-meter_Power"])
@pytest.mark.usefixtures("mock_meter")
async def test_yaml_import(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    unique_id: str,
) -> None:
    """Import a named YAML platform without replacing the existing power entity."""
    old = entity_registry.async_get_or_create(
        Platform.SENSOR, DOMAIN, unique_id, suggested_object_id="existing_meter_power"
    )
    assert await async_setup_component(
        hass,
        "sensor",
        {
            "sensor": {
                "platform": DOMAIN,
                CONF_HOST: MOCK_INPUT[CONF_HOST],
                "name": "Kitchen",
            }
        },
    )
    await hass.async_block_till_done()
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.title == "Kitchen"
    assert entry.data == MOCK_INPUT
    assert issue_registry.async_get_issue(DOMAIN, "deprecated_yaml_192.0.2.1:80")
    assert (record := entity_registry.async_get(old.entity_id)) is not None
    assert record.config_entry_id == entry.entry_id
    assert (state := hass.states.get(old.entity_id)) is not None
    assert state.state == "460.0"
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert (state := hass.states.get(old.entity_id)) is not None
    assert state.state == "460.0"


async def test_partial_yaml_import(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Only suggest removing each YAML block once its meter is imported."""
    online = {**MOCK_INPUT, "platform": DOMAIN}
    offline = {**online, CONF_PORT: 8080}
    available = False

    def read_meter(client: Client) -> dict[str, object]:
        if client.port == 8080 and not available:
            raise RequestsConnectionError
        return {**MOCK_DATA, "sn": f"meter-{client.port}"}

    with patch.object(Client, "get_data", autospec=True, side_effect=read_meter):
        assert await async_setup_component(
            hass, "sensor", {"sensor": [online, offline]}
        )
        await hass.async_block_till_done()
        (entry,) = hass.config_entries.async_entries(DOMAIN)
        assert entry.data == MOCK_INPUT
        assert not issue_registry.async_get_issue(
            "homeassistant", "deprecated_yaml_iammeter"
        )
        issue = issue_registry.async_get_issue(DOMAIN, "deprecated_yaml_192.0.2.1:80")
        assert issue
        assert issue.breaks_in_ha_version == "2027.7.0"
        assert issue.translation_placeholders == {"host": "192.0.2.1", "port": "80"}
        assert not issue_registry.async_get_issue(
            DOMAIN, "deprecated_yaml_192.0.2.1:8080"
        )

        available = True
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
        await hass.async_block_till_done()
        assert len(hass.config_entries.async_entries(DOMAIN)) == 2
        assert issue_registry.async_get_issue(DOMAIN, "deprecated_yaml_192.0.2.1:80")
        issue = issue_registry.async_get_issue(DOMAIN, "deprecated_yaml_192.0.2.1:8080")
        assert issue
        assert issue.breaks_in_ha_version == "2027.7.0"
        assert issue.translation_placeholders == {"host": "192.0.2.1", "port": "8080"}


async def test_offline_import(
    hass: HomeAssistant, mock_meter: MagicMock, issue_registry: ir.IssueRegistry
) -> None:
    """Do not suggest removing the YAML while the device is offline."""
    mock_meter.side_effect = RequestsConnectionError()
    assert await async_setup_component(
        hass, "sensor", {"sensor": {"platform": DOMAIN, **MOCK_INPUT}}
    )
    await hass.async_block_till_done()
    assert not hass.config_entries.async_entries(DOMAIN)
    assert not issue_registry.async_get_issue(DOMAIN, "deprecated_yaml_192.0.2.1:80")


@pytest.mark.usefixtures("mock_meter")
async def test_existing_yaml_entry(
    mock_config_entry: MockConfigEntry,
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A previously imported meter must not create a second entry."""
    mock_config_entry.add_to_hass(hass)
    assert await async_setup_component(
        hass, "sensor", {"sensor": {"platform": DOMAIN, **MOCK_INPUT}}
    )
    await hass.async_block_till_done()
    assert hass.config_entries.async_entries(DOMAIN) == [mock_config_entry]
    assert issue_registry.async_get_issue(DOMAIN, "deprecated_yaml_192.0.2.1:80")


@pytest.mark.usefixtures("mock_meter")
async def test_conflicting_entity_ids(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Preserve both registry records if the newer ID is already in use."""
    old = entity_registry.async_get_or_create(
        Platform.SENSOR, DOMAIN, "test-meter-0-2", suggested_object_id="legacy_power"
    )
    current = entity_registry.async_get_or_create(
        Platform.SENSOR, DOMAIN, "test-meter_Power", suggested_object_id="current_power"
    )
    assert await async_setup_component(
        hass, "sensor", {"sensor": {"platform": DOMAIN, **MOCK_INPUT}}
    )
    await hass.async_block_till_done()
    assert (record := entity_registry.async_get(old.entity_id)) is not None
    assert record.unique_id == old.unique_id
    assert (state := hass.states.get(current.entity_id)) is not None
    assert state.state == "460.0"


@pytest.mark.parametrize(
    ("old_host", "old_port", "setup_side_effect", "setup_state"),
    [
        pytest.param("192.0.2.2", 80, None, ConfigEntryState.LOADED, id="host"),
        pytest.param("192.0.2.1", 8080, None, ConfigEntryState.LOADED, id="port"),
        pytest.param(
            "192.0.2.2",
            8080,
            RequestsConnectionError,
            ConfigEntryState.SETUP_RETRY,
            id="offline",
        ),
    ],
)
async def test_yaml_endpoint_change(
    hass: HomeAssistant,
    old_host: str,
    old_port: int,
    setup_side_effect: type[RequestsConnectionError] | None,
    setup_state: ConfigEntryState,
) -> None:
    """Reload a previously imported meter and poll its new endpoint."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        unique_id="test-meter",
        title="Kitchen",
        data={CONF_HOST: old_host, CONF_PORT: old_port},
    )
    entry.add_to_hass(hass)
    with patch.object(
        Client, "get_data", autospec=True, return_value=MOCK_DATA
    ) as read:
        read.side_effect = setup_side_effect
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is setup_state
        read.side_effect = None
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_IMPORT}, data=MOCK_INPUT
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_configured"
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.config_entries.async_entries(DOMAIN) == [entry]
        assert entry.data == MOCK_INPUT
        assert entry.title == "Kitchen"
        assert entry.state is ConfigEntryState.LOADED
        read.reset_mock()
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
        await hass.async_block_till_done(wait_background_tasks=True)
        read.assert_called_once()
        client = read.call_args.args[0]
        assert (client.ip, client.port) == (
            MOCK_INPUT[CONF_HOST],
            MOCK_INPUT[CONF_PORT],
        )


@pytest.mark.usefixtures("mock_meter")
async def test_yaml_different_user_endpoint(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Keep a manually configured endpoint when YAML reaches the same meter elsewhere."""
    manual = {**MOCK_INPUT, CONF_PORT: 8080}
    entry = MockConfigEntry(
        domain=DOMAIN, source=SOURCE_USER, unique_id="test-meter", data=manual
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(
        hass, "sensor", {"sensor": {"platform": DOMAIN, **MOCK_INPUT}}
    )
    await hass.async_block_till_done()
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.data == manual
    issue = issue_registry.async_get_issue(DOMAIN, "deprecated_yaml_192.0.2.1:80")
    assert issue
    assert issue.translation_key == "yaml_address_mismatch"


@pytest.mark.usefixtures("mock_meter")
async def test_yaml_during_setup(hass: HomeAssistant) -> None:
    """Retry a moved meter once setup using its previous address has finished."""
    old = {**MOCK_INPUT, CONF_PORT: 8080}
    entry = MockConfigEntry(
        domain=DOMAIN, source=SOURCE_IMPORT, unique_id="test-meter", data=old
    )
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=MOCK_INPUT
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_in_progress"
    assert entry.data == old
    entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
