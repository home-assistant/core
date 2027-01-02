"""Tests for repositories on Forgejo and Gitea forges."""

import asyncio
import copy
from http import HTTPStatus
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

from aiogithubapi import (
    GitHubException,
    GitHubNotModifiedException,
    GitHubRatelimitException,
)
from aiogithubapi.models.git_tree import GitHubGitTreeEntryModel
import pytest
from yarl import URL

from homeassistant.components.marketplace.base import MarketplaceManager
from homeassistant.components.marketplace.enums import DisabledReason
from homeassistant.components.marketplace.exceptions import (
    ForgeRateLimitError,
    GitHubRateLimitError,
    MarketplaceError,
    NotModifiedError,
)
from homeassistant.components.marketplace.profiles import Endpoint
from homeassistant.components.marketplace.repositories.base import Repository
from homeassistant.components.marketplace.repositories.integration import (
    IntegrationRepository,
)
from homeassistant.components.marketplace.utils.forge import (
    ForgeName,
    forge_api_base,
    forge_repository_id,
    split_full_name,
    valid_forge_name,
)
from homeassistant.components.marketplace.utils.regex import extract_repository_from_url
from homeassistant.components.marketplace.utils.url import (
    RemoteFile,
    github_archive,
    github_commit_archive,
    github_listed_release_asset,
    github_raw_file,
    github_release_asset,
)

from . import mocked_response
from .conftest import MarketplaceResponses

TREE_A, TREE_B, TREE_C = (
    GitHubGitTreeEntryModel({"path": path, "sha": "0" * 40}) for path in "abc"
)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://codeberg.org/Owner/Repo", "codeberg.org/owner/repo"),
        ("https://codeberg.org/owner/repo.git", "codeberg.org/owner/repo"),
        ("https://codeberg.org/owner/repo/", "codeberg.org/owner/repo"),
        ("https://git.example.com:3000/owner/repo", "git.example.com:3000/owner/repo"),
        # The same place, with the default port or without
        ("https://codeberg.org:443/owner/repo", "codeberg.org/owner/repo"),
        ("https://codeberg.org:0443/owner/repo", "codeberg.org/owner/repo"),
        ("https://github.com:443/Owner/Repo", "owner/repo"),
        ("https://git.example.com:99999/owner/repo", None),
        # GitHub keeps its plain owner/repo name
        ("https://github.com/Owner/Repo", "owner/repo"),
        ("https://www.github.com/owner/repo", "owner/repo"),
        ("owner/repo", "owner/repo"),
        # Not a repository
        ("http://codeberg.org/owner/repo", None),
        ("https://codeberg.org/owner", None),
        ("https://codeberg.org/owner/repo/src/branch/main", None),
        # "." and ".." would change the API path
        ("https://example.com/../..", None),
        ("https://example.com/owner/..", None),
        ("https://example.com/./repo", None),
        # a forge on the home network: one-label host names and IPv4 addresses
        ("https://forge/owner/repo", "forge/owner/repo"),
        ("https://192.168.1.10:3000/owner/repo", "192.168.1.10:3000/owner/repo"),
    ],
)
def test_extract_repository_from_url(url: str, expected: str | None) -> None:
    """A forge URL keeps its host, a GitHub URL does not."""
    assert extract_repository_from_url(url) == expected


def test_split_full_name() -> None:
    """The host is the part before owner/repo."""
    assert split_full_name("codeberg.org/owner/repo") == ForgeName(
        "codeberg.org", "owner/repo"
    )
    assert split_full_name("owner/repo") == ForgeName(None, "owner/repo")
    assert forge_api_base("codeberg.org") == "https://codeberg.org/api/v1"
    assert forge_repository_id("codeberg.org", 42) == "codeberg.org:42"


