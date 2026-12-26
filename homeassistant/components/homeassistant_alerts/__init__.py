"""The Home Assistant alerts integration."""

import logging

from homeassistant.components.hassio import async_check_core_updates
from homeassistant.const import EVENT_COMPONENT_LOADED
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.issue_registry import (
    IssueSeverity,
    async_create_issue,
    async_refresh_issues,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import ConfigType
from homeassistant.setup import EventComponentLoaded

from .const import COMPONENT_LOADED_COOLDOWN, DOMAIN, REQUEST_TIMEOUT
from .coordinator import AlertUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)

UPDATES_URL = "homeassistant://config/updates"


@callback
def _async_core_update_url(hass: HomeAssistant) -> str:
    """Return a link to the place where the user can update Home Assistant Core."""
    entity_id = er.async_get(hass).async_get_entity_id(
        "update", "hassio", "home_assistant_core_version_latest"
    )
    if entity_id is None or hass.states.get(entity_id) is None:
        return UPDATES_URL
    return f"{UPDATES_URL}?more-info-entity-id={entity_id}"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up alerts."""
    last_alerts: dict[str, str | None] = {}
    checked_fixes: set[tuple[str, str]] = set()

    async def async_update_alerts() -> None:
        nonlocal last_alerts

        active_alerts: dict[str, str | None] = {}

        # All issues of the domain are alerts, including inactive ones from before
        # a restart which are not in last_alerts
        with async_refresh_issues(hass, DOMAIN) as refresh:
            for issue_id, alert in coordinator.data.items():
                # Skip creation if already created and not updated since then
                if (
                    issue_id in last_alerts
                    and alert.date_updated == last_alerts[issue_id]
                ):
                    active_alerts[issue_id] = alert.date_updated
                    refresh.async_keep([issue_id])
                    continue

                # Fetch alert to get title + description
                try:
                    response = await async_get_clientsession(hass).get(
                        f"https://alerts.home-assistant.io/alerts/{alert.alert_id}.json",
                        timeout=REQUEST_TIMEOUT,
                    )
                except TimeoutError:
                    _LOGGER.warning("Error fetching %s: timeout", alert.filename)
                    refresh.async_keep([issue_id])
                    continue

                alert_content = await response.json()
                async_create_issue(
                    hass,
                    DOMAIN,
                    issue_id,
                    is_fixable=False,
                    issue_domain=alert.integration,
                    # Only the Supervisor can update Home Assistant Core
                    learn_more_url=(
                        _async_core_update_url(hass)
                        if coordinator.supervisor
                        and alert.resolved_in_version is not None
                        else None
                    ),
                    severity=IssueSeverity.WARNING,
                    translation_key="alert",
                    translation_placeholders={
                        "title": alert_content["title"],
                        "description": alert_content["content"],
                    },
                )
                active_alerts[issue_id] = alert.date_updated

        last_alerts = active_alerts

    @callback
    def async_schedule_update_alerts() -> None:
        if not coordinator.last_update_success:
            return

        active_fixes = {
            (alert.alert_id, alert.resolved_in_version)
            for alert in coordinator.data.values()
            if alert.resolved_in_version is not None
        }
        checked_fixes.intersection_update(active_fixes)
        if active_fixes != checked_fixes and async_check_core_updates(hass):
            checked_fixes.update(active_fixes)

        hass.async_create_background_task(
            async_update_alerts(), "homeassistant_alerts update", eager_start=True
        )

    coordinator = AlertUpdateCoordinator(hass)
    coordinator.async_add_listener(async_schedule_update_alerts)

    async def initial_refresh(hass: HomeAssistant) -> None:
        refresh_debouncer = Debouncer(
            hass,
            _LOGGER,
            cooldown=COMPONENT_LOADED_COOLDOWN,
            immediate=False,
            function=coordinator.async_refresh,
            background=True,
        )

        @callback
        def _component_loaded(_: Event[EventComponentLoaded]) -> None:
            refresh_debouncer.async_schedule_call()

        await coordinator.async_refresh()
        hass.bus.async_listen(EVENT_COMPONENT_LOADED, _component_loaded)

    async_at_started(hass, initial_refresh)

    return True
