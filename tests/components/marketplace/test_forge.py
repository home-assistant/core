"""Tests for repositories on Forgejo and Gitea forges."""

from unittest.mock import AsyncMock, MagicMock, patch

from aiogithubapi import GitHubException, GitHubNotModifiedException
import pytest

from homeassistant.components.marketplace.base import MarketplaceManager
from homeassistant.components.marketplace.exceptions import (
    MarketplaceError,
    NotModifiedError,
)
from homeassistant.components.marketplace.profiles import Endpoint
from homeassistant.components.marketplace.repositories.base import Repository
from homeassistant.components.marketplace.utils.forge import (
    ForgeName,
    forge_api_base,
    forge_repository_id,
    split_full_name,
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


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://codeberg.org/Owner/Repo", "codeberg.org/owner/repo"),
        ("https://codeberg.org/owner/repo.git", "codeberg.org/owner/repo"),
        ("https://codeberg.org/owner/repo/", "codeberg.org/owner/repo"),
        ("https://git.example.com:3000/owner/repo", "git.example.com:3000/owner/repo"),
        # GitHub keeps its plain owner/repo name
        ("https://github.com/Owner/Repo", "owner/repo"),
        ("https://www.github.com/owner/repo", "owner/repo"),
        ("owner/repo", "owner/repo"),
        # Not a repository
        ("http://codeberg.org/owner/repo", None),
        ("https://codeberg.org/owner", None),
        ("https://codeberg.org/owner/repo/src/branch/main", None),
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
    ) == RemoteFile(Endpoint.GITHUB, "owner/repo/raw/main/hacs.json", base)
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


async def test_one_api_client_per_forge(marketplace: MarketplaceManager) -> None:
    """Each forge gets its own client, made once; GitHub keeps its own."""
    codeberg = marketplace.api_for("codeberg.org")
    assert codeberg is marketplace.api_for("codeberg.org")
    assert codeberg is not marketplace.api_for("git.example.com")
    assert marketplace.api_for(None) is marketplace.githubapi


async def test_forge_repository_object(mock_repository: Repository) -> None:
    """A forge repository keeps its host in its name and its id."""
    mock_repository.data.full_name = "codeberg.org/owner/repo"
    response = MagicMock(data=MagicMock(full_name="owner/repo", id=42), etag="abc")
    with patch.object(
        mock_repository.api.repos, "get", AsyncMock(return_value=response)
    ) as get:
        repository_object, etag = await mock_repository.async_get_repository_object()
    get.assert_awaited_once_with("owner/repo", etag=None)
    assert repository_object.full_name == "codeberg.org/owner/repo"
    assert repository_object.id == "codeberg.org:42"
    assert etag == "abc"

    with (
        patch.object(
            mock_repository.api.repos,
            "get",
            AsyncMock(side_effect=GitHubNotModifiedException("not modified")),
        ),
        pytest.raises(NotModifiedError),
    ):
        await mock_repository.async_get_repository_object(etag="abc")

    with (
        patch.object(
            mock_repository.api.repos,
            "get",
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


async def test_forge_file_downloads_from_the_forge(
    marketplace: MarketplaceManager, response_mocker: MarketplaceResponses
) -> None:
    """A file of a forge repository is fetched from that forge itself."""
    url = "https://codeberg.org/owner/repo/raw/main/hacs.json"
    response_mocker.add(url, mocked_response(url, content=b"{}"))
    remote_file = github_raw_file(
        repository="codeberg.org/owner/repo", ref="main", path="hacs.json"
    )
    assert await marketplace.async_download_file(remote_file) == b"{}"
