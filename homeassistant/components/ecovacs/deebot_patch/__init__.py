"""Temporary login2 patch for the Ecovacs integration."""

from importlib.metadata import version
from typing import NoReturn


class PatchContractError(Exception):
    """deebot-client does not match the temporary patch contract."""


def _fail(what: str) -> NoReturn:
    raise PatchContractError(
        f"deebot-client {version('deebot-client')} is incompatible with the temporary Ecovacs login2 patch: {what}"
    )
