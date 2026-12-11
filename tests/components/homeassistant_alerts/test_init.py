"""Test creating repairs from alerts."""

from datetime import timedelta
import json
from typing import Any
from unittest.mock import ANY, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    async_capture_events,
    async_fire_time_changed,
    async_load_fixture,
    async_load_json_array_fixture,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import WebSocketGenerator
from pytest_unordered import unordered

from homeassistant.components.homeassistant_alerts.const import (
    COMPONENT_LOADED_COOLDOWN,
    DOMAIN,
    UPDATE_INTERVAL,
)
from homeassistant.components.repairs import DOMAIN as REPAIRS_DOMAIN
from homeassistant.const import EVENT_COMPONENT_LOADED
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import ATTR_COMPONENT, async_setup_component
from homeassistant.util import dt as dt_util


def stub_alert(aioclient_mock: AiohttpClientMocker, alert_id) -> None:
    """Stub an alert."""
    aioclient_mock.get(
        f"https://alerts.home-assistant.io/alerts/{alert_id}.json",
        json={"title": f"Title for {alert_id}", "content": f"Content for {alert_id}"},
    )


def expected_learn_more_url(alert_id: str, supervisor: bool) -> str | None:
    """Return the expected link of an alert in alerts_1.json."""
    # aladdin_connect is the only alert with a resolved_in_version
    if supervisor and alert_id == "aladdin_connect":
        return "homeassistant://config/updates"
    return None


@pytest.fixture(autouse=True)
async def setup_repairs(hass: HomeAssistant) -> None:
    """Set up the repairs integration."""
    assert await async_setup_component(hass, REPAIRS_DOMAIN, {REPAIRS_DOMAIN: {}})


@pytest.mark.parametrize(
    ("ha_version", "supervisor_info", "expected_alerts"),
    [
        (
            "2022.7.0",
            {"version": "2022.11.0"},
            [
                ("aladdin_connect", "aladdin_connect"),
                ("dark_sky", "darksky"),
                ("hassio", "hassio"),
                ("hikvision", "hikvision"),
                ("hikvision", "hikvisioncam"),
                ("hive_us", "hive"),
                ("homematicip_cloud", "homematicip_cloud"),
                ("logi_circle", "logi_circle"),
                ("neato", "neato"),
                ("nest", "nest"),
                ("senseme", "senseme"),
                ("sochain", "sochain"),
            ],
        ),
        (
            "2022.8.0",
            {"version": "2022.11.1"},
            [
                ("dark_sky", "darksky"),
                ("hikvision", "hikvision"),
                ("hikvision", "hikvisioncam"),
                ("hive_us", "hive"),
                ("homematicip_cloud", "homematicip_cloud"),
                ("logi_circle", "logi_circle"),
                ("neato", "neato"),
                ("nest", "nest"),
                ("senseme", "senseme"),
                ("sochain", "sochain"),
            ],
        ),
        (
            "2021.10.0",
            None,
            [
                ("aladdin_connect", "aladdin_connect"),
                ("dark_sky", "darksky"),
                ("hikvision", "hikvision"),
                ("hikvision", "hikvisioncam"),
                ("homematicip_cloud", "homematicip_cloud"),
                ("logi_circle", "logi_circle"),
                ("neato", "neato"),
                ("nest", "nest"),
                ("senseme", "senseme"),
                ("sochain", "sochain"),
            ],
        ),
    ],
)
async def test_alerts(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    ha_version: str,
    supervisor_info: dict[str, str] | None,
    expected_alerts: list[tuple[str, str]],
) -> None:
    """Test creating issues based on alerts."""

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        "https://alerts.home-assistant.io/alerts.json",
        text=await async_load_fixture(hass, "alerts_1.json", DOMAIN),
    )
    for alert in expected_alerts:
        stub_alert(aioclient_mock, alert[0])

    activated_components = (
        "aladdin_connect",
        "darksky",
        "hikvision",
        "hikvisioncam",
        "hive",
        "homematicip_cloud",
        "logi_circle",
        "neato",
        "nest",
        "senseme",
        "sochain",
    )
    for domain in activated_components:
        hass.config.components.add(domain)

    if supervisor_info is not None:
        hass.config.components.add("hassio")

    with (
        patch(
            "homeassistant.components.homeassistant_alerts.coordinator.__version__",
            ha_version,
        ),
        patch(
            "homeassistant.components.homeassistant_alerts.coordinator.is_hassio",
            return_value=supervisor_info is not None,
        ),
        patch(
            "homeassistant.components.homeassistant_alerts.coordinator.get_supervisor_info",
            return_value=supervisor_info,
        ),
    ):
        assert await async_setup_component(hass, DOMAIN, {})

    client = await hass_ws_client(hass)

    await client.send_json({"id": 1, "type": "repairs/list_issues"})
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {
        "issues": [
            {
                "breaks_in_ha_version": None,
                "created": ANY,
                "dismissed_version": None,
                "domain": DOMAIN,
                "ignored": False,
                "is_fixable": False,
                "issue_id": f"{alert_id}.markdown_{integration}",
                "issue_domain": integration,
                "learn_more_url": expected_learn_more_url(
                    alert_id, supervisor_info is not None
                ),
                "severity": "warning",
                "translation_key": "alert",
                "translation_placeholders": {
                    "title": f"Title for {alert_id}",
                    "description": f"Content for {alert_id}",
                },
            }
            for alert_id, integration in expected_alerts
        ]
    }


