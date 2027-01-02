"""URL utilities for the Marketplace."""

from dataclasses import dataclass
import re
from typing import Any, Literal, override
from urllib.parse import quote

from yarl import URL

from ..profiles import Endpoint
from .forge import forge_web_base, split_full_name

GIT_SHA = re.compile(r"^[a-fA-F0-9]{40}$")

# How the Marketplace refers to a tag internally, GitHub URLs do not use it
TAG_REF_PREFIX = "tags/"


@dataclass(frozen=True, slots=True)
class RemoteFile:
    """A file to download, by its path on an endpoint of the download profile.

    The host is not part of it, the download picks it from the profile. A file
    on another forge than GitHub names its own base instead, no profile
    endpoint serves it.
    """

    endpoint: Endpoint
    path: str
    base: str | None = None

    @override
    def __str__(self) -> str:
        """Return the path, how the file is named in logs and errors."""
        return self.path


def _forge_file(host: str, path: str) -> RemoteFile:
    """Return a file on the web host of a forge, by its path encoded for a URL."""
    return RemoteFile(Endpoint.GITHUB, path, forge_web_base(host))


def ref_version(ref: str | None) -> str:
    """Return the tag or branch a ref points at, without the tag prefix."""
    return (ref or "").removeprefix(TAG_REF_PREFIX)


def github_release_asset(
    *,
    repository: str,
    version: str,
    filename: str,
    **_: Any,
) -> RemoteFile:
    """Return a release asset to download."""
    host, name = split_full_name(repository)
    if host is not None:
        return _forge_file(
            host, f"{name}/releases/download/{quote(version)}/{quote(filename)}"
        )
    return RemoteFile(
        Endpoint.GITHUB, f"{repository}/releases/download/{version}/{filename}"
    )


def github_listed_release_asset(
    *, repository: str, version: str, filename: str, url: str | None
) -> RemoteFile:
    """Return a release asset the API listed, by the path GitHub encoded for it.

    Only the path, the host comes from the profile like for any download. On
    another forge the host is the one of the repository, never the one of the
    listed URL.
    """
    host, name = split_full_name(repository)
    try:
        path = URL(url).raw_path if url else ""
    except ValueError:
        path = ""
    if path.startswith(f"/{name}/releases/download/"):
        if host is not None:
            return _forge_file(host, path.removeprefix("/"))
        return RemoteFile(Endpoint.GITHUB, path.removeprefix("/"))
    return github_release_asset(
        repository=repository, version=version, filename=filename
    )


def github_raw_file(*, repository: str, ref: str | None, path: str) -> RemoteFile:
    """Return a file in a repository to download."""
    host, name = split_full_name(repository)
    if host is not None:
        # The API's raw route takes any ref and works out whether it is a
        # branch, a tag or a commit, a shortened one too; the web's /raw/{ref}/
        # finds a commit only by its whole id
        return _forge_file(
            host,
            f"api/v1/repos/{name}/raw/{quote(path)}?ref={quote(ref or '', safe='')}",
        )
    return RemoteFile(Endpoint.RAW, f"{repository}/{ref}/{path}")


def github_archive(
    *,
    repository: str,
    version: str,
    variant: Literal["heads", "tags"] = "heads",
    **_: Any,
) -> RemoteFile:
    """Return the zip of a repository to download."""
    host, name = split_full_name(repository)
    if host is not None:
        # A forge takes a branch, a tag or a commit by the same path
        return _forge_file(host, f"{name}/archive/{quote(version)}.zip")
    if GIT_SHA.match(version):
        return RemoteFile(Endpoint.GITHUB, f"{repository}/archive/{version}.zip")
    return RemoteFile(
        Endpoint.GITHUB, f"{repository}/archive/refs/{variant}/{version}.zip"
    )


def github_commit_archive(*, repository: str, commit: str) -> RemoteFile:
    """Return the zip of a repository at a commit to download.

    Unlike the refs of github_archive, an abbreviated commit SHA works here.
    """
    host, name = split_full_name(repository)
    if host is not None:
        return _forge_file(host, f"{name}/archive/{commit}.zip")
    return RemoteFile(Endpoint.GITHUB, f"{repository}/archive/{commit}.zip")
