"""Platform for Schlage lock integration."""

from datetime import datetime, time
from typing import Any, override

from pyschlage.aio import AccessCode, Lock, NewAccessCode
from pyschlage.code import MultiRecurringSchedule, RecurringSchedule, TemporarySchedule

from homeassistant.components.lock import LockEntity
from homeassistant.core import HomeAssistant, ServiceResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import API_ERRORS, AUTH_ERRORS, DOMAIN
from .coordinator import LockData, SchlageConfigEntry, SchlageDataUpdateCoordinator
from .entity import SchlageEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: SchlageConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Schlage WiFi locks based on a config entry."""
    coordinator = config_entry.runtime_data

    def _add_new_locks(locks: dict[str, LockData]) -> None:
        async_add_entities(
            SchlageLockEntity(coordinator=coordinator, device_id=device_id)
            for device_id in locks
        )

    _add_new_locks(coordinator.data)
    coordinator.new_locks_callbacks.append(_add_new_locks)


class SchlageLockEntity(SchlageEntity, LockEntity):
    """Schlage lock entity."""

    _attr_name = None

    def __init__(
        self, coordinator: SchlageDataUpdateCoordinator, device_id: str
    ) -> None:
        """Initialize a Schlage Lock."""
        super().__init__(coordinator=coordinator, device_id=device_id)
        self._update_attrs()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        if self.device_id in self.coordinator.data:
            self._update_attrs()
        super()._handle_coordinator_update()

    def _update_attrs(self) -> None:
        """Update our internal state attributes."""
        self._attr_is_locked = self._lock.is_locked
        self._attr_is_jammed = self._lock.is_jammed
        self._attr_changed_by = self._lock.last_changed_by()

    @override
    async def async_lock(self, **kwargs: Any) -> None:
        """Lock the device."""
        await self._async_send_command(
            lambda lock: self.coordinator.api.set_locked(lock, True)
        )

    @override
    async def async_unlock(self, **kwargs: Any) -> None:
        """Unlock the device."""
        await self._async_send_command(
            lambda lock: self.coordinator.api.set_locked(lock, False)
        )

    @staticmethod
    def _normalize_code_name(name: str) -> str:
        """Normalize a code name for comparison."""
        return name.lower().strip()

    def _validate_code_name(self, codes: list[AccessCode], name: str) -> None:
        """Validate that the code name doesn't already exist."""
        normalized = self._normalize_code_name(name)
        if any(self._normalize_code_name(code.name) == normalized for code in codes):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="schlage_name_exists",
                translation_placeholders={"name": name},
            )

    def _validate_code_value(self, codes: list[AccessCode], code: str) -> None:
        """Validate that the code value doesn't already exist."""
        if any(existing_code.code == code for existing_code in codes):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="schlage_code_exists",
            )

    async def _async_fetch_access_codes(self) -> tuple[Lock, list[AccessCode]]:
        """Fetch access codes from the lock on demand."""
        lock = self._lock
        try:
            codes = await self.coordinator.api.get_access_codes(lock)
        except (*AUTH_ERRORS, *API_ERRORS) as ex:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="schlage_refresh_failed",
            ) from ex
        return lock, codes

    async def add_code(
        self,
        name: str,
        code: str,
        notify_on_use: bool = True,
        start_datetime: datetime | None = None,
        end_datetime: datetime | None = None,
    ) -> None:
        """Add a lock code."""
        has_start = start_datetime is not None
        has_end = end_datetime is not None

        if has_start != has_end:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="schlage_temporary_dates_required",
            )

        schedule = None
        if start_datetime is not None and end_datetime is not None:
            tz = dt_util.get_default_time_zone()
            start_aware = (
                start_datetime.replace(tzinfo=tz)
                if start_datetime.tzinfo is None
                else start_datetime
            )
            end_aware = (
                end_datetime.replace(tzinfo=tz)
                if end_datetime.tzinfo is None
                else end_datetime
            )
            try:
                schedule = TemporarySchedule.from_aware(start_aware, end_aware, tz)
            except ValueError as ex:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="schlage_invalid_schedule_timezone",
                ) from ex
            if dt_util.as_utc(start_aware) >= dt_util.as_utc(end_aware):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="schlage_start_after_end",
                )

        lock, codes = await self._async_fetch_access_codes()
        self._validate_code_name(codes, name)
        self._validate_code_value(codes, code)

        access_code = NewAccessCode(
            name=name,
            code=code,
            notify_on_use=notify_on_use,
            schedule=schedule,
        )
        try:
            await self.coordinator.api.add_access_code(lock, access_code)
        except (*AUTH_ERRORS, *API_ERRORS) as ex:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="schlage_add_code_failed",
            ) from ex
        await self.coordinator.async_request_refresh()

    async def delete_code(self, name: str) -> None:
        """Delete a lock code."""
        _, codes = await self._async_fetch_access_codes()

        normalized = self._normalize_code_name(name)
        code_to_delete = next(
            (
                code_data
                for code_data in codes
                if self._normalize_code_name(code_data.name) == normalized
            ),
            None,
        )

        if not code_to_delete:
            # Code not found in defined codes, operation successful
            return

        try:
            await self.coordinator.api.delete_access_code(code_to_delete)
        except (*AUTH_ERRORS, *API_ERRORS) as ex:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="schlage_delete_code_failed",
            ) from ex
        await self.coordinator.async_request_refresh()

    @staticmethod
    def _serialize_recurring(schedule: RecurringSchedule) -> dict[str, Any]:
        """Serialize a single RecurringSchedule to a dict."""
        return {
            "days_of_week": {
                "sun": schedule.days_of_week.sun,
                "mon": schedule.days_of_week.mon,
                "tue": schedule.days_of_week.tue,
                "wed": schedule.days_of_week.wed,
                "thu": schedule.days_of_week.thu,
                "fri": schedule.days_of_week.fri,
                "sat": schedule.days_of_week.sat,
            },
            "start_time": time(schedule.start_hour, schedule.start_minute).isoformat(),
            "end_time": time(schedule.end_hour, schedule.end_minute).isoformat(),
        }

    @staticmethod
    def _serialize_schedule(
        schedule: MultiRecurringSchedule | TemporarySchedule | RecurringSchedule | None,
    ) -> dict[str, Any] | None:
        """Serialize a pyschlage schedule."""
        if isinstance(schedule, TemporarySchedule):
            try:
                start, end = schedule.to_aware(dt_util.get_default_time_zone())
            except ValueError:
                start, end = schedule.start, schedule.end
            return {
                "type": "temporary",
                "start_datetime": start.isoformat(),
                "end_datetime": end.isoformat(),
            }
        if isinstance(schedule, MultiRecurringSchedule):
            schedules: list[RecurringSchedule] = []
            if schedule.schedule1 is not None:
                schedules.append(schedule.schedule1)
            if schedule.schedule2 is not None:
                schedules.append(schedule.schedule2)
            windows = [
                SchlageLockEntity._serialize_recurring(sched) for sched in schedules
            ]
            return {"type": "multi_recurring", "windows": windows}
        if isinstance(schedule, RecurringSchedule):
            result = SchlageLockEntity._serialize_recurring(schedule)
            result["type"] = "recurring"
            return result
        return None

    async def get_codes(self) -> ServiceResponse:
        """Get lock codes."""
        _, codes = await self._async_fetch_access_codes()

        return {
            code.access_code_id: {
                "name": code.name,
                "code": code.code,
                "access_code_id": code.access_code_id,
                "schedule": self._serialize_schedule(code.schedule),
            }
            for code in codes
        }