def test_forge_downloads_come_from_the_forge() -> None:
    """Every file of a forge repository is downloaded from that forge."""
    repository = "codeberg.org/owner/repo"
    base = "https://codeberg.org"

    assert github_raw_file(
        repository=repository, ref="main", path="hacs.json"
    ) == RemoteFile(
        Endpoint.GITHUB, "api/v1/repos/owner/repo/raw/hacs.json?ref=main", base
    )
    assert github_archive(
        repository=repository, version="v1.0", variant="tags"
    ) == RemoteFile(Endpoint.GITHUB, "owner/repo/archive/v1.0.zip", base)
    assert github_commit_archive(repository=repository, commit="abc1234") == (
        RemoteFile(Endpoint.GITHUB, "owner/repo/archive/abc1234.zip", base)
    )
    assert github_release_asset(
        repository=repository, version="v1.0", filename="card.js"
    ) == RemoteFile(Endpoint.GITHUB, "owner/repo/releases/download/v1.0/card.js", base)


def test_listed_asset_never_follows_another_host() -> None:
    """A listed asset URL on another host still downloads from the forge."""
    asset = github_listed_release_asset(
        repository="codeberg.org/owner/repo",
        version="v1.0",
        filename="card.js",
        url="https://evil.example.com/owner/repo/releases/download/v1.0/card.js",
    )
    assert asset.base == "https://codeberg.org"
    assert asset.path == "owner/repo/releases/download/v1.0/card.js"


def test_github_downloads_unchanged() -> None:
    """GitHub repositories keep using the endpoints of the download profile."""
    assert github_raw_file(
        repository="owner/repo", ref="main", path="hacs.json"
    ) == RemoteFile(Endpoint.RAW, "owner/repo/main/hacs.json")
    assert github_archive(repository="owner/repo", version="main") == RemoteFile(
        Endpoint.GITHUB, "owner/repo/archive/refs/heads/main.zip"
    )


def forge_repository(**changes: object) -> dict[str, object]:
    """Return a repository as Forgejo answers it, with any field changed."""
    return {
        "full_name": "owner/repo",
        "id": 42,
        "stars_count": 0,
        "open_issues_count": 0,
        "updated_at": "2026-12-01T10:00:00Z",
    } | changes


async def test_one_api_client_per_forge(marketplace: MarketplaceManager) -> None:
    """Each forge gets its own client, made once; GitHub keeps its own."""
    codeberg = marketplace.api_for("codeberg.org")
    assert codeberg is marketplace.api_for("codeberg.org")
    assert codeberg is not marketplace.api_for("git.example.com")
    assert marketplace.api_for(None) is marketplace.githubapi


async def test_forge_repository_object(mock_repository: Repository) -> None:
    """A forge repository keeps its host in its name and its id."""
    mock_repository.data.full_name = "codeberg.org/owner/repo"
    response = MagicMock(data=forge_repository(), etag="abc")
    with patch.object(
        mock_repository.api, "generic", AsyncMock(return_value=response)
    ) as generic:
        repository_object, etag = await mock_repository.async_get_repository_object()
    generic.assert_awaited_once_with("/repos/owner/repo", etag=None)
    assert repository_object.full_name == "codeberg.org/owner/repo"
    assert repository_object.id == "codeberg.org:42"
    assert etag == "abc"

    with (
        patch.object(
            mock_repository.api,
            "generic",
            AsyncMock(side_effect=GitHubNotModifiedException("not modified")),
        ),
        pytest.raises(NotModifiedError),
    ):
        await mock_repository.async_get_repository_object(etag="abc")

    with (
        patch.object(
            mock_repository.api,
            "generic",
            AsyncMock(side_effect=GitHubException("forge down")),
        ),
        pytest.raises(MarketplaceError),
    ):
        await mock_repository.async_get_repository_object()


async def test_forge_errors_stay_with_the_repository(
    marketplace: MarketplaceManager, mock_repository: Repository
) -> None:
    """A forge refusing a call fails that call only, never the Marketplace."""
    mock_repository.data.full_name = "codeberg.org/owner/repo"
    assert await mock_repository.async_api_method(AsyncMock(return_value="ok")) == "ok"

    refused = AsyncMock(side_effect=GitHubException("refused"))
    assert (
        await mock_repository.async_api_method(refused, raise_exception=False) is None
    )
    with pytest.raises(MarketplaceError):
        await mock_repository.async_api_method(refused)
    with pytest.raises(GitHubNotModifiedException):
        await mock_repository.async_api_method(
            AsyncMock(side_effect=GitHubNotModifiedException("not modified"))
        )
    assert not marketplace.system.disabled


