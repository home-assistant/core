"""Tests for the allowlist direct check checker."""

import astroid
from astroid import nodes
from pylint.testutils import MessageTest, UnittestLinter
from pylint_homeassistant.checkers.allowlist_direct_check import (
    AllowlistDirectCheckChecker,
)
import pytest

from . import assert_adds_messages, assert_no_messages, walk_checker

_MODULE = "homeassistant.components.test_int.services"


@pytest.fixture(name="checker")
def checker_fixture(linter: UnittestLinter) -> AllowlistDirectCheckChecker:
    """Fixture to provide an allowlist direct check checker."""
    return AllowlistDirectCheckChecker(linter)


@pytest.mark.parametrize(
    ("code", "module_name"),
    [
        pytest.param(
            """
from homeassistant.helpers.aiohttp_client import async_get_clientsession

async def download(hass, url):
    allowed = hass.config.is_allowed_external_url(url)
    options = DownloadOptions(allowlist_warn_only=allowed)
    return await async_download_url(hass, url, options)
""",
            _MODULE,
            id="helper",
        ),
        pytest.param(
            """
async def play(hass, device, url):
    if hass.config.is_allowed_external_url(url):
        await device.play_url(url)
""",
            _MODULE,
            id="url_for_library",
        ),
        pytest.param(
            """
def check(hass, cache, url):
    if hass.config.is_allowed_external_url(url):
        return cache.get(url)
""",
            _MODULE,
            id="get_of_other_object",
        ),
        pytest.param(
            """
def check(hass, url):
    requests = {}
    if hass.config.is_allowed_external_url(url):
        return requests.get(url)
""",
            _MODULE,
            id="local_variable_named_requests",
        ),
        pytest.param(
            """
import requests

def check(hass, url, api_url):
    if hass.config.is_allowed_external_url(url):
        requests.get(api_url, params={"url": url})
""",
            _MODULE,
            id="download_of_other_url",
        ),
        pytest.param(
            """
import requests

def check(hass, url):
    if hass.config.is_allowed_external_url(url):
        url = get_api_url(url)
        requests.get(url)
""",
            _MODULE,
            id="url_reassigned",
        ),
        pytest.param(
            """
import requests

def download(hass, url):
    if hass.config.is_allowed_external_url(url):
        requests.get(url, allow_redirects=False)
""",
            _MODULE,
            id="no_redirects",
        ),
        pytest.param(
            """
import requests

def play(hass, library, url):
    if url.startswith(API_URL):
        return requests.get(url)
    if hass.config.is_allowed_external_url(url):
        library.play(url)
""",
            _MODULE,
            id="download_before_check",
        ),
        pytest.param(
            """
import requests

def play(hass, library, url, local):
    if local:
        if hass.config.is_allowed_external_url(url):
            library.play(url)
    else:
        requests.get(url)
""",
            _MODULE,
            id="download_in_other_branch",
        ),
        pytest.param(
            """
import requests

def play(hass, library, url, local):
    if local:
        if hass.config.is_allowed_external_url(url):
            library.play(url)
        return
    requests.get(url)
""",
            _MODULE,
            id="download_after_branch_with_return",
        ),
        pytest.param(
            """
import requests

def play(hass, library, url, kind):
    match kind:
        case "library":
            if hass.config.is_allowed_external_url(url):
                library.play(url)
        case _:
            requests.get(url)
""",
            _MODULE,
            id="download_in_other_case",
        ),
        pytest.param(
            """
import requests

def download(hass, url, follow):
    if hass.config.is_allowed_external_url(url):
        requests.get(url, allow_redirects=follow)
""",
            _MODULE,
            id="variable_redirects",
        ),
        pytest.param(
            """
import requests

def download(hass, url, **kwargs):
    if hass.config.is_allowed_external_url(url):
        requests.get(url, **kwargs)
""",
            _MODULE,
            id="unknown_options",
        ),
        pytest.param(
            """
import requests

def download(hass, url):
    if not (hass.config.is_allowed_external_url(url) or is_hass_url(hass, url)):
        return
    requests.get(url)
""",
            _MODULE,
            id="other_condition_accepts_url",
        ),
        pytest.param(
            """
import requests

def play(hass, library, url):
    if hass.config.is_allowed_external_url(url):
        library.play(url)
    else:
        requests.get(url)
""",
            _MODULE,
            id="download_in_else",
        ),
        pytest.param(
            """
import requests

def play(hass, library, url):
    if hass.config.is_allowed_external_url(url):
        return library.play(url)
    return requests.get(url)
""",
            _MODULE,
            id="download_after_allowed_return",
        ),
        pytest.param(
            """
import requests

def download(hass, url):
    if not hass.config.is_allowed_external_url(url):
        if not is_hass_url(hass, url):
            return
    requests.get(url)
""",
            _MODULE,
            id="not_allowed_does_not_exit",
        ),
        pytest.param(
            """
import requests

def download(hass, url):
    allowed = hass.config.is_allowed_external_url(url)
    if not allowed and not is_hass_url(hass, url):
        return
    requests.get(url)
""",
            _MODULE,
            id="check_in_variable",
        ),
        pytest.param(
            """
import requests

def play(hass, library, url, kind):
    match kind:
        case "library" if hass.config.is_allowed_external_url(url):
            library.play(url)
        case _:
            requests.get(url)
""",
            _MODULE,
            id="check_in_case_guard",
        ),
        pytest.param(
            """
import requests

def download(hass, url):
    return requests.get(url) and hass.config.is_allowed_external_url(url)
""",
            _MODULE,
            id="download_before_check_in_statement",
        ),
        pytest.param(
            """
from homeassistant.helpers.aiohttp_client import async_get_clientsession

async def download(hass, url):
    session = async_get_clientsession(hass)
    if hass.config.is_allowed_external_url(url):
        await session.get(url, max_redirects=1)
""",
            _MODULE,
            id="max_redirects",
        ),
        pytest.param(
            """
import requests

def check(hass, url):
    return hass.config.is_allowed_external_url(url)

def download(url):
    return requests.get(url)
""",
            _MODULE,
            id="download_in_other_function",
        ),
        pytest.param(
            """
import requests

def check(hass, url):
    if hass.config.is_allowed_external_url(url):
        def download():
            requests.get(url)
""",
            _MODULE,
            id="download_in_nested_function",
        ),
        pytest.param(
            """
import requests

def check(hass, url):
    if hass.config.is_allowed_external_url(url):
        return lambda: requests.get(url)
""",
            _MODULE,
            id="download_in_lambda",
        ),
        pytest.param(
            """
def async_get_clientsession():
    return {}

def check(hass, url):
    if hass.config.is_allowed_external_url(url):
        return async_get_clientsession().get(url)
""",
            _MODULE,
            id="local_session_factory",
        ),
        pytest.param(
            """
def check(hass, cache, url):
    if hass.config.is_allowed_external_url(url):
        return cache.async_get_clientsession().get(url)
""",
            _MODULE,
            id="session_factory_of_other_object",
        ),
        pytest.param(
            """
import requests

def download(hass, url):
    if hass.config.is_allowed_path(url):
        requests.get(url)
""",
            _MODULE,
            id="other_config_method",
        ),
        pytest.param(
            """
import requests

def check(policy, url):
    if policy.is_allowed_external_url(url):
        requests.get(url)
""",
            _MODULE,
            id="check_of_other_object",
        ),
        pytest.param(
            """
import requests

def download(hass, url):
    if hass.config.is_allowed_external_url(url):
        requests.get(url)
""",
            "homeassistant.helpers.test_helper",
            id="not_an_integration",
        ),
        pytest.param(
            """
import requests

def test_download(hass, url):
    assert hass.config.is_allowed_external_url(url)
    requests.get(url)
""",
            "tests.components.test_int.test_services",
            id="test_module",
        ),
    ],
)
def test_no_message(
    linter: UnittestLinter,
    checker: AllowlistDirectCheckChecker,
    code: str,
    module_name: str,
) -> None:
    """Test code that is allowed."""
    root_node = astroid.parse(code, module_name)

    with assert_no_messages(linter):
        walk_checker(linter, checker, root_node)


