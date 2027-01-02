#!/usr/bin/env python3
"""Wait for Copilot to finish reviewing a pull request.

Usage: script/pr_reviewer/wait_for_copilot.py <pr-number> <head-sha>

Needs GH_TOKEN, GITHUB_REPOSITORY and GITHUB_OUTPUT. Writes `skip=true` to
GITHUB_OUTPUT when the pull request moves on from <head-sha>, or is no longer
open and ready for review.

A ruleset requests Copilot's review on every push. Waiting for it lets the
review skip the points Copilot raised.
"""

import argparse
from datetime import UTC, datetime, timedelta
from functools import cache
import json
import os
from pathlib import Path
import subprocess
import time
from typing import Any

COPILOT = "copilot-pull-request-reviewer"
# Copilot takes up to about 13 minutes. Some requests are never picked up and stay pending.
MAX_REVIEW_TIME = timedelta(minutes=15)
# Copilot normally starts about 30 seconds after the request.
MAX_START_TIME = timedelta(minutes=3)
ATTEMPTS = 16
INTERVAL = 60
MAX_ERRORS = 3
QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) {
    state isDraft headRefOid
    reviewRequests(first: 100) { nodes { requestedReviewer { ... on Bot { login } } } }
    timelineItems(last: 100, itemTypes: [REVIEW_REQUESTED_EVENT]) {
      nodes { ... on ReviewRequestedEvent {
        createdAt requestedReviewer { ... on Bot { login } }
      } }
    }
  } }
}
"""


def gh_api(*args: str) -> Any:
    """Return the parsed output of `gh api`, which prints its errors to stderr."""
    return json.loads(
        subprocess.run(["gh", "api", *args], stdout=subprocess.PIPE, check=True).stdout
    )


def pull_request(repo: str, number: int) -> dict[str, Any]:
    """Return the state, head and review requests of a pull request."""
    owner, name = repo.split("/")
    return gh_api(
        "graphql",
        "-f",
        f"owner={owner}",
        "-f",
        f"name={name}",
        "-F",
        f"number={number}",
        "-f",
        f"query={QUERY}",
    )["data"]["repository"]["pullRequest"]


def requests_copilot(node: dict[str, Any]) -> bool:
    """Return whether a review request node is for Copilot."""
    return (node["requestedReviewer"] or {}).get("login") == COPILOT


@cache
def copilot_started(repo: str, number: int, requested_at: datetime) -> bool:
    """Return whether Copilot started on its review since it was requested.

    Only the REST timeline has the event. Cached: a started review stays started.
    """
    pages = gh_api(
        "--paginate", "--slurp", f"repos/{repo}/issues/{number}/timeline?per_page=100"
    )
    return any(
        event.get("event") == "copilot_work_started"
        and datetime.fromisoformat(event["created_at"]) >= requested_at
        for page in pages
        for event in page
    )


def copilot_reviewing(repo: str, number: int, pr: dict[str, Any]) -> bool:
    """Return whether Copilot is reviewing, ignoring requests it never picked up."""
    if not any(map(requests_copilot, pr["reviewRequests"]["nodes"])):
        return False
    requested = [
        node["createdAt"]
        for node in pr["timelineItems"]["nodes"]
        if requests_copilot(node)
    ]
    if not requested:
        return False
    requested_at = datetime.fromisoformat(requested[-1])
    age = datetime.now(UTC) - requested_at
    if age > MAX_REVIEW_TIME:
        return False
    return age < MAX_START_TIME or copilot_started(repo, number, requested_at)


def skip(reason: str) -> None:
    """Write to skip the review to GITHUB_OUTPUT."""
    print(f"::notice title=PR review skipped::{reason}")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as file:
        file.write("skip=true\n")


def keep_waiting(repo: str, number: int, head_sha: str) -> bool:
    """Return whether to keep waiting, skipping the review if the pull request changed."""
    pr = pull_request(repo, number)
    if pr["headRefOid"] != head_sha:
        skip(f"#{number} moved on to {pr['headRefOid']}, which its own run reviews")
        return False
    if pr["state"] != "OPEN" or pr["isDraft"]:
        skip(f"#{number} isn't an open, non-draft pull request anymore")
        return False
    return copilot_reviewing(repo, number, pr)


def main() -> None:
    """Wait until Copilot finishes reviewing the pull request."""
    parser = argparse.ArgumentParser(
        description="Wait for Copilot to finish reviewing a pull request."
    )
    parser.add_argument("pr_number", type=int)
    parser.add_argument("head_sha")
    args = parser.parse_args()

    repo = os.environ["GITHUB_REPOSITORY"]
    errors = 0
    for attempt in range(ATTEMPTS):
        if attempt:
            time.sleep(INTERVAL)
        try:
            waiting = keep_waiting(repo, args.pr_number, args.head_sha)
        except subprocess.CalledProcessError:
            errors += 1
            if errors < MAX_ERRORS:
                continue
            print(
                f"::warning::The GitHub API failed {errors} times in a row, not"
                " waiting for Copilot"
            )
            return
        if not waiting:
            return
        errors = 0
    print(
        f"::warning::Copilot is still reviewing #{args.pr_number} after"
        f" {(ATTEMPTS - 1) * INTERVAL // 60} minutes"
    )


if __name__ == "__main__":
    main()