async def test_forge_error_page_is_a_failed_call(
    mock_repository: Repository, caplog: pytest.LogCaptureFixture
) -> None:
    """An HTML error page of a forge fails the call like any refusal."""
    mock_repository.data.full_name = "codeberg.org/owner/repo"
    api = mock_repository.api
    page = MagicMock(
        status=HTTPStatus.BAD_GATEWAY,
        headers={"Content-Type": "text/html"},
        text=AsyncMock(return_value="<html>502 Bad Gateway</html>"),
    )
    with patch.object(api._session, "request", AsyncMock(return_value=page)):
        with pytest.raises(MarketplaceError) as raised:
            await mock_repository.async_api_method(
                api.repos.releases.latest, "owner/repo"
            )
        assert raised.value.translation_key == "forge_failed"
        assert (
            await mock_repository.async_api_method(
                api.repos.releases.latest, "owner/repo", raise_exception=False
            )
            is None
        )
    assert "Unexpected error calling the API of codeberg.org" in caplog.text


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param({"side_effect": TimeoutError}, id="no answer"),
        pytest.param(
            {
                "return_value": MagicMock(
                    status=HTTPStatus.BAD_GATEWAY,
                    headers={"Content-Type": "text/html"},
                    text=AsyncMock(return_value="<html>502 Bad Gateway</html>"),
                )
            },
            id="error page",
        ),
        pytest.param(
            {
                "return_value": MagicMock(
                    status=HTTPStatus.OK,
                    headers={"Content-Type": "application/json"},
                    json=AsyncMock(return_value={"message": 5}),
                )
            },
            id="odd answer",
        ),
    ],
)
async def test_forge_outage_is_told_once(
    marketplace: MarketplaceManager,
    caplog: pytest.LogCaptureFixture,
    answer: dict[str, Any],
) -> None:
    """A forge that is down makes the repository unreachable, and is logged once."""
    caplog.set_level(logging.INFO)
    repository = IntegrationRepository(marketplace, "codeberg.org/owner/repo")
    with patch.object(marketplace.session, "request", AsyncMock(**answer)) as request:
        await repository.update_repository(ignore_issues=True)
        await repository.update_repository(ignore_issues=True)
    assert repository.unreachable
    # The refresh stops at the first call that fails
    assert request.await_count == 2
    assert caplog.text.count("can not be reached on codeberg.org") == 1
    assert "Traceback" not in caplog.text


async def test_forge_api_stays_on_the_forge(
    mock_repository: Repository, marketplace: MarketplaceManager
) -> None:
    """The API is followed to another path of the forge, never to another host."""
    mock_repository.data.full_name = "codeberg.org/owner/repo"
    answer = MagicMock(
        status=HTTPStatus.OK,
        headers={"Content-Type": "application/json"},
        json=AsyncMock(return_value=forge_repository()),
    )

    def moved(location: str) -> MagicMock:
        return MagicMock(status=HTTPStatus.FOUND, headers={"Location": location})

    with patch.object(
        marketplace.session,
        "request",
        AsyncMock(side_effect=[moved("/api/v1/repos/new/repo"), answer]),
    ) as request:
        assert await mock_repository.async_get_repository_object()
    assert [str(call.args[1]) for call in request.await_args_list] == [
        "https://codeberg.org/api/v1/repos/owner/repo",
        "https://codeberg.org/api/v1/repos/new/repo",
    ]
    assert not any(c.kwargs["allow_redirects"] for c in request.await_args_list)

    for answers in (
        [moved("https://evil.example.com/api/v1/repos/owner/repo"), answer],
        [moved("/api/v1/around")] * 9,
    ):
        with (
            patch.object(
                marketplace.session, "request", AsyncMock(side_effect=answers)
            ) as request,
            pytest.raises(MarketplaceError) as raised,
        ):
            await mock_repository.async_get_repository_object()
        assert raised.value.translation_key == "forge_failed"
        assert all(
            URL(c.args[1]).host == "codeberg.org" for c in request.await_args_list
        )


