"""Tests for the PR reviewer wait_for_copilot script."""

from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sys
import time
from typing import Any
from unittest.mock import Mock, call

from freezegun.api import FrozenDateTimeFactory
import pytest

from script.pr_reviewer import wait_for_copilot

from . import FakeGh, error_reply, json_reply

GRAPHQL = "graphql"
TIMELINE = "issues/42/timeline"
COPILOT = {"login": "copilot-pull-request-reviewer"}
HEAD = "c" * 40
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def timestamp_mock(minutes_ago: float) -> str:
    """Return a timestamp as the GitHub API does."""
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def copilot_pull_request_mock(
    requested_minutes_ago: float | None = None,
    *,
    head: str = HEAD,
    state: str = "OPEN",
    draft: bool = False,
) -> dict[str, Any]:
    """Return a pull request as the wait_for_copilot query does.

    Copilot reviewed it an hour ago, and its review is pending again when
    requested_minutes_ago is set.
    """
    # A User shows as an empty object, a deleted reviewer as null.
    requests = [{"requestedReviewer": {}}, {"requestedReviewer": None}]
    events = [{"createdAt": timestamp_mock(60), "requestedReviewer": COPILOT}]
    if requested_minutes_ago is not None:
        requests.append({"requestedReviewer": COPILOT})
        events.append(
            {
                "createdAt": timestamp_mock(requested_minutes_ago),
                "requestedReviewer": COPILOT,
            }
        )
    events.append({"createdAt": timestamp_mock(0), "requestedReviewer": {}})
    return {
        "data": {
            "repository": {
                "pullRequest": {
                    "state": state,
                    "isDraft": draft,
                    "headRefOid": head,
                    "reviewRequests": {"nodes": requests},
                    "timelineItems": {"nodes": events},
                }
            }
        }
    }


def timeline_mock(*events: tuple[str, float]) -> list[list[dict[str, Any]]]:
    """Return the pages of the timeline as `gh api --paginate --slurp` does."""
    return [
        [
            {"event": event, "created_at": timestamp_mock(minutes_ago)}
            for event, minutes_ago in events
        ]
    ]


@pytest.fixture(autouse=True)
def setup(
    freezer: FrozenDateTimeFactory, monkeypatch: pytest.MonkeyPatch
) -> Generator[None]:
    """Run the script for #42 at its head, with a fresh cache."""
    freezer.move_to(NOW)
    monkeypatch.setattr(sys, "argv", ["wait_for_copilot.py", "42", HEAD])
    yield
    wait_for_copilot.copilot_started.cache_clear()


@pytest.fixture
def sleep(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Mock the sleeps between checks."""
    mock = Mock()
    monkeypatch.setattr(time, "sleep", mock)
    return mock


@pytest.mark.parametrize(
    ("pr", "events"),
    [
        pytest.param(copilot_pull_request_mock(), [], id="not-requested"),
        pytest.param(copilot_pull_request_mock(16), [], id="request-too-old"),
        pytest.param(
            copilot_pull_request_mock(5),
            [("review_requested", 5), ("copilot_work_started", 10)],
            id="not-started",
        ),
    ],
)
def test_copilot_not_reviewing(
    gh: FakeGh,
    sleep: Mock,
    capsys: pytest.CaptureFixture[str],
    pr: dict[str, Any],
    events: list[tuple[str, float]],
) -> None:
    """Test the script does not wait without a request, or for one Copilot never picked up."""
    gh.json(GRAPHQL, pr)
    gh.json(TIMELINE, timeline_mock(*events))

    wait_for_copilot.main()

    sleep.assert_not_called()
    assert capsys.readouterr().out == ""


def test_request_not_in_timeline(
    gh: FakeGh, sleep: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test the script does not wait for a request missing from the timeline."""
    pr = copilot_pull_request_mock(1)
    pr["data"]["repository"]["pullRequest"]["timelineItems"]["nodes"] = []
    gh.json(GRAPHQL, pr)

    wait_for_copilot.main()

    sleep.assert_not_called()
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    ("pr", "events"),
    [
        pytest.param(copilot_pull_request_mock(1), [], id="just-requested"),
        pytest.param(
            copilot_pull_request_mock(5),
            [("review_requested", 5), ("copilot_work_started", 4.5)],
            id="started",
        ),
    ],
)
def test_copilot_reviewing_then_done(
    gh: FakeGh,
    sleep: Mock,
    capsys: pytest.CaptureFixture[str],
    pr: dict[str, Any],
    events: list[tuple[str, float]],
) -> None:
    """Test the script checks again every minute until Copilot posted its review."""
    gh.json(GRAPHQL, pr, pr, copilot_pull_request_mock())
    gh.json(TIMELINE, timeline_mock(*events))

    wait_for_copilot.main()

    assert sleep.call_args_list == [call(60), call(60)]
    assert capsys.readouterr().out == ""


def test_copilot_still_reviewing(
    gh: FakeGh, sleep: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test the script warns after its last check, without waiting again."""
    gh.json(GRAPHQL, copilot_pull_request_mock(1))

    wait_for_copilot.main()

    assert sleep.call_args_list == [call(60)] * 15
    assert (
        capsys.readouterr().out
        == "::warning::Copilot is still reviewing #42 after 15 minutes\n"
    )


@pytest.mark.parametrize(
    ("pr", "notice"),
    [
        pytest.param(
            copilot_pull_request_mock(1, head="d" * 40),
            f"#42 moved on to {'d' * 40}, which its own run reviews",
            id="moved-on",
        ),
        pytest.param(
            copilot_pull_request_mock(1, state="CLOSED"),
            "#42 isn't an open, non-draft pull request anymore",
            id="closed",
        ),
        pytest.param(
            copilot_pull_request_mock(1, draft=True),
            "#42 isn't an open, non-draft pull request anymore",
            id="draft",
        ),
    ],
)
def test_pull_request_changed(
    gh: FakeGh,
    sleep: Mock,
    capsys: pytest.CaptureFixture[str],
    github_output: Path,
    pr: dict[str, Any],
    notice: str,
) -> None:
    """Test the script skips the review when the pull request changed while waiting."""
    gh.json(GRAPHQL, copilot_pull_request_mock(1), pr)

    wait_for_copilot.main()

    sleep.assert_called_once_with(60)
    assert capsys.readouterr().out == (f"::notice title=PR review skipped::{notice}\n")
    assert github_output.read_text(encoding="utf-8") == "skip=true\n"


def test_api_error(gh: FakeGh, sleep: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    """Test the script checks again after the GitHub API failed."""
    error = error_reply("gh: Server Error (HTTP 502)\n")
    gh.reply(GRAPHQL, error, error, json_reply(copilot_pull_request_mock()))

    wait_for_copilot.main()

    assert sleep.call_args_list == [call(60), call(60)]
    assert capsys.readouterr().out == ""


def test_api_failing(
    gh: FakeGh, sleep: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test the script stops waiting after three failures of the GitHub API in a row."""
    gh.error(GRAPHQL, "gh: Server Error (HTTP 502)\n")

    wait_for_copilot.main()

    assert sleep.call_args_list == [call(60), call(60)]
    assert capsys.readouterr().out == (
        "::warning::The GitHub API failed 3 times in a row, not waiting for Copilot\n"
    )
