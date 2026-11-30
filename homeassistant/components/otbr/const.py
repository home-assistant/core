"""Constants for the OpenThread Border Router integration."""

from python_otbr_api import PENDING_DATASET_TIMEOUT

DOMAIN = "otbr"

DEFAULT_CHANNEL = 15

# Seconds per REST API call.
API_TIMEOUT = 10
# Two reads within the API timeout, then the write waiting for the leader.
WRITE_WINDOW_S = 2 * API_TIMEOUT + PENDING_DATASET_TIMEOUT