async def test_forge_update_stops_when_cancelled(
    marketplace: MarketplaceManager,
) -> None:
    """An unload during a request ends the check, not only that request."""
    repositories = [
        IntegrationRepository(marketplace, f"codeberg.org/owner/{name}")
        for name in ("one", "two")
    ]
    waiting = asyncio.Event()
    asked: list[str] = []

    async def never_answers(method: str, url: URL, **kwargs: object) -> None:
        asked.append(str(url))
        waiting.set()
        await asyncio.Event().wait()

    with patch.object(marketplace.session, "request", never_answers):
        run = asyncio.create_task(
            marketplace._async_update_forge_repositories(repositories)
        )
        async with asyncio.timeout(5):
            await waiting.wait()
        run.cancel()
        done, _ = await asyncio.wait([run], timeout=5)
    assert run in done
    assert run.cancelled()
    assert len(asked) == 1


def test_forge_downloads_encode_names() -> None:
    """A name with characters that mean something in a URL stays one name."""
    repository = "codeberg.org/owner/repo"
    assert (
        github_release_asset(
            repository=repository, version="v1#2", filename="package#debug?.zip"
        ).path
        == "owner/repo/releases/download/v1%232/package%23debug%3F.zip"
    )
    assert (
        github_raw_file(
            repository=repository, ref="main", path="icons/logo#dark?.svg"
        ).path
        == "api/v1/repos/owner/repo/raw/icons/logo%23dark%3F.svg?ref=main"
    )
    assert (
        github_archive(repository=repository, version="feature/x#1").path
        == "owner/repo/archive/feature/x%231.zip"
    )


async def test_forge_file_downloads_from_the_forge(
    marketplace: MarketplaceManager, response_mocker: MarketplaceResponses
) -> None:
    """A file of a forge repository is fetched from that forge itself."""
    url = "https://codeberg.org/api/v1/repos/owner/repo/raw/hacs.json?ref=main"
    response_mocker.add(url, mocked_response(url, content=b"{}"))
    remote_file = github_raw_file(
        repository="codeberg.org/owner/repo", ref="main", path="hacs.json"
    )
    assert await marketplace.async_download_file(remote_file) == b"{}"


async def test_forge_repository_name_is_checked(mock_repository: Repository) -> None:
    """A name or id a forge answers that cannot be used is refused."""
    mock_repository.data.full_name = "codeberg.org/owner/repo"
    answers = [
        forge_repository(full_name=full_name, id=repository_id)
        for full_name, repository_id in (
            ("x", 1),
            ("owner/..", 1),
            ("owner/repo\n", 1),
            ("owner/repo", "7"),
        )
    ]
    # Not a Forgejo or Gitea answer: without their own names it is refused,
    # never shown as a repository with no stars
    missing = forge_repository()
    del missing["stars_count"]
    answers += [missing, ["not", "a", "repository"]]
    for answer in answers:
        with (
            patch.object(
                mock_repository.api,
                "generic",
                AsyncMock(return_value=MagicMock(data=answer, etag=None)),
            ),
            pytest.raises(MarketplaceError),
        ):
            await mock_repository.async_get_repository_object()


def test_forge_name_is_matched_whole() -> None:
    """A name with anything after owner/repo, a newline included, is refused."""
    assert valid_forge_name("owner/repo")
    assert valid_forge_name("owner/..repo")
    for name in ("owner/repo\n", "owner/repo/extra", "../repo", "owner/..", None):
        assert not valid_forge_name(name)


async def test_forge_repository_details(mock_repository: Repository) -> None:
    """Stars, open issues and the last change come from the forge's own names."""
    mock_repository.data.full_name = "codeberg.org/owner/repo"
    response = MagicMock(
        data=forge_repository(stars_count=12, open_issues_count=3), etag=None
    )
    with patch.object(mock_repository.api, "generic", AsyncMock(return_value=response)):
        repository_object, _ = await mock_repository.async_get_repository_object()
    assert repository_object.stargazers_count == 12
    assert repository_object.open_issues == 3
    assert repository_object.pushed_at == "2026-12-01T10:00:00Z"


