"""Constants for the Local Calendar integration."""

from ical.compat import CompatOptions

DOMAIN = "local_calendar"

CONF_CALENDAR_NAME = "calendar_name"
CONF_ICS_FILE = "ics_file"
CONF_IMPORT = "import"
CONF_STORAGE_KEY = "storage_key"

ATTR_CREATE_EMPTY = "create_empty"
ATTR_IMPORT_ICS_FILE = "import_ics_file"

STORAGE_PATH = ".storage/local_calendar.{key}.ics"

ICS_COMPAT_OPTIONS = CompatOptions(
    inverted_dtend=True,
    allow_nonstandard_attendees=True,
)