@pytest.mark.parametrize(
    ("core_update_state", "expected_url"),
    [
        (
            "on",
            "homeassistant://config/updates"
            "?more-info-entity-id=update.home_assistant_core_update",
        ),
        (None, "homeassistant://config/updates"),
    ],
)
async def test_alert_links_to_core_update(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    core_update_state: str | None,
    expected_url: str,
) -> None:
    """Test an alert resolved by a Core update links to the Core update entity."""
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        "https://alerts.home-assistant.io/alerts.json",
        text=await async_load_fixture(hass, "alerts_1.json", DOMAIN),
    )
    stub_alert(aioclient_mock, "aladdin_connect")
    hass.config.components.add("aladdin_connect")

    entry = entity_registry.async_get_or_create(
        "update",
        "hassio",
        "home_assistant_core_version_latest",
        suggested_object_id="home_assistant_core_update",
    )
    if core_update_state is not None:
        hass.states.async_set(entry.entity_id, core_update_state)

    with (
        patch(
            "homeassistant.components.homeassistant_alerts.coordinator.__version__",
            "2022.7.0",
        ),
        patch(
            "homeassistant.components.homeassistant_alerts.coordinator.is_hassio",
            return_value=True,
        ),
    ):
        assert await async_setup_component(hass, DOMAIN, {})

    issue = issue_registry.async_get_issue(
        DOMAIN, "aladdin_connect.markdown_aladdin_connect"
    )
    assert issue is not None
    assert issue.learn_more_url == expected_url


