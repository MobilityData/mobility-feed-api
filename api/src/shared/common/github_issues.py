#
#   MobilityData 2026
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#   You may obtain a copy of the License at
#
#        http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
"""Create issues through the GitHub REST API."""

from typing import Final, Sequence

import requests

GITHUB_API_URL: Final[str] = "https://api.github.com"
DEFAULT_TIMEOUT_SECONDS: Final[float] = 10.0
# Enough of GitHub's error body to tell a bad label from a bad token, without logging a whole page.
_MAX_ERROR_BODY_LENGTH: Final[int] = 300


class GithubIssueError(Exception):
    """Raised when GitHub did not create the issue."""


def create_github_issue(
    repo: str,
    token: str,
    title: str,
    body: str,
    labels: Sequence[str] = (),
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> str:
    """Create an issue in ``repo`` (``owner/name``) and return its HTML URL.

    :raises GithubIssueError: if the request fails or GitHub does not create the issue.
    """
    try:
        response = requests.post(
            f"{GITHUB_API_URL}/repos/{repo}/issues",
            json={"title": title, "body": body, "labels": list(labels)},
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=timeout,
        )
    except requests.RequestException as error:
        raise GithubIssueError(f"Request to GitHub failed: {error.__class__.__name__}") from error

    if response.status_code != 201:
        raise GithubIssueError(
            f"GitHub returned HTTP {response.status_code} when creating an issue in {repo}: "
            f"{response.text[:_MAX_ERROR_BODY_LENGTH]}"
        )
    try:
        issue_url = response.json().get("html_url")
    except ValueError as error:
        raise GithubIssueError("GitHub returned an invalid JSON response.") from error
    if not issue_url:
        raise GithubIssueError("GitHub response has no html_url.")
    return issue_url
