"""Track Zabbix discovery and measurement send results."""

from dataclasses import dataclass, field
import logging

_LOGGER = logging.getLogger(__package__)


@dataclass(slots=True)
class _SendStats:
    """Track failed sends separately from valid replies that reject items."""

    kind: str
    failures: int = 0
    rejections: int = 0
    reported_failures: set[str] = field(default_factory=set)

    def record_failure(self, err: Exception) -> None:
        """Report each exception class and errno once per outage."""
        reason = type(err).__name__
        if isinstance(err, OSError) and type(err.errno) is int:
            reason = f"{reason} (errno={err.errno})"

        log = _LOGGER.debug if reason in self.reported_failures else _LOGGER.error
        self.reported_failures.add(reason)
        self.failures += 1
        log("Zabbix error for %s: %s", self.kind, reason)

    def record_response(self, processed: int, failed: int, total: int) -> bool:
        """A valid reply ends an outage even when Zabbix rejects some items."""
        if self.failures:
            _LOGGER.info(
                "Zabbix is responding again for %s (failed sends=%d)",
                self.kind,
                self.failures,
            )
            self.failures = 0
            self.reported_failures.clear()

        if failed or processed != total:
            warn = _LOGGER.debug if self.rejections else _LOGGER.warning
            self.rejections += 1
            warn("Zabbix accepted %d of %d %s", processed, total, self.kind)
            return False

        if self.rejections:
            _LOGGER.info(
                "Zabbix accepted all %s in this batch (batches with rejections=%d)",
                self.kind,
                self.rejections,
            )
            self.rejections = 0
        return True
