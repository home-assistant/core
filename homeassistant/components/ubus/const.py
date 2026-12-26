"""Constants for the OpenWrt (ubus) integration."""

from datetime import timedelta

DOMAIN = "ubus"

# --- Config entry schema versions -------------------------------------------
# Version 1 (CEV 1): legacy single-router entry — the data *is* one router's
#   connection (host, username, password, ...), and may still carry the
#   removed dhcp_software key.
# Version 2 (CEV 2): legacy single-router entry as the released integration
#   writes it (minor version 1): the same flat connection data with
#   dhcp_software already dropped.
# Version 3 (CEV 3): zone entry — the entry is a zone, its routers are
#   subentries, and the entry carries the zone binding plus options.
# The migration converts every legacy entry (CEV 1 or CEV 2) to CEV 3
# (§11 of DESIGN.md).
CEV_1 = 1
CEV_2 = 2
CEV_3 = 3
LEGACY_VERSIONS = (CEV_1, CEV_2)
SCHEMA_VERSION = CEV_3

# --- Zone binding (entry data, CEV 3) ---------------------------------------
CONF_ZONE = "zone"
DEFAULT_ZONE = "zone.home"

# --- Options (entry.options) -------------------------------------------------
# The keep-home window W (§8): sighting freshness, absence stickiness and
# router liveness all read it. Floor is twice the polling interval; no ceiling.
CONF_CONSIDER_HOME = "consider_home"
DEFAULT_CONSIDER_HOME = 180  # seconds
POLL_INTERVAL = 30  # seconds; the zone coordinator's interval
MIN_CONSIDER_HOME = 2 * POLL_INTERVAL  # 60 seconds

# --- Router subentry ---------------------------------------------------------
SUBENTRY_TYPE_ROUTER = "router"
# A subentry's unique_id is the router's address, so core's per-entry subentry
# uniqueness gives "one router per address within the entry"; the subentry flow
# additionally rejects an address another entry already configures (§6).

# Router connection (subentry data) — reuses the Core CONF_* names.
CONF_DHCP_SOFTWARE = "dhcp_software"

DEFAULT_SSL = False
DEFAULT_VERIFY_SSL = True

# --- Poll queue (§4) ---------------------------------------------------------
# Installation-wide cap on concurrently running polls.
MAX_CONCURRENT_POLLS = 8

# --- Repairs / thresholds (§9) ----------------------------------------------
# A router that has not answered a poll successfully for this long raises the
# router-unreachable repair. A separate notification clock: it never feeds
# completeness and never writes a router off.
ROUTER_UNREACHABLE_THRESHOLD = timedelta(minutes=10)

# --- Component-scoped storage (hass.data) ------------------------------------
# The presence engine and the poll queue live in hass.data[DOMAIN] so they
# outlive every config entry and coordinator.
DATA_KEY = DOMAIN

# --- Signals -----------------------------------------------------------------
# The engine fires this component-scoped event carrying the MACs whose state
# changed; trackers receive their own verdicts through engine.subscribe (§4),
# not through this event.
SIGNAL_CLIENTS_UPDATED = f"{DOMAIN}_clients_updated"

# --- Repair issue ids / translation keys -------------------------------------
ISSUE_ROUTER_UNREACHABLE = "router_unreachable"
ISSUE_ROUTER_NO_INTERFACES = "router_no_interfaces"
ISSUE_INVALID_AUTH = "invalid_auth"
ISSUE_ZONE_MISSING = "zone_missing"
ISSUE_ZONE_CONTESTED = "zone_contested"
ISSUE_ZONE_UNSET = "zone_unset"
ISSUE_MIGRATION_ZONE = "migration_zone"
ISSUE_MIGRATION_CONFLICT = "migration_conflict"
ISSUE_MIGRATION_CONFLICT_IDENTICAL = "migration_conflict_identical"
