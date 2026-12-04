"""Test Enphase Envoy diagnostics."""

from http import HTTPStatus
from unittest.mock import ANY, AsyncMock

from aiohttp import ClientConnectionError, ClientResponseError
from aiohttp.client import RequestInfo
from freezegun.api import FrozenDateTimeFactory
import orjson
from pyenphase import EnvoyTokenAuth
from pyenphase.exceptions import EnvoyAuthenticationRequired, EnvoyError
from pyenphase.models.meters import CtType
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.diagnostics import DOMAIN as DIAGNOSTICS_DOMAIN, REDACTED
from homeassistant.components.enphase_envoy.const import (
    DOMAIN,
    OPTION_DIAGNOSTICS_INCLUDE_FIXTURES,
)
from homeassistant.components.enphase_envoy.coordinator import (
    MAC_VERIFICATION_DELAY,
    TOKEN_REPAIR_ID,
)
from homeassistant.const import CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from . import setup_integration

# Fields to exclude from snapshot as they change each run
TO_EXCLUDE = {
    "id",
    "device_id",
    "via_device_id",
    "last_updated",
    "last_changed",
    "last_reported",
    "created_at",
    "modified_at",
}


def limit_diagnostic_attrs(prop, path) -> bool:
    """Mark attributes to exclude from diagnostic snapshot."""
    return prop in TO_EXCLUDE


async def test_entry_diagnostics(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    mock_envoy: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test config entry diagnostics."""
    await setup_integration(hass, config_entry)
    assert await get_diagnostics_for_config_entry(
        hass, hass_client, config_entry
    ) == snapshot(exclude=limit_diagnostic_attrs)


@pytest.fixture(name="config_entry_options")
def config_entry_options_fixture(hass: HomeAssistant, config: dict[str, str]):
    """Define a config entry fixture."""
    return MockConfigEntry(
        domain=DOMAIN,
        entry_id="45a36e55aaddb2007c5f6602e0c38e72",
        title="Envoy 1234",
        unique_id="1234",
        data=config,
        options={OPTION_DIAGNOSTICS_INCLUDE_FIXTURES: True},
    )


async def test_entry_diagnostics_with_fixtures(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry_options: MockConfigEntry,
    mock_envoy: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test config entry diagnostics."""
    await setup_integration(hass, config_entry_options)
    assert await get_diagnostics_for_config_entry(
        hass, hass_client, config_entry_options
    ) == snapshot(exclude=limit_diagnostic_attrs)


async def test_entry_diagnostics_with_fixtures_with_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry_options: MockConfigEntry,
    snapshot: SnapshotAssertion,
    mock_envoy: AsyncMock,
) -> None:
    """Test config entry diagnostics."""
    await setup_integration(hass, config_entry_options)
    mock_envoy.fixture_collection.side_effect = EnvoyError("Test")
    assert await get_diagnostics_for_config_entry(
        hass, hass_client, config_entry_options
    ) == snapshot(exclude=limit_diagnostic_attrs)


async def test_entry_diagnostics_with_fixtures_with_clientresponse_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry_options: MockConfigEntry,
    snapshot: SnapshotAssertion,
    mock_envoy: AsyncMock,
) -> None:
    """Test diagnostics test fixtures with client errors."""
    await setup_integration(hass, config_entry_options)
    mock_envoy.fixture_collection.side_effect = ClientResponseError(
        RequestInfo(
            url="http://example.com",
            method="GET",
            headers={
                "Host": "www.example.com",
                "Connection": "keep-alive",
                "secret": "very secret secret",
            },
            real_url="http://example.com",
        ),
        None,
        status=125,
    )
    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, config_entry_options
    )
    assert (
        diagnostics["fixtures"]["collection_aborted_log"]
        == "Error: ClientResponseError: 125"
    )

    mock_envoy.fixture_collection.side_effect = ClientResponseError(
        RequestInfo(
            url="http://example.com",
            method="GET",
            headers={
                "Host": "www.example.com",
                "Connection": "keep-alive",
                "secret": "very secret secret",
            },
            real_url="http://example.com",
        ),
        None,
        status=0,
    )
    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, config_entry_options
    )
    assert (
        diagnostics["fixtures"]["collection_aborted_log"]
        == "Error: ClientResponseError"
    )

    mock_envoy.fixture_collection.side_effect = ClientResponseError(
        RequestInfo(
            url="http://example.com",
            method="GET",
            headers={
                "Host": "www.example.com",
                "Connection": "keep-alive",
                "secret": "very secret secret",
            },
            real_url="http://example.com",
        ),
        None,
        status=600,
    )
    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, config_entry_options
    )
    assert (
        diagnostics["fixtures"]["collection_aborted_log"]
        == "Error: ClientResponseError"
    )
    diagnostics_text = orjson.dumps(diagnostics).decode()
    assert "ClientResponseError" in diagnostics_text
    assert "example.com" not in diagnostics_text

    mock_envoy.fixture_collection.side_effect = EnvoyAuthenticationRequired(
        "this is a test", 403
    )
    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, config_entry_options
    )
    assert (
        diagnostics["fixtures"]["collection_aborted_log"]
        == "Error: EnvoyAuthenticationRequired: 403"
    )

    mock_envoy.fixture_collection.side_effect = EnvoyError("Test")
    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, config_entry_options
    )
    assert diagnostics["fixtures"]["collection_aborted_log"] == "Error: EnvoyError"

    mock_envoy.fixture_collection.side_effect = ClientConnectionError
    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, config_entry_options
    )
    assert (
        diagnostics["fixtures"]["collection_aborted_log"]
        == "Error: ClientConnectionError"
    )


