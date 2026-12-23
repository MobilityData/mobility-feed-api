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
"""Post messages to Slack incoming webhooks."""

import logging
from typing import Final, Optional

import requests

DEFAULT_TIMEOUT_SECONDS: Final[float] = 5.0


def post_slack_webhook(
    webhook_url: Optional[str],
    blocks: list[dict],
    text: Optional[str] = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> bool:
    """Post a Block Kit message to a Slack incoming webhook.

    Best-effort: failures are logged and never raised, so a Slack outage cannot fail the caller.
    The webhook URL is a credential, so it is never logged.

    :param webhook_url: The incoming webhook URL. When empty, nothing is sent.
    :param blocks: The Block Kit blocks of the message.
    :param text: Fallback text, shown in notifications.
    :return: True if Slack accepted the message.
    """
    if not webhook_url:
        logging.warning("Slack webhook URL is not configured; skipping Slack notification.")
        return False

    payload: dict = {"blocks": blocks}
    if text:
        payload["text"] = text
    try:
        response = requests.post(webhook_url, json=payload, timeout=timeout)
    except requests.RequestException as error:
        logging.error("Slack webhook request failed: %s", error.__class__.__name__)
        return False

    if not 200 <= response.status_code < 300:
        logging.error("Slack webhook returned HTTP %s: %s", response.status_code, response.text[:200])
        return False
    return True