async def test_forge_rate_limit_stays_a_rate_limit(
    mock_repository: Repository,
) -> None:
    """A forge out of requests is a rate limit, so what was known is kept."""
    mock_repository.data.full_name = "codeberg.org/owner/repo"
    limited = AsyncMock(side_effect=GitHubRatelimitException("slow down"))
    with pytest.raises(GitHubRateLimitError) as raised:
        await mock_repository.async_api_method(limited)
    # named by its host: it is not GitHub that ran out
    assert isinstance(raised.value, ForgeRateLimitError)
    assert raised.value.translation_key == "forge_rate_limited"
    assert raised.value.translation_placeholders == {"host": "codeberg.org"}
    with (
        patch.object(mock_repository.api, "generic", limited),
        pytest.raises(ForgeRateLimitError),
    ):
        await mock_repository.async_get_repository_object()
    assert (
        await mock_repository.async_api_method(limited, raise_exception=False) is None
    )


@pytest.mark.parametrize(
    ("answer", "contents"),
    [
        ("<html>Sign in</html>", None),
        (["v1"], None),
        ({"assets": None}, []),
        ({"assets": [None]}, None),
        ({"assets": [{"size": 1}]}, None),
        ({"assets": [{"name": ""}]}, None),
        ({"assets": "v1.zip"}, None),
        ({"assets": [{"name": "v1.zip", "size": "12"}]}, None),
        ({"assets": [{"name": "v1.zip", "size": -1}]}, None),
        ({"assets": [{"name": "v1.zip", "browser_download_url": 1}]}, None),
        ({"tag_name": 1, "assets": [{"name": "v1.zip"}]}, None),
    ],
)
async def test_forge_release_answer_is_checked(
    mock_repository: Repository, answer: Any, contents: list | None
) -> None:
    """A release answered as anything but a release has no files to install."""
    mock_repository.data.full_name = "codeberg.org/owner/repo"
    with patch.object(
        mock_repository.api, "generic", AsyncMock(return_value=MagicMock(data=answer))
    ):
        assert await mock_repository.release_contents("v1") == contents


async def test_forge_release_asset_with_an_unreadable_url(
    mock_repository: Repository,
) -> None:
    """An asset listed with a URL that isn't one is fetched by its name."""
    mock_repository.data.full_name = "codeberg.org/owner/repo"
    asset = {"name": "v1.zip", "browser_download_url": "http://["}
    answer = MagicMock(data={"tag_name": "v1", "assets": [asset]})
    with patch.object(mock_repository.api, "generic", AsyncMock(return_value=answer)):
        contents = await mock_repository.release_contents("v1")
    assert contents is not None
    assert contents[0].download_url == github_release_asset(
        repository="codeberg.org/owner/repo", version="v1", filename="v1.zip"
    )


async def test_forge_tree_is_read_page_by_page(mock_repository: Repository) -> None:
    """A forge answers a large tree a page at a time, every page is read."""
    mock_repository.data.full_name = "codeberg.org/owner/repo"
    pages = [
        MagicMock(data=MagicMock(tree=[TREE_A, TREE_B], truncated=True)),
        MagicMock(data=MagicMock(tree=[TREE_C], truncated=False)),
    ]
    get_tree = AsyncMock(side_effect=pages)
    with patch.object(mock_repository.api.repos.git, "get_tree", get_tree):
        assert await mock_repository.get_tree("main") == [TREE_A, TREE_B, TREE_C]
    assert [c.kwargs["params"]["page"] for c in get_tree.await_args_list] == ["1", "2"]