@pytest.mark.parametrize(
    (
        "ha_version",
        "supervisor_info",
        "initial_components",
        "late_components",
        "initial_alerts",
        "late_alerts",
    ),
    [
        (
            "2022.7.0",
            {"version": "2022.11.0"},
            ["aladdin_connect", "darksky"],
            [
                "hassio",
                "hikvision",
                "hikvisioncam",
                "hive",
                "homematicip_cloud",
                "logi_circle",
                "neato",
                "nest",
                "senseme",
                "sochain",
            ],
            [
                ("aladdin_connect", "aladdin_connect"),
                ("dark_sky", "darksky"),
            ],
            [
                ("aladdin_connect", "aladdin_connect"),
                ("dark_sky", "darksky"),
                ("hassio", "hassio"),
                ("hikvision", "hikvision"),
                ("hikvision", "hikvisioncam"),
                ("hive_us", "hive"),
                ("homematicip_cloud", "homematicip_cloud"),
                ("logi_circle", "logi_circle"),
                ("neato", "neato"),
                ("nest", "nest"),
                ("senseme", "senseme"),
                ("sochain", "sochain"),
            ],
        ),
        (
            "2022.8.0",
            {"version": "2022.11.1"},
            ["aladdin_connect", "darksky"],
            [
                "hassio",
                "hikvision",
                "hikvisioncam",
                "hive",
                "homematicip_cloud",
                "logi_circle",
                "neato",
                "nest",
                "senseme",
                "sochain",
            ],
            [
                ("dark_sky", "darksky"),
            ],
            [
                ("dark_sky", "darksky"),
                ("hikvision", "hikvision"),
                ("hikvision", "hikvisioncam"),
                ("hive_us", "hive"),
                ("homematicip_cloud", "homematicip_cloud"),
                ("logi_circle", "logi_circle"),
                ("neato", "neato"),
                ("nest", "nest"),
                ("senseme", "senseme"),
                ("sochain", "sochain"),
            ],
        ),
        (
            "2021.10.0",
            None,
            ["aladdin_connect", "darksky"],
            [
                "hikvision",
                "hikvisioncam",
                "hive",
                "homematicip_cloud",
                "logi_circle",
                "neato",
                "nest",
                "senseme",
                "sochain",
            ],
            [
                ("aladdin_connect", "aladdin_connect"),
                ("dark_sky", "darksky"),
            ],
            [
                ("aladdin_connect", "aladdin_connect"),
                ("dark_sky", "darksky"),
                ("hikvision", "hikvision"),
                ("hikvision", "hikvisioncam"),
                ("homematicip_cloud", "homematicip_cloud"),
                ("logi_circle", "logi_circle"),
                ("neato", "neato"),
                ("nest", "nest"),
                ("senseme", "senseme"),
                ("sochain", "sochain"),
            ],
        ),
    ],
)
async def test_alerts_refreshed_on_component_load(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    ha_version: str,
    supervisor_info: dict[str, str] | None,
    initial_components: list[str],
    late_components: list[str],
    initial_alerts: list[tuple[str, str]],
    late_alerts: list[tuple[str, str]],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test alerts are refreshed when components are loaded."""

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        "https://alerts.home-assistant.io/alerts.json",
        text=await async_load_fixture(hass, "alerts_1.json", DOMAIN),
    )
    for alert in initial_alerts:
        stub_alert(aioclient_mock, alert[0])
    for alert in late_alerts:
        stub_alert(aioclient_mock, alert[0])

    for domain in initial_components:
        hass.config.components.add(domain)

    with (
        patch(
            "homeassistant.components.homeassistant_alerts.coordinator.__version__",
            ha_version,
        ),
        patch(
            "homeassistant.components.homeassistant_alerts.coordinator.is_hassio",
            return_value=supervisor_info is not None,
        ),
        patch(
            "homeassistant.components.homeassistant_alerts.coordinator.get_supervisor_info",
            return_value=supervisor_info,
        ),
    ):
        assert await async_setup_component(hass, DOMAIN, {})

        client = await hass_ws_client(hass)

        await client.send_json({"id": 1, "type": "repairs/list_issues"})
        msg = await client.receive_json()
        assert msg["success"]
        assert msg["result"] == {
            "issues": [
                {
                    "breaks_in_ha_version": None,
                    "created": ANY,
                    "dismissed_version": None,
                    "domain": DOMAIN,
                    "ignored": False,
                    "is_fixable": False,
                    "issue_id": f"{alert}.markdown_{integration}",
                    "issue_domain": integration,
                    "learn_more_url": expected_learn_more_url(
                        alert, supervisor_info is not None
                    ),
                    "severity": "warning",
                    "translation_key": "alert",
                    "translation_placeholders": {
                        "title": f"Title for {alert}",
                        "description": f"Content for {alert}",
                    },
                }
                for alert, integration in initial_alerts
            ]
        }

    with (
        patch(
            "homeassistant.components.homeassistant_alerts.coordinator.__version__",
            ha_version,
        ),
        patch(
            "homeassistant.components.homeassistant_alerts.coordinator.is_hassio",
            return_value=supervisor_info is not None,
        ),
        patch(
            "homeassistant.components.homeassistant_alerts.coordinator.get_supervisor_info",
            return_value=supervisor_info,
        ),
    ):
        # Fake component_loaded events and wait for debounce
        for domain in late_components:
            hass.config.components.add(domain)
            hass.bus.async_fire(EVENT_COMPONENT_LOADED, {ATTR_COMPONENT: domain})
        freezer.tick(COMPONENT_LOADED_COOLDOWN + 1)
        await hass.async_block_till_done()

        client = await hass_ws_client(hass)

        await client.send_json({"id": 2, "type": "repairs/list_issues"})
        msg = await client.receive_json()
        assert msg["success"]
        assert msg["result"] == {
            "issues": [
                {
                    "breaks_in_ha_version": None,
                    "created": ANY,
                    "dismissed_version": None,
                    "domain": DOMAIN,
                    "ignored": False,
                    "is_fixable": False,
                    "issue_id": f"{alert}.markdown_{integration}",
                    "issue_domain": integration,
                    "learn_more_url": expected_learn_more_url(
                        alert, supervisor_info is not None
                    ),
                    "severity": "warning",
                    "translation_key": "alert",
                    "translation_placeholders": {
                        "title": f"Title for {alert}",
                        "description": f"Content for {alert}",
                    },
                }
                for alert, integration in late_alerts
            ]
        }


@pytest.mark.parametrize(
    ("ha_version", "fixture", "expected_alerts"),
    [
        (
            "2022.7.0",
            "alerts_no_integrations.json",
            [
                ("dark_sky", "darksky"),
            ],
        ),
        (
            "2022.7.0",
            "alerts_no_package.json",
            [
                ("dark_sky", "darksky"),
                ("hikvision", "hikvision"),
            ],
        ),
    ],
)
async def test_bad_alerts(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    ha_version: str,
    fixture: str,
    expected_alerts: list[tuple[str, str]],
) -> None:
    """Test creating issues based on alerts."""
    fixture_content = await async_load_fixture(hass, fixture, DOMAIN)
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        "https://alerts.home-assistant.io/alerts.json",
        text=fixture_content,
    )
    for alert in json.loads(fixture_content):
        stub_alert(aioclient_mock, alert["id"])

    activated_components = (
        "darksky",
        "hikvision",
        "hikvisioncam",
    )
    for domain in activated_components:
        hass.config.components.add(domain)

    with patch(
        "homeassistant.components.homeassistant_alerts.coordinator.__version__",
        ha_version,
    ):
        assert await async_setup_component(hass, DOMAIN, {})

    client = await hass_ws_client(hass)

    await client.send_json({"id": 1, "type": "repairs/list_issues"})
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {
        "issues": [
            {
                "breaks_in_ha_version": None,
                "created": ANY,
                "dismissed_version": None,
                "domain": DOMAIN,
                "ignored": False,
                "is_fixable": False,
                "issue_id": f"{alert_id}.markdown_{integration}",
                "issue_domain": integration,
                "learn_more_url": None,
                "severity": "warning",
                "translation_key": "alert",
                "translation_placeholders": {
                    "title": f"Title for {alert_id}",
                    "description": f"Content for {alert_id}",
                },
            }
            for alert_id, integration in expected_alerts
        ]
    }


async def test_no_alerts(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test creating issues based on alerts."""

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        "https://alerts.home-assistant.io/alerts.json",
        text="",
    )

    assert await async_setup_component(hass, DOMAIN, {})

    client = await hass_ws_client(hass)

    await client.send_json({"id": 1, "type": "repairs/list_issues"})
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {"issues": []}


