"""deploy/cadence/auto-update.sh (+ auto-update-github.py) and apply-release.sh --auto, run for real under bash on the
same fake Unraid as test_deploy_release.py. GitHub and ntfy are a small local HTTP server that answers from the test's
own git repo: the branch head, whether the live commit is in its history, the `tests` workflow state, and the tarball
(behind a redirect, like the real one). Nothing real is contacted."""
from __future__ import annotations

import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tests.test_deploy_release import Rig, out, sh

REPO = "Endermoon21/cadence"
TOKEN = "ghp_test_token_value"


class FakeGitHub:
    def __init__(self, rig: Rig):
        self.rig = rig
        self.head = rig.new
        self.ci = "success"          # success | failure | pending | none
        self.requests: list[tuple[str, str | None]] = []   # (path, Authorization header)
        self.ntfy: list[tuple[str, str]] = []             # (title, message)
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body=b"", ctype="application/json", headers=None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                outer.requests.append((self.path, self.headers.get("Authorization")))
                p = self.path.split("?")[0]
                if p == f"/repos/{REPO}/commits/main":
                    return self._send(200, outer.head.encode(), "text/plain")
                if p.startswith(f"/repos/{REPO}/compare/"):
                    a, b = p.rsplit("/", 1)[1].split("...")
                    return self._send(200, json.dumps({"status": outer.relation(a, b)}).encode())
                if p == f"/repos/{REPO}/actions/runs":
                    runs = []
                    if outer.ci != "none":
                        done = outer.ci in ("success", "failure")
                        runs = [{"name": "site", "status": "completed", "conclusion": "failure", "created_at": "2026-01-01"},
                                {"name": "tests", "created_at": "2026-01-02", "status": "completed" if done else "in_progress",
                                 "conclusion": outer.ci if done else None}]
                    return self._send(200, json.dumps({"workflow_runs": runs}).encode())
                if p.startswith(f"/repos/{REPO}/tarball/"):
                    return self._send(302, headers={"Location": f"{outer.url.replace('127.0.0.1', 'localhost')}/codeload/{p.rsplit('/', 1)[1]}"})  # another host
                if p.startswith("/codeload/"):
                    sha = p.rsplit("/", 1)[1]
                    tgz = subprocess.run(f"git archive --prefix=Endermoon21-cadence-{sha[:7]}/ {sha} | gzip", shell=True,
                                         cwd=rig.repo, capture_output=True, check=True).stdout
                    return self._send(200, tgz, "application/gzip")
                self._send(404)

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
                outer.ntfy.append((self.headers.get("Title", ""), body))
                self._send(200)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def relation(self, live, head):
        if live == head:
            return "identical"
        is_anc = lambda a, b: subprocess.run(["git", "merge-base", "--is-ancestor", a, b], cwd=self.rig.repo).returncode == 0  # noqa: E731
        if is_anc(live, head):
            return "ahead"
        return "behind" if is_anc(head, live) else "diverged"

    def messages(self, word):
        return [m for t, m in self.ntfy if word in (t + " " + m)]


class AutoRig:
    def __init__(self, rig: Rig):
        self.rig = rig
        self.gh = FakeGitHub(rig)
        app = rig.app
        (app / "deploy.env").write_text(f"CADENCE_DEPLOY_TOKEN={TOKEN}\n")
        (app / "deploy.env").chmod(0o600)
        with open(app / "cadence.env", "a") as f:
            f.write(f"CADENCE_NTFY_URL={self.gh.url}\nCADENCE_NTFY_TOPIC=cadence\n")
        rig.env["CADENCE_GITHUB_API"] = self.gh.url
        self.auto = app / ".deploy" / "auto"

    def set_live(self, ref):
        """Put `ref` live the way a first manual deploy does, so the updater has something to compare with."""
        r = sh(["bash", str(self.rig.repo / "deploy" / "deploy.sh"), "--no-fetch", "--ref", ref, "--baseline", self.rig.old,
                "--apply"], self.rig.repo, self.rig.env)
        assert r.returncode == 0, out(r)

    def commit(self, name="cadence/NEW_FILE.py", text="# changed\n", msg="change"):
        path = self.rig.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        self.rig.git("add", "-A"); self.rig.git("commit", "-q", "-m", msg)
        sha = self.rig.git("rev-parse", "HEAD").stdout.strip()
        self.gh.head = sha
        return sha

    def tick(self, *args):
        return sh(["bash", str(self.rig.app / "deploy" / "cadence" / "auto-update.sh"), *args], self.rig.repo, self.rig.env)

    def live(self):
        p = self.rig.app / "VERSION"
        return p.read_text().strip() if p.exists() else ""

    def stops(self):
        return [c for c in self.rig.calls() if c.startswith("stop")]