@pytest.mark.parametrize(
    ("mock_envoy"),
    [
        "envoy_metered_batt_relay",
        "envoy",
    ],
    indirect=["mock_envoy"],
)
async def test_entry_diagnostics_with_interface_information(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    mock_envoy: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test config entry diagnostics including interface data."""
    await setup_integration(hass, config_entry)

    # move time forward so interface information is collected
    freezer.tick(MAC_VERIFICATION_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # fix order of entities by device to avoid snapshot assertion
    # failures due to changed id based order between test runs
    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, config_entry
    )
    diagnostics["envoy_entities_by_device"] = [
        {
            "device": device_entities["device"],
            "entities": sorted(
                device_entities["entities"], key=lambda e: e["entity"]["entity_id"]
            ),
        }
        for device_entities in sorted(
            diagnostics["envoy_entities_by_device"],
            key=lambda e: e["device"]["identifiers"],
        )
    ]
    assert diagnostics == snapshot(exclude=limit_diagnostic_attrs)


@pytest.mark.parametrize(
    ("mock_envoy", "ctpresent"),
    [
        ("envoy", ()),
        ("envoy_1p_metered", (CtType.PRODUCTION, CtType.NET_CONSUMPTION)),
        ("envoy_acb_batt", (CtType.PRODUCTION, CtType.NET_CONSUMPTION)),
        ("envoy_eu_batt", (CtType.PRODUCTION, CtType.NET_CONSUMPTION)),
        (
            "envoy_metered_batt_relay",
            (
                CtType.PRODUCTION,
                CtType.NET_CONSUMPTION,
                CtType.STORAGE,
                CtType.BACKFEED,
                CtType.LOAD,
                CtType.EVSE,
                CtType.PV3P,
            ),
        ),
        ("envoy_nobatt_metered_3p", (CtType.PRODUCTION, CtType.NET_CONSUMPTION)),
        ("envoy_tot_cons_metered", (CtType.PRODUCTION, CtType.TOTAL_CONSUMPTION)),
    ],
    indirect=["mock_envoy"],
)
async def test_entry_diagnostics_ct_presence(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    mock_envoy: AsyncMock,
    ctpresent: tuple[CtType, ...],
) -> None:
    """Test config entry diagnostics including interface data."""
    await setup_integration(hass, config_entry)

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, config_entry
    )
    # are expected ct in diagnostic report
    for ct in ctpresent:
        assert diagnostics["envoy_model_data"]["ctmeters"][ct]

    # are no more ct in diagnostic report as in ctpresent
    for ct in diagnostics["envoy_model_data"]["ctmeters"]:
        assert ct in ctpresent


@pytest.mark.parametrize(
    ("config_entry"),
    [["manual", 25]],  # expires in 25 days
    indirect=True,
)
async def test_entry_diagnostics_redacts_token_expiry_issue(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    mock_envoy: AsyncMock,
) -> None:
    """Test the token expiry repair issue is exported without name or serial."""
    mock_envoy.auth = EnvoyTokenAuth(
        "127.0.0.1",
        token=config_entry.data[CONF_TOKEN],
        envoy_serial="1234",
    )
    await setup_integration(hass, config_entry)
    assert await async_setup_component(hass, DIAGNOSTICS_DOMAIN, {})

    client = await hass_client()
    response = await client.get(
        f"/api/diagnostics/config_entry/{config_entry.entry_id}"
    )
    assert response.status == HTTPStatus.OK
    issues = (await response.json())["issues"]

    assert issues == [
        {
            "breaks_in_ha_version": None,
            "config_entry_id": config_entry.entry_id,
            "config_subentry_id": None,
            "created": ANY,
            "data": None,
            "dismissed_version": None,
            "domain": DOMAIN,
            "is_fixable": False,
            "is_persistent": True,
            "issue_domain": None,
            "issue_id": f"{TOKEN_REPAIR_ID}_{config_entry.entry_id}",
            "learn_more_url": "https://www.home-assistant.io/integrations/enphase_envoy",
            "severity": "warning",
            "translation_key": "token_expiry",
            "translation_placeholders": {"name": REDACTED, "token_lifetime": "25"},
        }
    ]
    assert "1234" not in orjson.dumps(issues).decode()
