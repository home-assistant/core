"""Keep the agentic-approval label of a pull request in sync with its agentic reviews.

Usage: python3 -m script.agentic_approval <pr-number>

Needs GH_TOKEN and GITHUB_REPOSITORY.

Adds the label to an open, non-draft pull request to dev when, at its head:
- the last complete review of the PR reviewer is LGTM, made at the head or at a
  commit with the same diff, which the PR reviewer does not review again;
- the quality scale reviewer found no issues or does not apply.

Removes it from any other open pull request. Closed pull requests keep theirs.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from typing import Any

from script.pr_reviewer.collect import (
    BOT,
    COMPLETE_MARKER,
    MAX_SNAPSHOT_DIFF_LINES,
    diff_id,
    gh_list,
    pr_diff,
    review_diff,
    split_snapshots,
)

LABEL = "agentic-approval"
LGTM = re.compile(r"^✅ LGTM\.", re.MULTILINE)
# gh-aw appends this hidden marker after the agent's text, so the last one in a
# comment names the workflow that posted it.
GH_AW_MARKER = "<!-- gh-aw-agentic-workflow:"
# gh-aw marks output that its threat detection flagged or could not check, and
# needs a human before any automation acts on it.
THREAT_MARKER = "<!-- gh-aw-threat-"
# Start of the comment the quality scale reviewer posts when it does not apply.
NOT_APPLICABLE_MARKER = "<!-- quality-scale-reviewer-not-applicable -->"


def gh_api(*args: str) -> str | None:
    """Return the output of `gh api`, or None when GitHub answers 404."""
    result = subprocess.run(
        ["gh", "api", *args], capture_output=True, encoding="utf-8", check=False
    )
    if result.returncode:
        if "HTTP 404" not in result.stderr:
            sys.exit(result.stderr)
        return None
    return result.stdout


def posted_by_bot(item: dict[str, Any]) -> bool:
    """Return whether a workflow of this repository posted a review or comment."""
    return (item["user"] or {}).get("login") == BOT


def posted_by_agent(item: dict[str, Any], workflow_id: str) -> bool:
    """Return whether gh-aw posted a review or comment for an agentic workflow."""
    _, found, footer = (item["body"] or "").rpartition(GH_AW_MARKER)
    return (
        posted_by_bot(item)
        and bool(found)
        and f"workflow_id: {workflow_id}," in footer.partition("-->")[0]
    )


def pr_reviewer_approves(
    repo: str, pr: dict[str, Any], reviews: list[dict[str, Any]]
) -> bool:
    """Return whether the PR reviewer's last complete review is LGTM for the head."""
    complete = sorted(
        (
            review
            for review in reviews
            if posted_by_agent(review, "pr-reviewer")
            and COMPLETE_MARKER in review["body"]
        ),
        key=lambda review: review["submitted_at"] or "",
    )
    if (
        not complete
        or not LGTM.search(complete[-1]["body"])
        or THREAT_MARKER in complete[-1]["body"]
    ):
        return False
    reviewed_head = complete[-1]["commit_id"]
    head = pr["head"]["sha"]
    if reviewed_head == head:
        return True
    # The same check as collect.py: only dev merged in since the review.
    base = pr["base"]["ref"]
    diff = pr_diff(repo, base, head)
    reviewed_diff = pr_diff(repo, base, reviewed_head)
    _, snapshot_diff = split_snapshots(diff)
    with_snapshots = snapshot_diff.count(b"\n") <= MAX_SNAPSHOT_DIFF_LINES
    return diff_id(review_diff(reviewed_diff, with_snapshots)) == diff_id(
        review_diff(diff, with_snapshots)
    )


def quality_scale_approves(
    repo: str, pr: dict[str, Any], reviews: list[dict[str, Any]]
) -> bool:
    """Return whether the quality scale reviewer's latest output for the head passes."""
    head = pr["head"]["sha"]
    commit = f"commit: {head}"
    not_applicable = f"✅ Not applicable at {head}:"
    latest_pass = latest_flagged = ""
    for comment in gh_list(f"repos/{repo}/issues/{pr['number']}/comments?per_page=100"):
        body = comment["body"] or ""
        # The quality-scale-reviewer can post from the workflow prepare job or from the
        # agent job, so we need to check both.
        if posted_by_agent(comment, "quality-scale-reviewer"):
            # A flagged output needs a human, so it cancels any earlier pass.
            if THREAT_MARKER in body:
                latest_flagged = max(latest_flagged, comment["created_at"])
            elif LGTM.search(body) and commit in body:
                latest_pass = max(latest_pass, comment["created_at"])
        elif (
            posted_by_bot(comment)
            and body.startswith(NOT_APPLICABLE_MARKER)
            and GH_AW_MARKER not in body
            and not_applicable in body
        ):
            latest_pass = max(latest_pass, comment["created_at"])
    # Issues come as a review, not a comment: a newer one on this head beats the pass.
    return latest_pass > latest_flagged and all(
        (review["submitted_at"] or "") < latest_pass
        for review in reviews
        if posted_by_agent(review, "quality-scale-reviewer")
        and review["commit_id"] == head
    )


def approved(repo: str, pr: dict[str, Any]) -> bool:
    """Return whether both agentic reviewers approve the pull request's head."""
    if pr["base"]["ref"] != "dev" or pr["draft"]:
        return False
    reviews = gh_list(f"repos/{repo}/pulls/{pr['number']}/reviews?per_page=100")
    return quality_scale_approves(repo, pr, reviews) and pr_reviewer_approves(
        repo, pr, reviews
    )


def main() -> None:
    """Add or remove the label to match the agentic reviews of a pull request."""
    parser = argparse.ArgumentParser(
        description="Keep the agentic-approval label in step with the agentic reviews."
    )
    parser.add_argument("pr_number", type=int)
    number = parser.parse_args().pr_number
    repo = os.environ["GITHUB_REPOSITORY"]

    if (response := gh_api(f"repos/{repo}/pulls/{number}")) is None:
        print(f"#{number} is not a pull request")
        return
    pr = json.loads(response)
    if pr["state"] != "open":
        print(f"#{number} is closed")
        return
    try:
        is_approved = approved(repo, pr)
    except subprocess.CalledProcessError:
        # A request GitHub refuses, such as a diff too large, counts as not approved.
        is_approved = False
    # Written whatever the labels read with the pull request, which can be stale.
    if is_approved:
        gh_api(
            "-X",
            "POST",
            f"repos/{repo}/issues/{number}/labels",
            "-f",
            f"labels[]={LABEL}",
        )
        print(f"#{number} is approved: it has the {LABEL} label")
    else:
        gh_api("-X", "DELETE", f"repos/{repo}/issues/{number}/labels/{LABEL}")
        print(f"#{number} is not approved: it has no {LABEL} label")


if __name__ == "__main__":
    main()