@pytest.mark.parametrize(
    ("ha_version", "fixture_1", "expected_alerts_1", "fixture_2", "expected_alerts_2"),
    [
        (
            "2022.7.0",
            "alerts_1.json",
            [
                ("aladdin_connect", "aladdin_connect"),
                ("dark_sky", "darksky"),
                ("hikvision", "hikvision"),
                ("hikvision", "hikvisioncam"),
                ("hive_us", "hive"),
                ("homematicip_cloud", "homematicip_cloud"),
                ("logi_circle", "logi_circle"),
                ("neato", "neato"),
                ("nest", "nest"),
                ("senseme", "senseme"),
                ("sochain", "sochain"),
            ],
            "alerts_2.json",
            [
                ("dark_sky", "darksky"),
                ("hikvision", "hikvision"),
                ("hikvision", "hikvisioncam"),
                ("hive_us", "hive"),
                ("homematicip_cloud", "homematicip_cloud"),
                ("logi_circle", "logi_circle"),
                ("neato", "neato"),
                ("nest", "nest"),
                ("senseme", "senseme"),
                ("sochain", "sochain"),
            ],
        ),
        (
            "2022.7.0",
            "alerts_2.json",
            [
                ("dark_sky", "darksky"),
                ("hikvision", "hikvision"),
                ("hikvision", "hikvisioncam"),
                ("hive_us", "hive"),
                ("homematicip_cloud", "homematicip_cloud"),
                ("logi_circle", "logi_circle"),
                ("neato", "neato"),
                ("nest", "nest"),
                ("senseme", "senseme"),
                ("sochain", "sochain"),
            ],
            "alerts_1.json",
            [
                ("aladdin_connect", "aladdin_connect"),
                ("dark_sky", "darksky"),
                ("hikvision", "hikvision"),
                ("hikvision", "hikvisioncam"),
                ("hive_us", "hive"),
                ("homematicip_cloud", "homematicip_cloud"),
                ("logi_circle", "logi_circle"),
                ("neato", "neato"),
                ("nest", "nest"),
                ("senseme", "senseme"),
                ("sochain", "sochain"),
            ],
        ),
    ],
)
async def test_alerts_change(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    ha_version: str,
    fixture_1: str,
    expected_alerts_1: list[tuple[str, str]],
    fixture_2: str,
    expected_alerts_2: list[tuple[str, str]],
) -> None:
    """Test creating issues based on alerts."""
    fixture_1_content = await async_load_fixture(hass, fixture_1, DOMAIN)
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        "https://alerts.home-assistant.io/alerts.json",
        text=fixture_1_content,
    )
    for alert in json.loads(fixture_1_content):
        stub_alert(aioclient_mock, alert["id"])

    activated_components = (
        "aladdin_connect",
        "darksky",
        "hikvision",
        "hikvisioncam",
        "hive",
        "homematicip_cloud",
        "logi_circle",
        "neato",
        "nest",
        "senseme",
        "sochain",
    )
    for domain in activated_components:
        hass.config.components.add(domain)

    with patch(
        "homeassistant.components.homeassistant_alerts.coordinator.__version__",
        ha_version,
    ):
        assert await async_setup_component(hass, DOMAIN, {})

    now = dt_util.utcnow()

    client = await hass_ws_client(hass)

    await client.send_json({"id": 1, "type": "repairs/list_issues"})
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"]["issues"] == unordered(
        [
            {
                "breaks_in_ha_version": None,
                "created": ANY,
                "dismissed_version": None,
                "domain": DOMAIN,
                "ignored": False,
                "is_fixable": False,
                "issue_id": f"{alert_id}.markdown_{integration}",
                "issue_domain": integration,
                "learn_more_url": None,
                "severity": "warning",
                "translation_key": "alert",
                "translation_placeholders": {
                    "title": f"Title for {alert_id}",
                    "description": f"Content for {alert_id}",
                },
            }
            for alert_id, integration in expected_alerts_1
        ]
    )

    fixture_2_content = await async_load_fixture(hass, fixture_2, DOMAIN)
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        "https://alerts.home-assistant.io/alerts.json",
        text=fixture_2_content,
    )
    for alert in json.loads(fixture_2_content):
        stub_alert(aioclient_mock, alert["id"])

    future = now + UPDATE_INTERVAL + timedelta(seconds=1)
    async_fire_time_changed(hass, future)
    await hass.async_block_till_done()

    await client.send_json({"id": 2, "type": "repairs/list_issues"})
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"]["issues"] == unordered(
        [
            {
                "breaks_in_ha_version": None,
                "created": ANY,
                "dismissed_version": None,
                "domain": DOMAIN,
                "ignored": False,
                "is_fixable": False,
                "issue_id": f"{alert_id}.markdown_{integration}",
                "issue_domain": integration,
                "learn_more_url": None,
                "severity": "warning",
                "translation_key": "alert",
                "translation_placeholders": {
                    "title": f"Title for {alert_id}",
                    "description": f"Content for {alert_id}",
                },
            }
            for alert_id, integration in expected_alerts_2
        ]
    )


