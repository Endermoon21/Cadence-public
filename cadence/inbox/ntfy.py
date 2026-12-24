"""ntfy notifications (published as JSON to the server root). The access token is only ever sent as a header. It's never
logged or put in an event or exception text.
"""
from __future__ import annotations

import requests

TIMEOUT = (10, 30)


class Ntfy:
    def __init__(self, url: str, topic: str, token: str | None = None, *, http=None):
        self.url, self.topic, self._token = url.rstrip("/"), topic, token
        self.http = http or requests.Session()

    def send(self, title: str, message: str, actions: list[dict] = (), tags: list[str] = (),
             priority: int | None = None) -> None:
        body = {"topic": self.topic, "title": title, "message": message}
        if actions:
            body["actions"] = list(actions)
        if tags:
            body["tags"] = list(tags)
        if priority:
            body["priority"] = priority
        headers = {"Authorization": f"Bearer {self._token}"} if self._token else {}
        try:
            resp = self.http.post(self.url, json=body, headers=headers, timeout=TIMEOUT, allow_redirects=False)
        except requests.RequestException as exc:
            raise RuntimeError(f"ntfy unreachable ({type(exc).__name__})") from None
        if not 200 <= resp.status_code < 300:
            raise RuntimeError(f"ntfy answered HTTP {resp.status_code}")


def post_action(label: str, url: str, token: str) -> dict:
    """An ntfy 'http' action button that POSTs the single-use token in the body (not the URL, so it stays out of
    access logs) and clears the notification once tapped."""
    return {"action": "http", "label": label, "url": url, "method": "POST",
            "headers": {"Content-Type": "application/json"}, "body": f'{{"token": "{token}"}}', "clear": True}