@pytest.mark.parametrize(
    ("code", "module_name"),
    [
        pytest.param(
            """
import requests

def download(hass, url):
    if not hass.config.is_allowed_external_url(url):
        raise ValueError
    return requests.get(url, timeout=10)
""",
            _MODULE,
            id="requests",
        ),
        pytest.param(
            """
import requests

def download(hass, urls):
    for url in urls:
        if hass.config.is_allowed_external_url(url):
            requests.get(url=url)
""",
            _MODULE,
            id="requests_in_loop",
        ),
        pytest.param(
            """
from homeassistant.helpers.aiohttp_client import async_get_clientsession

class Service:
    async def download(self, url):
        if not self.hass.config.is_allowed_external_url(url):
            return
        session = async_get_clientsession(self.hass)
        async with session.get(url) as response:
            await response.read()
""",
            "homeassistant.components.test_int.notify",
            id="session",
        ),
        pytest.param(
            """
from homeassistant.helpers import aiohttp_client

async def download(hass, url):
    if hass.config.is_allowed_external_url(url):
        await aiohttp_client.async_create_clientsession(hass).get(url)
""",
            "homeassistant.components.test_int",
            id="session_not_assigned",
        ),
    ],
)
def test_direct_check(
    linter: UnittestLinter,
    checker: AllowlistDirectCheckChecker,
    code: str,
    module_name: str,
) -> None:
    """Test an allowlist check before a download of the same URL."""
    root_node = astroid.parse(code, module_name)
    call = next(
        node
        for node in root_node.nodes_of_class(nodes.Call)
        if node.func.as_string().endswith("is_allowed_external_url")
    )

    with assert_adds_messages(
        linter,
        MessageTest(
            msg_id="home-assistant-allowlist-direct-check",
            node=call,
            line=call.lineno,
            col_offset=call.col_offset,
            end_line=call.end_lineno,
            end_col_offset=call.end_col_offset,
        ),
    ):
        walk_checker(linter, checker, root_node)