async def test_alerts_refresh(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    issue_registry: ir.IssueRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test ignored alerts are kept while valid and stale alerts are deleted."""
    # Alerts created before a restart are loaded as inactive
    hass_storage[ir.STORAGE_KEY] = {
        "version": ir.STORAGE_VERSION_MAJOR,
        "minor_version": ir.STORAGE_VERSION_MINOR,
        "data": {
            "issues": [
                {
                    "config_entry_id": None,
                    "config_subentry_id": None,
                    "created": "2022-07-19T09:41:13.746514+00:00",
                    "dismissed_version": "2022.6.0",
                    "domain": DOMAIN,
                    "is_persistent": False,
                    "issue_id": "dark_sky.markdown_darksky",
                },
                {
                    "config_entry_id": None,
                    "config_subentry_id": None,
                    "created": "2022-07-19T09:41:13.746514+00:00",
                    "dismissed_version": None,
                    "domain": DOMAIN,
                    "is_persistent": False,
                    "issue_id": "stale.markdown_stale",
                },
            ]
        },
    }
    await issue_registry.async_load()

    alerts = await async_load_json_array_fixture(hass, "alerts_1.json", DOMAIN)
    aioclient_mock.get("https://alerts.home-assistant.io/alerts.json", json=alerts)
    for alert in alerts:
        stub_alert(aioclient_mock, alert["id"])
    hass.config.components.update(("darksky", "hikvision"))

    with patch(
        "homeassistant.components.homeassistant_alerts.coordinator.__version__",
        "2022.7.0",
    ):
        assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    # The ignored alert is still ignored, the stale alert is deleted
    assert set(issue_registry.issues) == {
        (DOMAIN, "dark_sky.markdown_darksky"),
        (DOMAIN, "hikvision.markdown_hikvision"),
    }
    issue = issue_registry.async_get_issue(DOMAIN, "dark_sky.markdown_darksky")
    assert issue.active
    assert issue.dismissed_version == "2022.6.0"

    # The dark_sky alert is updated but fetching it times out, the hikvision
    # alert is resolved
    dark_sky = next(alert for alert in alerts if alert["id"] == "dark_sky")
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        "https://alerts.home-assistant.io/alerts.json",
        json=[dark_sky | {"updated": "2022-08-01T00:00:00.000Z"}],
    )
    aioclient_mock.get(
        "https://alerts.home-assistant.io/alerts/dark_sky.json", exc=TimeoutError
    )
    events = async_capture_events(hass, ir.EVENT_REPAIRS_ISSUE_REGISTRY_UPDATED)

    with patch(
        "homeassistant.components.homeassistant_alerts.coordinator.__version__",
        "2022.7.0",
    ):
        async_fire_time_changed(hass, dt_util.utcnow() + UPDATE_INTERVAL)
        await hass.async_block_till_done()

    assert set(issue_registry.issues) == {(DOMAIN, "dark_sky.markdown_darksky")}
    issue = issue_registry.async_get_issue(DOMAIN, "dark_sky.markdown_darksky")
    assert issue.dismissed_version == "2022.6.0"
    assert [event.data for event in events] == [
        {
            "action": "remove",
            "domain": DOMAIN,
            "issue_id": "hikvision.markdown_hikvision",
        }
    ]
