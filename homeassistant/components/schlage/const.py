"""Constants for the Schlage integration."""

from datetime import timedelta
import json
import logging

import aiohttp
from botocore.exceptions import BotoCoreError
from pycognito.exceptions import WarrantException
from pyschlage.exceptions import Error as SchlageError, NotAuthorizedError
import requests

DOMAIN = "schlage"
LOGGER = logging.getLogger(__package__)
MANUFACTURER = "Schlage"
UPDATE_INTERVAL = timedelta(seconds=30)

AUTH_ERRORS = (NotAuthorizedError, WarrantException)
API_ERRORS = (
    SchlageError,
    aiohttp.ClientError,
    TimeoutError,
    BotoCoreError,
    requests.RequestException,
    json.JSONDecodeError,
    UnicodeDecodeError,
)