async def test_forge_tree_ends_at_an_empty_page(mock_repository: Repository) -> None:
    """Forgejo calls every page of a large tree truncated, the last one as well.

    Codeberg, 27 Dec 2026: page 11 of 11 answers "truncated", page 12 is empty.
    """
    mock_repository.data.full_name = "codeberg.org/owner/repo"
    pages = [
        MagicMock(data=MagicMock(tree=[TREE_A, TREE_B], truncated=True)),
        MagicMock(data=MagicMock(tree=[TREE_C], truncated=True)),
        MagicMock(data=MagicMock(tree=[], truncated=False)),
    ]
    with patch.object(
        mock_repository.api.repos.git, "get_tree", AsyncMock(side_effect=pages)
    ):
        assert await mock_repository.get_tree("main") == [TREE_A, TREE_B, TREE_C]


async def test_forge_tree_too_large(mock_repository: Repository) -> None:
    """A tree that could have been cut off is refused, not installed in part."""
    mock_repository.data.full_name = "codeberg.org/owner/repo"
    page = MagicMock(data=MagicMock(tree=[TREE_A], truncated=True))
    get_tree = AsyncMock(return_value=page)
    with (
        patch.object(mock_repository.api.repos.git, "get_tree", get_tree),
        pytest.raises(MarketplaceError) as raised,
    ):
        await mock_repository.get_tree("main")
    assert raised.value.translation_key == "forge_tree_too_large"
    assert get_tree.await_count == 21


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("a" * 398, id="long"),
        pytest.param('"' * 199, id="quotes"),
        pytest.param("\\" * 199, id="backslashes"),
        pytest.param("\x01" * 100, id="control characters"),
        pytest.param("é" * 50, id="not ascii"),
    ],
)
async def test_forge_tree_cut_off_by_its_size(
    mock_repository: Repository, path: str
) -> None:
    """Gitea cuts a tree off at 7 MiB, an empty page follows it all the same.

    The paths are long enough to reach that within the pages allowed, as git
    writes them: with what it escapes.
    """
    mock_repository.data.full_name = "codeberg.org/owner/repo"
    entry = GitHubGitTreeEntryModel({"path": path, "sha": "0" * 40})
    cut_off = [MagicMock(data=MagicMock(tree=[entry] * 1000, truncated=True))] * 16
    end = MagicMock(data=MagicMock(tree=[], truncated=False))
    with (
        patch.object(
            mock_repository.api.repos.git,
            "get_tree",
            AsyncMock(side_effect=[*cut_off, end]),
        ),
        pytest.raises(MarketplaceError) as raised,
    ):
        await mock_repository.get_tree("main")
    assert raised.value.translation_key == "forge_tree_too_large"


async def test_forge_tree_with_an_accent_in_a_folder(
    mock_repository: Repository,
) -> None:
    """One character that is not ASCII does not make a whole tree too large."""
    mock_repository.data.full_name = "codeberg.org/owner/repo"
    entry = GitHubGitTreeEntryModel({"path": f"é/{'a' * 198}", "sha": "0" * 40})
    page = MagicMock(data=MagicMock(tree=[entry] * 1000, truncated=True))
    end = MagicMock(data=MagicMock(tree=[], truncated=False))
    with patch.object(
        mock_repository.api.repos.git,
        "get_tree",
        AsyncMock(side_effect=[page] * 10 + [end]),
    ):
        assert len(await mock_repository.get_tree("main")) == 10_000


async def test_forge_tree_as_large_as_allowed(mock_repository: Repository) -> None:
    """A tree that fills every page allowed is complete, an empty page tells so."""
    mock_repository.data.full_name = "codeberg.org/owner/repo"
    page = MagicMock(data=MagicMock(tree=[TREE_A], truncated=True))
    end = MagicMock(data=MagicMock(tree=[], truncated=False))
    with patch.object(
        mock_repository.api.repos.git,
        "get_tree",
        AsyncMock(side_effect=[page] * 20 + [end]),
    ):
        assert await mock_repository.get_tree("main") == [TREE_A] * 20