@pytest.fixture()
def ar(tmp_path):
    a = AutoRig(Rig(tmp_path))
    yield a
    a.gh.server.shutdown()


def test_a_release_with_a_migration_is_held_for_you_and_approve_deploys_it(ar):
    rig = ar.rig
    ar.set_live(rig.old)
    stops = len(ar.stops())
    r = ar.tick()
    assert r.returncode == 0, out(r)
    assert "holding" in out(r) and "database migration" in out(r)
    assert ar.live() == rig.old and rig.version() == rig.head - 1 and len(ar.stops()) == stops  # nothing was touched
    assert (ar.auto / "awaiting").read_text().strip() == rig.new
    assert len(ar.gh.messages("waiting for your OK")) == 1 and "--approve" in ar.gh.ntfy[0][1]
    r = ar.tick()                                   # a second pass says it is waiting and does not message again
    assert "waiting for your OK" in out(r) and len(ar.gh.ntfy) == 1
    r = ar.tick("--approve")
    assert r.returncode == 0, out(r)
    assert ar.live() == rig.new and rig.version() == rig.head
    assert (ar.auto / "awaiting").read_text().strip() == ""
    assert len(ar.gh.messages("Cadence deployed")) == 1
    assert "status=applied" in (rig.release() / "meta").read_text()


def test_a_code_only_release_deploys_by_itself_and_the_token_goes_only_to_the_api(ar):
    rig = ar.rig
    ar.set_live(rig.new)
    sha = ar.commit()
    before = rig.version()
    r = ar.tick()
    assert r.returncode == 0, out(r)
    assert ar.live() == sha and rig.version() == before
    assert (rig.app / "cadence" / "NEW_FILE.py").read_text() == "# changed\n"
    assert (rig.app / "scratch-script.py").exists()
    assert len(ar.gh.messages("Cadence deployed")) == 1
    assert "restart cadence-web" in rig.calls()
    assert "up to date" in out(ar.tick())
    api = [a for p, a in ar.gh.requests if p.startswith("/repos/")]
    cdn = [a for p, a in ar.gh.requests if p.startswith("/codeload/")]
    assert api and all(a == f"Bearer {TOKEN}" for a in api)
    assert cdn and all(a is None for a in cdn)     # the pre-signed download never sees the token
    assert TOKEN not in out(r)


def test_it_waits_for_green_tests_and_says_once_when_they_are_red(ar):
    rig = ar.rig
    ar.set_live(rig.new)
    sha = ar.commit()
    stops = len(ar.stops())
    for ci in ("pending", "none"):
        ar.gh.ci = ci
        r = ar.tick()
        assert r.returncode == 0 and "waiting" in out(r) and ar.live() == rig.new, out(r)
    assert not ar.gh.ntfy
    ar.gh.ci = "failure"
    for _ in range(2):
        assert "not deploying" in out(ar.tick())
    assert ar.live() == rig.new and len(ar.stops()) == stops
    assert len(ar.gh.messages("tests are red")) == 1       # once, not every five minutes
    ar.gh.ci = "success"                                    # a re-run that passes gets deployed
    assert ar.tick().returncode == 0 and ar.live() == sha


def test_it_will_not_overwrite_something_deployed_by_hand(ar):
    rig = ar.rig
    ar.set_live(rig.new)                       # live: `new`
    rig.git("checkout", "-q", "-b", "other", rig.old)
    ar.commit("cadence/OTHER.py", "# not in the live history\n")   # main now has a commit that does not contain `new`
    r = ar.tick()
    assert r.returncode == 0 and "not in main's history" in out(r).replace("main", "main"), out(r)
    assert ar.live() == rig.new
    assert len(ar.gh.messages("holding")) == 1


def test_it_waits_while_a_download_runs_and_deploys_when_it_is_done(ar):
    import sqlite3
    rig = ar.rig
    ar.set_live(rig.new)
    sha = ar.commit()
    conn = sqlite3.connect(rig.app / "data" / "cadence.db")
    conn.execute("INSERT INTO job(kind, target, state) VALUES ('fetch', 'x', 'running')")
    conn.commit()
    stops = len(ar.stops())
    r = ar.tick()
    assert r.returncode == 0 and "not now" in out(r) and ar.live() == rig.new and len(ar.stops()) == stops, out(r)
    assert not (ar.auto / "rejected").exists() and not ar.gh.ntfy          # busy is not a failure
    conn.execute("UPDATE job SET state='done'"); conn.commit(); conn.close()
    assert ar.tick().returncode == 0 and ar.live() == sha


