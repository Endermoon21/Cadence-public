"""deploy/cadence/auto-update.sh (+ auto-update-notify.py) and apply-release.sh --auto, run for real under bash on the
same fake Unraid as test_deploy_release.py. GitHub is a bare git repository on disk that the updater fetches from, with
`main` and `green` branches moved the way the CI does; ntfy is a small local HTTP server. Nothing real is contacted."""
from __future__ import annotations

import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tests.test_deploy_release import Rig, out, sh


class FakeNtfy:
    """A tiny ntfy server: keeps every message posted to it."""

    def __init__(self):
        self.messages: list[tuple[str, str]] = []   # (title, message)
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
                outer.messages.append((self.headers.get("Title", ""), body))
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def matching(self, word):
        return [m for t, m in self.messages if word in (t + " " + m)]


class AutoRig:
    """The fake GitHub is a bare git repository the updater fetches from (a plain path instead of git@github.com:...);
    `main` and `green` in it move the way they do on GitHub: main with every merge, green when the tests passed."""

    def __init__(self, rig: Rig):
        self.rig = rig
        self.ntfy = FakeNtfy()
        self.ci = "success"          # success: a commit goes green as soon as it lands on main; anything else: it does not
        self.remote = rig.tmp / "remote.git"
        sh(["git", "init", "-q", "--bare", str(self.remote)], rig.tmp, os.environ, check=True)
        self.push(rig.new, green=True)
        app = rig.app
        (app / "secrets" / "deploy_key").write_text("not a real key; the fake git never uses it\n")
        (app / "secrets" / "deploy_key").chmod(0o600)
        (app / "deploy.env").write_text(f"CADENCE_DEPLOY_REMOTE={self.remote}\n")
        with open(app / "cadence.env", "a") as f:
            f.write(f"CADENCE_NTFY_URL={self.ntfy.url}\nCADENCE_NTFY_TOPIC=cadence\n")
        self.auto = app / ".deploy" / "auto"

    def push(self, sha, green):
        refs = ["refs/heads/main"] + (["refs/heads/green"] if green else [])
        for ref in refs:
            sh(["git", "push", "-q", "--force", str(self.remote), f"{sha}:{ref}"], self.rig.repo, os.environ, check=True)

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
        self.push(sha, green=self.ci == "success")
        return sha

    def go_green(self, sha):
        self.push(sha, green=True)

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
    a.ntfy.server.shutdown()


def test_a_release_with_a_migration_is_held_for_you_and_approve_deploys_it(ar):
    rig = ar.rig
    ar.set_live(rig.old)
    stops = len(ar.stops())
    r = ar.tick()
    assert r.returncode == 0, out(r)
    assert "holding" in out(r) and "database migration" in out(r)
    assert ar.live() == rig.old and rig.version() == rig.head - 1 and len(ar.stops()) == stops  # nothing was touched
    assert (ar.auto / "awaiting").read_text().strip() == rig.new
    assert len(ar.ntfy.matching("waiting for your OK")) == 1 and "--approve" in ar.ntfy.messages[0][1]
    r = ar.tick()                                   # a second pass says it is waiting and does not message again
    assert "waiting for your OK" in out(r) and len(ar.ntfy.messages) == 1
    r = ar.tick("--approve")
    assert r.returncode == 0, out(r)
    assert ar.live() == rig.new and rig.version() == rig.head
    assert (ar.auto / "awaiting").read_text().strip() == ""
    assert len(ar.ntfy.matching("Cadence deployed")) == 1
    assert "status=applied" in (rig.release() / "meta").read_text()


def test_a_code_only_release_deploys_by_itself(ar):
    rig = ar.rig
    ar.set_live(rig.new)
    sha = ar.commit()
    before = rig.version()
    r = ar.tick()
    assert r.returncode == 0, out(r)
    assert ar.live() == sha and rig.version() == before
    assert (rig.app / "cadence" / "NEW_FILE.py").read_text() == "# changed\n"
    assert (rig.app / "scratch-script.py").exists()
    assert len(ar.ntfy.matching("Cadence deployed")) == 1
    assert "restart cadence-web" in rig.calls()
    assert "up to date" in out(ar.tick())


def test_it_only_ever_sees_green_commits(ar):
    rig = ar.rig
    ar.set_live(rig.new)
    ar.ci = "pending"
    sha = ar.commit()                               # on main, but the tests have not passed
    stops = len(ar.stops())
    r = ar.tick()
    assert r.returncode == 0 and "waiting for its tests" in out(r) and ar.live() == rig.new, out(r)
    assert not ar.ntfy.messages
    with open(rig.app / "deploy.env", "a") as f:
        f.write("CADENCE_DEPLOY_RED_AFTER_MIN=0\n")  # "a while" is now
    for _ in range(2):
        assert "did not pass" in out(ar.tick())
    assert ar.live() == rig.new and len(ar.stops()) == stops
    assert len(ar.ntfy.matching("tests have not passed")) == 1     # once, not every five minutes
    ar.go_green(sha)                                 # a re-run that passes gets deployed
    assert ar.tick().returncode == 0 and ar.live() == sha


def test_it_waits_for_a_first_green_commit(ar):
    rig = ar.rig
    ar.set_live(rig.new)
    sh(["git", "push", "-q", str(ar.remote), ":refs/heads/green"], rig.repo, os.environ, check=True)  # no green branch yet
    r = ar.tick()
    assert r.returncode == 0 and "no green branch yet" in out(r) and ar.live() == rig.new, out(r)


def test_it_will_not_overwrite_something_deployed_by_hand(ar):
    rig = ar.rig
    ar.set_live(rig.new)                       # live: `new`
    rig.git("checkout", "-q", "-b", "other", rig.old)
    ar.commit("cadence/OTHER.py", "# not in the live history\n")   # green now has a commit that does not contain `new`
    r = ar.tick()
    assert r.returncode == 0 and "not in green's history" in out(r), out(r)
    assert ar.live() == rig.new
    assert len(ar.ntfy.matching("holding")) == 1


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
    assert not (ar.auto / "rejected").exists() and not ar.ntfy.messages          # busy is not a failure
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
    assert len(ar.ntfy.matching("deploy failed")) == 1 and "rolled back" in ar.ntfy.messages[0][1]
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
    assert "Nothing was changed" in ar.ntfy.messages[0][1]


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
    assert not ar.ntfy.messages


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
    assert ar.live() == rig.new and len(ar.stops()) == stops and not ar.ntfy.messages


def test_it_refuses_a_missing_or_loose_deploy_key(ar):
    key = ar.rig.app / "secrets" / "deploy_key"
    key.chmod(0o644)
    r = ar.tick()
    assert r.returncode != 0 and "chmod 600" in out(r)
    key.unlink()
    r = ar.tick()
    assert r.returncode != 0 and "no deploy key" in out(r)
