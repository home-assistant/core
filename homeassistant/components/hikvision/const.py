"""Constants for the Hikvision integration."""

DOMAIN = "hikvision"

# The registry IDs of the earlier copies a repair offered, and the user did not
# keep: a setup does not ask about them again.
CONF_DECLINED = "declined_copies"
# True if pyHik made up the entry's unique ID at random; absent if not known.
CONF_RANDOM_ID = "random_id"
# Set by the user's confirmation: True, or the derived ID the device then gave.
CONF_CONFIRMED_ID = "confirmed_id"
# The first derived ID a setup saw, for an entry with a random ID.
CONF_DERIVED_ID = "stable_id"

# Default values
DEFAULT_PORT = 80

# The key of the data of the repair issues for the entry they are about.
ISSUE_ENTRY_ID = "entry_id"