def test_a_release_that_comes_up_broken_is_rolled_back_and_not_tried_again(ar):
    rig = ar.rig
    ar.set_live(rig.new)
    sha = ar.commit()
    (rig.fake / "unhealthy_when_version").write_text(sha)
    r = ar.tick()
    assert r.returncode == 0 and "ROLLED BACK" in out(r), out(r)
    assert ar.live() == rig.new
    assert (ar.auto / "rejected").read_text().startswith(sha)
    assert len(ar.gh.messages("deploy failed")) == 1 and "rolled back" in ar.gh.ntfy[0][1]
    stops = len(ar.stops())
    assert "rejected earlier" in out(ar.tick()) and len(ar.stops()) == stops        # no loop of failed deploys
    (rig.fake / "unhealthy_when_version").unlink()
    assert ar.tick("--retry").returncode == 0
    assert ar.tick().returncode == 0 and ar.live() == sha                           # forced another try, and it worked


def test_a_release_that_fails_its_checks_changes_nothing_and_is_not_retried(ar):
    rig = ar.rig
    ar.set_live(rig.new)
    (rig.app / "cadence" / "cli.py").write_text((rig.app / "cadence" / "cli.py").read_text() + "\n# hand edit\n")
    sha = ar.commit()
    stops = len(ar.stops())
    r = ar.tick()
    assert r.returncode == 0 and "outside a release" in out(r), out(r)
    assert ar.live() == rig.new and len(ar.stops()) == stops
    assert (ar.auto / "rejected").read_text().startswith(sha)
    assert "Nothing was changed" in ar.gh.ntfy[0][1]


def test_changes_to_the_deploy_machinery_are_held_too(ar):
    rig = ar.rig
    ar.set_live(rig.new)
    text = (rig.repo / "deploy/cadence/apply-release.sh").read_text() + "\n# a change to the deploy script itself\n"
    sha = ar.commit("deploy/cadence/apply-release.sh", text)
    r = ar.tick()
    assert "holding" in out(r) and "deploy/cadence/apply-release.sh" in out(r), out(r)
    assert ar.live() == rig.new and (ar.auto / "awaiting").read_text().strip() == sha


def test_a_docs_only_commit_is_not_deployed_and_not_looked_at_again(ar):
    rig = ar.rig
    ar.set_live(rig.new)
    sha = ar.commit("docs/NOTE.md", "# a note\n")
    stops = len(ar.stops())
    r = ar.tick()
    assert r.returncode == 0 and "nothing to deploy" in out(r) and len(ar.stops()) == stops, out(r)
    assert ar.live() == rig.new and (ar.auto / "seen").read_text().strip() == sha
    assert "changes nothing that runs here" in out(ar.tick())
    assert not ar.gh.ntfy


def test_a_manual_rollback_pauses_it_until_you_resume(ar):
    rig = ar.rig
    ar.set_live(rig.old)
    assert "holding" in out(ar.tick())
    assert ar.tick("--approve").returncode == 0 and ar.live() == rig.new      # a person approved `new`
    r = rig.deploy("--rollback")
    assert r.returncode == 0 and "paused" in out(r), out(r)
    assert ar.live() == rig.old and (ar.auto / "paused").exists()
    assert "paused" in out(ar.tick()) and ar.live() == rig.old
    ar.tick("--resume")
    r = ar.tick()
    assert "rejected earlier" in out(r) and "rolled back by hand" in out(r) and ar.live() == rig.old   # not put back
    st = ar.tick("--status")
    assert st.returncode == 0 and "auto-deploy:   on" in out(st)


def test_check_mode_changes_nothing_and_sends_nothing(ar):
    rig = ar.rig
    ar.set_live(rig.new)
    ar.commit()
    stops = len(ar.stops())
    r = ar.tick("--check")
    assert r.returncode == 0 and "a real pass would deploy" in out(r), out(r)
    assert ar.live() == rig.new and len(ar.stops()) == stops and not ar.gh.ntfy


def test_it_refuses_a_config_file_anyone_can_read(ar):
    (ar.rig.app / "deploy.env").chmod(0o644)
    r = ar.tick()
    assert r.returncode != 0 and "chmod 600" in out(r)