async def test_forge_download_stays_on_the_forge(
    marketplace: MarketplaceManager,
    response_mocker: MarketplaceResponses,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A redirect on the forge is followed; one to another host is not."""
    base = "https://codeberg.org"
    asset = f"{base}/owner/repo/releases/download/v1.0/card.js"
    response_mocker.add(
        asset,
        mocked_response(
            asset, status=HTTPStatus.FOUND, headers={"Location": "/attachments/abc"}
        ),
    )
    attachment = f"{base}/attachments/abc"
    response_mocker.add(attachment, mocked_response(attachment, content=b"card"))
    assert (
        await marketplace.async_download_file(
            RemoteFile(
                Endpoint.GITHUB, "owner/repo/releases/download/v1.0/card.js", base
            )
        )
        == b"card"
    )

    other = f"{base}/owner/repo/releases/download/v1.0/other.js"
    response_mocker.add(
        other,
        mocked_response(
            other,
            status=HTTPStatus.FOUND,
            headers={"Location": "https://elsewhere.example.com/other.js"},
        ),
    )
    assert (
        await marketplace.async_download_file(
            RemoteFile(
                Endpoint.GITHUB, "owner/repo/releases/download/v1.0/other.js", base
            )
        )
        is None
    )
    assert "a forge file is only downloaded from that forge" in caplog.text
    assert "Got status code" not in caplog.text


async def test_forge_download_rate_limit_is_retried(
    marketplace: MarketplaceManager, response_mocker: MarketplaceResponses
) -> None:
    """A forge answering 429 is waited for and asked again, like GitHub."""
    base = "https://codeberg.org"
    url = f"{base}/owner/repo/raw/main/hacs.json"
    response_mocker.add(
        url,
        mocked_response(
            url, status=HTTPStatus.TOO_MANY_REQUESTS, headers={"Retry-After": "1"}
        ),
    )

    async def wait(_: float) -> None:
        # by the time the wait is over, the forge answers
        response_mocker.add(url, mocked_response(url, content=b"{}"))

    with patch(
        "homeassistant.components.marketplace.base.asyncio.sleep",
        AsyncMock(side_effect=wait),
    ) as sleep:
        assert (
            await marketplace._async_download_url(
                url,
                final=True,
                nolog=False,
                handle_rate_limit=True,
                limit=None,
                same_site=base,
            )
            == b"{}"
        )
    sleep.assert_awaited_once_with(1)


@pytest.mark.parametrize(
    "disabled_reason", [None, DisabledReason.INVALID_TOKEN, DisabledReason.RATE_LIMIT]
)
async def test_forge_updates_need_no_github(
    marketplace: MarketplaceManager,
    mock_repository: Repository,
    disabled_reason: DisabledReason | None,
) -> None:
    """Installed forge repositories are checked for updates without GitHub.

    Not even a GitHub token that stopped working, or GitHub's rate limit,
    holds them up: their forge is asked, anonymously.
    """
    first = mock_repository
    second = copy.copy(mock_repository)
    second.data = copy.copy(mock_repository.data)
    for repository, name in ((first, "one"), (second, "two")):
        repository.data.full_name = f"codeberg.org/owner/{name}"
        repository.data.installed = True
        repository.data.category = next(iter(marketplace.common.categories))
    marketplace.system.disabled_reason = disabled_reason
    calls: list[str] = []

    def checker(repository: Repository) -> AsyncMock:
        async def update_repository(**_: object) -> None:
            calls.append(repository.data.full_name)
            if repository is first:
                # an answer nobody expected, for the first one only
                raise KeyError("commit")

        return AsyncMock(side_effect=update_repository)

    first.update_repository = checker(first)
    second.update_repository = checker(second)

    with (
        patch.object(
            type(marketplace),
            "github_connected",
            new_callable=PropertyMock,
            return_value=False,
        ),
        patch.object(
            type(marketplace.repositories),
            "list_installed",
            new_callable=PropertyMock,
            return_value=[first, second],
        ),
        patch.object(marketplace.repositories, "is_default", return_value=False),
        patch.object(marketplace.data, "async_write", AsyncMock()) as write,
    ):
        await marketplace.async_update_installed_custom_repositories()
        # tracked, so an unload cancels it before its last save
        assert len(marketplace.recurring_runs) == 1
        await asyncio.gather(*marketplace.recurring_runs)

    # the first failing does not stop the second on the same forge
    assert calls == ["codeberg.org/owner/one", "codeberg.org/owner/two"]
    write.assert_awaited_once()
    assert not marketplace.recurring_runs
    assert not marketplace.queue.has_pending_tasks


async def test_forge_update_and_install_take_turns(
    marketplace: MarketplaceManager, mock_repository: Repository
) -> None:
    """An install waits for a running refresh, they fill the same file list."""
    mock_repository.data.full_name = "codeberg.org/owner/repo"
    refreshing, answered = asyncio.Event(), asyncio.Event()
    order: list[str] = []

    async def refresh(**_: object) -> None:
        order.append("refresh starts")
        refreshing.set()
        await answered.wait()
        order.append("refresh ends")

    async def install(_: object) -> None:
        order.append("install")

    with (
        patch.object(mock_repository, "update_repository", refresh),
        patch.object(mock_repository, "_async_install_repository", install),
        patch.object(marketplace.data, "async_write", AsyncMock()),
    ):
        check = asyncio.create_task(
            marketplace._async_update_forge_repositories([mock_repository])
        )
        await refreshing.wait()
        installed = asyncio.create_task(mock_repository.async_install_repository())
        for _ in range(5):
            await asyncio.sleep(0)
        assert order == ["refresh starts"]
        answered.set()
        async with asyncio.timeout(5):
            await asyncio.gather(check, installed)
    assert order == ["refresh starts", "refresh ends", "install"]


async def test_forge_updates_stop_on_removal(
    marketplace: MarketplaceManager, mock_repository: Repository
) -> None:
    """A Marketplace being removed checks nothing, on a forge or anywhere."""
    mock_repository.data.full_name = "codeberg.org/owner/repo"
    mock_repository.data.installed = True
    marketplace.system.disabled_reason = DisabledReason.REMOVED
    with patch.object(
        type(marketplace.repositories),
        "list_installed",
        new_callable=PropertyMock,
        return_value=[mock_repository],
    ):
        await marketplace.async_update_installed_custom_repositories()
    assert not marketplace.recurring_runs


async def test_unreachable_forge_keeps_what_was_known(
    mock_repository: Repository,
) -> None:
    """A background check that cannot reach the forge keeps the releases known."""
    mock_repository.data.full_name = "codeberg.org/owner/repo"
    mock_repository.data.releases = True
    mock_repository.data.last_version = "v1.2.0"
    with (
        patch.object(
            mock_repository.api,
            "generic",
            AsyncMock(side_effect=GitHubException("forge down")),
        ),
        patch.object(
            mock_repository, "get_releases", AsyncMock(side_effect=MarketplaceError)
        ) as get_releases,
    ):
        await mock_repository.common_update_data(ignore_issues=True)
    get_releases.assert_not_awaited()
    assert mock_repository.data.releases is True
    assert mock_repository.data.last_version == "v1.2.0"

    # the forge answers for the repository, but not for its releases: still kept
    mock_repository.repository_object = None
    with patch.object(
        mock_repository, "get_releases", AsyncMock(side_effect=MarketplaceError)
    ):
        await mock_repository._async_update_releases()
    assert mock_repository.data.releases is True


def test_forge_raw_file_by_any_ref() -> None:
    """A file is fetched by the forge's API, which works out what its ref is.

    Codeberg, 3 Dec 2026: the web's /raw/<7 characters>/README.md answers 404;
    the API's /raw/README.md?ref= answers 200 for a shortened commit, a whole
    one, a branch and a tag. Nothing is guessed from how a ref is spelled, so a
    branch called "deadbee" stays a branch.
    """
    base = "https://codeberg.org"
    for ref in ("5426875", "deadbee", "main", "v1.0.0", "feature/x"):
        remote = github_raw_file(
            repository="codeberg.org/owner/repo", ref=ref, path="docs/README.md"
        )
        assert remote.base == base
        assert remote.path == (
            "api/v1/repos/owner/repo/raw/docs/README.md?ref=" + ref.replace("/", "%2F")
        )
