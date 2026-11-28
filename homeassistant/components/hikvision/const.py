"""Constants for the Hikvision integration."""

DOMAIN = "hikvision"

# The registry IDs of the earlier copies a repair offered, and the user did not
# keep: a setup does not ask about them again.
CONF_DECLINED = "declined_copies"
# Whether pyHik made up the entry's unique ID, a random one, because the device's
# own ID is too short. Not known for entries created before it was recorded.
CONF_RANDOM_ID = "random_id"
# Whether only the user confirmed it, not the device: an ID the device gives as its
# own is still checked against the entry's. The stable ID pyHik derived when the
# user confirmed the device, if it was one, checked at the next reauthentication.
CONF_CONFIRMED_ID = "confirmed_id"
# The IDs other devices at the entry's address gave as their own: the copies under
# them are not those of made-up IDs, even with the form of one.
CONF_OWN_IDS = "own_ids"

# Default values
DEFAULT_PORT = 80
