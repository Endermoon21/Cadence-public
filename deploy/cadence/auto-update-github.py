#!/usr/bin/env python3
"""The GitHub and ntfy side of auto-update.sh. Standard library only: it runs in the Cadence image, because Unraid
itself has no Python (and no jq).

  auto-update-github.py state    --repo OWNER/NAME --branch main --live SHA --workflow tests
      prints key=value lines:  head=<sha of the branch>   relation=ahead|identical|behind|diverged|unknown
                               ci=success|pending|failure|none   ci_detail=<one line>
  auto-update-github.py download --repo OWNER/NAME --sha SHA --out FILE
      saves the tarball of that commit (the same files `git archive` gives)
  auto-update-github.py notify   --title TEXT --message TEXT [--priority N]
      sends an ntfy message if CADENCE_NTFY_URL and CADENCE_NTFY_TOPIC are set; never fails the caller

The token is read from CADENCE_DEPLOY_TOKEN (a fine-grained, read-only token for the one repository: Contents, Actions
and Metadata read). It is never printed, and it is not sent anywhere but api.github.com (the tarball download is
redirected to a pre-signed address, which gets no token). CADENCE_GITHUB_API overrides the API address (for tests).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

API = os.environ.get("CADENCE_GITHUB_API", "https://api.github.com").rstrip("/")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # we follow redirects ourselves, so the token never goes to another host
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _get(url: str, accept: str, token: str | None, timeout: int = 60):
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "cadence-auto-update",
                                               "X-GitHub-Api-Version": "2022-11-28"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    return _opener.open(req, timeout=timeout)


def api(path: str, token: str, accept: str = "application/vnd.github+json") -> bytes:
    with _get(API + path, accept, token) as r:
        return r.read()


def state(repo: str, branch: str, live: str, workflow: str, token: str) -> dict[str, str]:
    out: dict[str, str] = {}
    head = api(f"/repos/{repo}/commits/{urllib.parse.quote(branch, safe='')}", token,
               "application/vnd.github.sha").decode().strip()
    if len(head) != 40:
        raise RuntimeError(f"unexpected answer for the head of {branch}")
    out["head"] = head
    if not live:
        out["relation"] = "unknown"
    elif live == head:
        out["relation"] = "identical"
    else:
        try:
            cmp = json.loads(api(f"/repos/{repo}/compare/{live}...{head}?per_page=1", token))
            out["relation"] = cmp.get("status", "unknown")  # ahead = main has the live commit in its history
        except urllib.error.HTTPError as e:
            if e.code != 404:  # 404: GitHub does not know the live commit (a local-only build)
                raise
            out["relation"] = "unknown"
    runs = json.loads(api(f"/repos/{repo}/actions/runs?head_sha={head}&per_page=50", token)).get("workflow_runs", [])
    mine = sorted((r for r in runs if r.get("name") == workflow), key=lambda r: r.get("created_at", ""))
    if not mine:
        out["ci"], out["ci_detail"] = "none", f"no '{workflow}' run for this commit yet"
    else:
        r = mine[-1]  # the newest run of that workflow (a re-run is the same run with a newer attempt)
        if r.get("status") != "completed":
            out["ci"], out["ci_detail"] = "pending", f"'{workflow}' is {r.get('status')}"
        elif r.get("conclusion") == "success":
            out["ci"], out["ci_detail"] = "success", f"'{workflow}' passed"
        else:
            out["ci"], out["ci_detail"] = "failure", f"'{workflow}' {r.get('conclusion')}"
    return out


def download(repo: str, sha: str, out_path: str, token: str) -> None:
    url = f"{API}/repos/{repo}/tarball/{sha}"
    for _ in range(5):
        try:
            same_host = urllib.parse.urlsplit(url).netloc == urllib.parse.urlsplit(API).netloc
            resp = _get(url, "application/vnd.github+json", token if same_host else None, timeout=300)
            break
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
                url = urllib.parse.urljoin(url, e.headers["Location"])
                continue
            raise
    else:
        raise RuntimeError("too many redirects")
    tmp = out_path + ".part"
    with resp, open(tmp, "wb") as f:
        while chunk := resp.read(1 << 20):
            f.write(chunk)
    os.replace(tmp, out_path)


def notify(title: str, message: str, priority: str) -> None:
    url, topic = os.environ.get("CADENCE_NTFY_URL", ""), os.environ.get("CADENCE_NTFY_TOPIC", "")
    if not (url and topic):
        print("no ntfy configured: not sent")
        return
    req = urllib.request.Request(f"{url.rstrip('/')}/{topic}", data=message.encode(), method="POST",
                                 headers={"Title": title, "Priority": priority, "Tags": "package",
                                          "User-Agent": "cadence-auto-update"})
    if tok := os.environ.get("CADENCE_NTFY_TOKEN"):
        req.add_header("Authorization", f"Bearer {tok}")
    try:
        with urllib.request.urlopen(req, timeout=15):
            pass
        print("ntfy sent")
    except Exception as e:  # a lost notification is never a reason to fail a deploy
        print(f"ntfy failed: {type(e).__name__}", file=sys.stderr)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("state"); s.add_argument("--repo", required=True); s.add_argument("--branch", default="main")
    s.add_argument("--live", default=""); s.add_argument("--workflow", default="tests")
    d = sub.add_parser("download"); d.add_argument("--repo", required=True); d.add_argument("--sha", required=True)
    d.add_argument("--out", required=True)
    n = sub.add_parser("notify"); n.add_argument("--title", required=True); n.add_argument("--message", required=True)
    n.add_argument("--priority", default="default")
    a = ap.parse_args(argv)
    if a.cmd == "notify":
        notify(a.title, a.message, a.priority)
        return 0
    token = os.environ.get("CADENCE_DEPLOY_TOKEN", "")
    if not token:
        print("error=CADENCE_DEPLOY_TOKEN is not set", file=sys.stderr)
        return 1
    try:
        if a.cmd == "state":
            for k, v in state(a.repo, a.branch, a.live, a.workflow, token).items():
                print(f"{k}={v}")
        else:
            download(a.repo, a.sha, a.out, token)
            print(f"saved={a.out}")
    except urllib.error.HTTPError as e:  # never print the response body or headers: nothing here needs them
        print(f"error=GitHub answered {e.code} {e.reason} for {a.cmd}"
              + (" (is the token valid, and does it cover this repository?)" if e.code in (401, 403, 404) else ""),
              file=sys.stderr)
        return 1
    except Exception as e:
        print(f"error={type(e).__name__}: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
