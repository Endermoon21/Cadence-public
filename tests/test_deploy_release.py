"""deploy/deploy.sh + deploy/cadence/apply-release.sh, run for real under bash against a fake Unraid: a temp folder as
the appdata, a real SQLite ledger, a fake `ssh` (runs the command locally) and a fake `docker` (keeps container state
in files and runs the image's Python locally). Nothing real is contacted."""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from cadence.ledger import db

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(not all(shutil.which(t) for t in ("bash", "git", "sqlite3", "flock", "tar")),
                                reason="needs bash, git, sqlite3, flock and tar")

FAKE_DOCKER = r'''#!__PY__
"""A fake docker. State: $FAKE/containers/NAME (a json file); every call is appended to $FAKE/calls.log."""
import json, os, subprocess, sys, tempfile
from pathlib import Path

FAKE = Path(os.environ["FAKE_DOCKER"])
args = sys.argv[1:]
with open(FAKE / "calls.log", "a") as f:
    f.write(" ".join(a for a in args if not a.startswith("import ")).replace("\n", " ")[:200] + "\n")
(FAKE / "containers").mkdir(exist_ok=True)


def cpath(n): return FAKE / "containers" / n
def load(n): return json.loads(cpath(n).read_text()) if cpath(n).exists() else None
def save(n, d): cpath(n).write_text(json.dumps(d))
def unhealthy():
    mark = FAKE / "unhealthy_when_version"
    version = (Path(os.environ["CADENCE_APPDATA"]) / "VERSION")
    return mark.exists() and version.exists() and version.read_text().strip() == mark.read_text().strip()


cmd = args[0] if args else ""
if cmd == "image":
    sys.exit(0)
if cmd == "ps":
    p = FAKE / "ps"
    sys.stdout.write(p.read_text() if p.exists() else "")
    sys.exit(0)
if cmd == "inspect":
    rest = args[1:]
    fmt = None
    if rest and rest[0] == "-f":
        fmt, rest = rest[1], rest[2:]
    c = load(rest[0])
    if c is None:
        sys.exit(1)
    if fmt is None:
        sys.exit(0)
    if "State.Running" in fmt:
        print("true" if c["running"] else "false")
    elif "Health" in fmt and "Status" in fmt and "index" not in fmt:
        print("unhealthy" if unhealthy() else "healthy")
    elif "PortBindings" in fmt:  # the real format prints "HostIp:HostPort " per binding
        print("".join(p + " " for p in c.get("ports", [])))
    elif "Mounts" in fmt:
        print("".join(m + "|" for m in c.get("mounts", [])))
    elif "Labels" in fmt:
        print(c.get("label", ""))
    else:
        print("running")
    sys.exit(0)
if cmd in ("stop", "restart", "rm"):
    names = [a for a in args[1:] if not a.startswith("-") and not a.isdigit()]
    for n in names:
        c = load(n)
        if cmd == "rm":
            cpath(n).unlink(missing_ok=True)
        elif c is not None:
            c["running"] = cmd == "restart"
            save(n, c)
    sys.exit(0)
if cmd == "exec":  # apply-release.sh probes with timeout=5, run-cadence-serve.sh with timeout=2
    sys.exit(1 if unhealthy() and any("timeout=5" in a for a in args) else 0)
if cmd == "run":
    rest = args[1:]
    detach = "-d" in rest
    name = label = None
    mounts, env, ports, i = [], {}, [], 0
    while i < len(rest):
        a = rest[i]
        if a == "--name": name = rest[i + 1]; i += 2
        elif a == "--label": label = rest[i + 1].split("=", 1)[1]; i += 2
        elif a == "-v": mounts.append(rest[i + 1].split(":")); i += 2
        elif a == "-e":
            k, eq, v = rest[i + 1].partition("=")
            if eq:  # a bare `-e NAME` passes the caller's own value on, which the child inherits here
                env[k] = v
            i += 2
        elif a == "-p": ports.append(rest[i + 1].rsplit(":", 1)[0]); i += 2
        elif a in ("--env-file", "--user", "--entrypoint", "--restart", "--network", "--health-cmd", "--health-interval",
                   "--health-retries", "--log-opt", "--cap-add", "--device"): i += 2
        elif a.startswith("-"): i += 1
        else: break
    image, argv = rest[i], rest[i + 1:]
    if detach:
        save(name, {"running": True, "label": label, "ports": ports})
        sys.exit(0)
    # a throw-away container: /app is the appdata with the mounted overlays (the staged release's cadence/) on top
    farm = Path(tempfile.mkdtemp(prefix="fakeapp"))
    app = Path(env["APP_HOST"] if "APP_HOST" in env else os.environ["CADENCE_APPDATA"])
    for e in app.iterdir():
        (farm / e.name).symlink_to(e)
    for m in mounts:
        if len(m) >= 2 and m[1].startswith("/app/"):
            (farm / m[1][5:]).unlink(missing_ok=True)
            (farm / m[1][5:]).symlink_to(m[0])

    other = {m[1]: m[0] for m in mounts if len(m) >= 2 and m[1].startswith("/") and not m[1].startswith("/app")}

    def tr(s):
        for dst, src in other.items():  # a mount outside /app (the updater's /auto folder)
            if s == dst or s.startswith(dst + "/"):
                return src + s[len(dst):]
        return s.replace("/app", str(farm))
    penv = dict(os.environ)
    for k, v in env.items():
        if k != "HOME":  # the real container's HOME is /tmp; here the test's own Python needs its user site
            penv[k] = tr(v)
    inner = [p for p in penv.get("PYTHONPATH", "").split(":") if p and p.startswith(str(farm))]  # the container's own paths
    penv["PYTHONPATH"] = os.pathsep.join([str(farm)] + inner + [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p])
    penv["PYTHONDONTWRITEBYTECODE"] = "1"
    argv = [sys.executable if a == "python3" else tr(a) for a in argv]
    sys.exit(subprocess.run(argv, env=penv, cwd=str(farm)).returncode)
sys.exit(0)
'''

FAKE_SSH = '#!/bin/bash\n# fake ssh: ssh [-o x]... HOST COMMAND  ->  run COMMAND locally\nwhile [ "$1" = -o ]; do shift 2; done\nshift\n[ $# -eq 0 ] && exit 0\nexec bash -c "$*"\n'


def sh(cmd, cwd, env, check=False):
    r = subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True)
    if check and r.returncode:
        raise AssertionError(f"{cmd} -> {r.returncode}\n{r.stdout}\n{r.stderr}")
    return r


class Rig:
    """A git repo holding two commits (`old`: the code live on the fake Unraid, `new`: the working tree incl. migration
    021), the fake Unraid appdata with a v20 ledger, and the environment that points deploy.sh at them."""

    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.repo, self.app, self.fake, self.bin = tmp / "repo", tmp / "appdata", tmp / "fake", tmp / "bin"
        for d in (self.repo, self.app, self.fake, self.bin):
            d.mkdir()
        # the working tree as the NEW release (no pycache, no egg-info)
        for d in ("cadence", "deploy"):
            shutil.copytree(ROOT / d, self.repo / d, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.bak*"))
        shutil.copy(ROOT / "pyproject.toml", self.repo / "pyproject.toml")
        self.mig = "cadence/ledger/migrations"
        self.head = db.head()
        assert self.head >= 21
        g = lambda *a: sh(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], self.repo, os.environ, check=True)  # noqa: E731
        g("init", "-q", "-b", "main")
        # old = the same tree minus the newest migration
        newest = next(iter(sorted((self.repo / self.mig).glob(f"{self.head:03d}_*.sql"))))
        self.newest_text = newest.read_text()
        self.newest_name = newest.name
        newest.unlink()
        g("add", "-A"); g("commit", "-q", "-m", "old")
        self.old = g("rev-parse", "HEAD").stdout.strip()
        newest.write_text(self.newest_text)
        (self.repo / "cadence" / "NEW_FILE.py").write_text("# only in the new release\n")
        g("add", "-A"); g("commit", "-q", "-m", "new")
        self.new = g("rev-parse", "HEAD").stdout.strip()
        self.git = g
        # the fake Unraid: the OLD tree, a ledger at head-1, secrets, library and staging folders
        sh(["bash", "-c", f"git archive {self.old} | tar -x -C {self.app}"], self.repo, os.environ, check=True)
        (self.app / "data").mkdir(); (self.app / "secrets").mkdir()
        (self.app / "secrets" / "token.json").write_text("{}")
        (self.app / "cadence.env").write_text("CADENCE_API_KEY=" + "k" * 30 + "\n")
        (self.app / "cadence.env").chmod(0o600)
        (self.app / "web.env").write_text("X=1\n"); (self.app / "web.env").chmod(0o600)
        (self.app / "scratch-script.py").write_text("print('not in git, must survive')\n")
        (self.tmp / "lib").mkdir(); (self.tmp / "stg").mkdir()
        old_mig = tmp / "old_mig"; old_mig.mkdir()
        for f in (self.app / self.mig).glob("*.sql"):
            shutil.copy(f, old_mig)
        conn = db.connect(self.app / "data" / "cadence.db")
        db.migrate(conn, old_mig)
        conn.commit(); conn.close()
        for t in ("ffmpeg", "ffprobe"):
            (self.bin / t).write_text("#!/bin/sh\nexit 0\n"); (self.bin / t).chmod(0o755)
        (self.bin / "ssh").write_text(FAKE_SSH); (self.bin / "ssh").chmod(0o755)
        (self.bin / "docker").write_text(FAKE_DOCKER.replace("__PY__", sys.executable)); (self.bin / "docker").chmod(0o755)
        for n, lab in (("cadence-serve", "serve"), ("cadence-web", "web")):
            (self.fake / "containers").mkdir(exist_ok=True)
            (self.fake / "containers" / n).write_text(json.dumps({"running": True, "label": lab, "ports": ["127.0.0.1:8765"]}))
        self.env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", FAKE_DOCKER=str(self.fake),
                        CADENCE_APPDATA=str(self.app), CADENCE_DEPLOY_HOST="fake@host",
                        CADENCE_DEPLOY_CONFIG=str(tmp / "no-config"), CADENCE_HOST_LIBRARY=str(tmp / "lib"),
                        CADENCE_HOST_STAGING=str(tmp / "stg"), CADENCE_DEPLOY_HEALTH_WAIT="3",
                        CADENCE_PUBLISH="127.0.0.1:8765", PYTHONDONTWRITEBYTECODE="1")

    def deploy(self, *args, baseline=True):
        a = ["bash", str(self.repo / "deploy" / "deploy.sh"), "--no-fetch", "--ref", self.new, *args]
        if baseline and "--rollback" not in args and "--status" not in args:
            a += ["--baseline", self.old]
        return sh(a, self.repo, self.env)

    def version(self):
        conn = sqlite3.connect(self.app / "data" / "cadence.db")
        try:
            return conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
        finally:
            conn.close()

    def calls(self):
        p = self.fake / "calls.log"
        return p.read_text().splitlines() if p.exists() else []

    def release(self):
        rels = sorted((self.app / ".deploy" / "releases").glob("*-*"))
        return rels[-1] if rels else None


@pytest.fixture()
def rig(tmp_path):
    return Rig(tmp_path)


def out(r):
    return r.stdout + r.stderr


def test_the_checks_change_nothing_that_is_live(rig):
    r = rig.deploy()
    assert r.returncode == 0, out(r)
    assert f"migrations to apply (after a backup): {rig.head}" in out(r)
    assert rig.version() == rig.head - 1
    assert not (rig.app / "VERSION").exists() and not (rig.app / "cadence" / "NEW_FILE.py").exists()
    assert not any(c.startswith(("stop", "rm", "restart")) for c in rig.calls())
    assert not (rig.app / ".deploy" / "releases").exists() or not list((rig.app / ".deploy" / "releases").iterdir())
    assert "Run again with --apply" in out(r)


def test_a_first_deploy_needs_a_baseline(rig):
    r = rig.deploy(baseline=False)
    assert r.returncode != 0 and "first deploy" in out(r) and "--baseline" in out(r)


def test_apply_migrates_swaps_the_code_and_leaves_everything_else(rig):
    r = rig.deploy("--apply")
    assert r.returncode == 0, out(r)
    assert rig.version() == rig.head
    assert (rig.app / "VERSION").read_text().strip() == rig.new
    assert (rig.app / "cadence" / "NEW_FILE.py").exists()
    assert (rig.app / rig.mig / rig.newest_name).read_text() == rig.newest_text
    assert (rig.app / "scratch-script.py").exists() and (rig.app / "secrets" / "token.json").exists()
    assert (rig.app / "cadence.env").read_text().startswith("CADENCE_API_KEY=")
    rel = rig.release()
    meta = (rel / "meta").read_text()
    assert "status=applied" in meta and f"schema_before={rig.head - 1}" in meta and f"schema_after={rig.head}" in meta
    backup = sqlite3.connect(rel / "cadence.db")
    assert backup.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == rig.head - 1  # taken BEFORE migrating
    assert backup.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert (rel / "prev-code.tgz").stat().st_size > 0
    assert (rig.app / ".deploy" / "current-release").read_text().strip() == rel.name
    assert "restart cadence-web" in rig.calls()
    st = rig.deploy("--status")
    assert st.returncode == 0 and rig.new in out(st) and "status=applied" in out(st)


def test_a_second_deploy_of_the_same_release_is_clean_and_needs_no_baseline(rig):
    assert rig.deploy("--apply").returncode == 0
    r = rig.deploy("--apply", baseline=False)
    assert r.returncode == 0, out(r)
    assert "no migrations to apply" in out(r)


def test_a_ledger_ahead_of_the_release_is_refused(rig):
    conn = sqlite3.connect(rig.app / "data" / "cadence.db")
    conn.execute("INSERT INTO schema_version(version, applied_at) VALUES (?, 'x')", (rig.head + 5,))
    conn.commit(); conn.close()
    r = rig.deploy("--apply")
    assert r.returncode != 0 and "OLDER than the ledger" in out(r)
    assert not any(c.startswith(("stop", "rm")) for c in rig.calls())
    assert not (rig.app / "VERSION").exists()


def test_a_renumbered_migration_is_refused(rig):
    live = next((rig.app / rig.mig).glob("015_*.sql"))
    live.write_text(live.read_text() + "\n-- a different migration with the same number\n")
    r = rig.deploy("--apply", "--force-drift")  # drift is allowed; the migration check has no bypass
    assert r.returncode != 0 and "changed or was renumbered" in out(r)
    assert rig.version() == rig.head - 1


def test_a_hand_edit_on_the_server_is_refused_and_with_force_it_is_backed_up(rig):
    cli = rig.app / "cadence" / "cli.py"
    original = cli.read_text()
    cli.write_text(original + "\n# edited on the server\n")
    r = rig.deploy("--apply")
    assert r.returncode != 0 and "cadence/cli.py" in out(r) and "outside a release" in out(r)
    assert cli.read_text().endswith("# edited on the server\n")
    assert rig.version() == rig.head - 1
    r = rig.deploy("--apply", "--force-drift")
    assert r.returncode == 0, out(r)
    assert "edited on the server" not in cli.read_text()
    prev = subprocess.run(["tar", "xzOf", str(rig.release() / "prev-code.tgz"), "cadence/cli.py"],
                          capture_output=True, text=True).stdout
    assert prev.endswith("# edited on the server\n")  # the hand edit is in the backup


def test_downloads_in_progress_are_refused_unless_forced(rig):
    conn = sqlite3.connect(rig.app / "data" / "cadence.db")
    conn.execute("INSERT INTO job(kind, target, state) VALUES ('fetch', 'x', 'running')")
    conn.commit(); conn.close()
    r = rig.deploy("--apply")
    assert r.returncode != 0 and "something is downloading" in out(r)
    (rig.fake / "ps").write_text("cadence-fetch-full3|ytdlp-fallback:local\n")
    r = rig.deploy()
    assert r.returncode != 0 and "container:cadence-fetch-full3" in out(r)
    r = rig.deploy("--apply", "--force-busy")
    assert r.returncode == 0, out(r)


def test_a_same_image_container_that_mounts_no_cadence_appdata_is_not_a_download(rig):
    (rig.fake / "containers").mkdir(exist_ok=True)
    (rig.fake / "containers" / "ytdlp-fallback").write_text(json.dumps({"running": True, "mounts": ["/mnt/user/Music_Staging"]}))
    (rig.fake / "containers" / "cadence-fetch-x").write_text(json.dumps({"running": True, "mounts": [str(rig.app)]}))
    (rig.fake / "ps").write_text("ytdlp-fallback|ytdlp-fallback:local\n")
    r = rig.deploy()
    assert r.returncode == 0 and "ignored container ytdlp-fallback" in out(r), out(r)
    (rig.fake / "ps").write_text("ytdlp-fallback|ytdlp-fallback:local\ncadence-fetch-x|ytdlp-fallback:local\n")
    r = rig.deploy()
    assert r.returncode != 0 and "container:cadence-fetch-x" in out(r) and "container:ytdlp-fallback" not in out(r)


def test_a_release_that_does_not_come_up_healthy_puts_everything_back(rig):
    (rig.fake / "unhealthy_when_version").write_text(rig.new)
    before = (rig.app / "cadence" / "cli.py").read_text()
    r = rig.deploy("--apply")
    assert r.returncode == 1, out(r)
    assert "ROLLED BACK" in out(r)
    assert rig.version() == rig.head - 1                                     # the ledger is the backup again
    assert (rig.app / "cadence" / "cli.py").read_text() == before            # the code is the old code
    assert not (rig.app / "cadence" / "NEW_FILE.py").exists()
    assert not (rig.app / rig.mig / rig.newest_name).exists()
    assert not (rig.app / "VERSION").exists()
    assert (rig.app / "scratch-script.py").exists()
    rel = rig.release()
    assert "status=failed-rolled-back" in (rel / "meta").read_text()
    failed = sqlite3.connect(rel / "ledger-before-restore.db")
    assert failed.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == rig.head  # the migrated one is kept
    assert not (rig.app / ".deploy" / "current-release").exists()
    assert rig.deploy().returncode == 0   # and the next try starts clean (drift check passes against the old baseline)


def test_rollback_puts_the_previous_code_back(rig):
    assert rig.deploy("--apply").returncode == 0
    r = rig.deploy("--rollback")
    assert r.returncode == 0, out(r)
    assert not (rig.app / "cadence" / "NEW_FILE.py").exists()
    assert not (rig.app / "VERSION").exists()
    assert rig.version() == rig.head          # code only: the (additive) migration stays
    assert "reads a newer ledger" in out(r)
    assert "status=rolled-back" in (rig.release() / "meta").read_text()
    assert rig.deploy("--rollback").returncode != 0  # nothing left to roll back


def test_rollback_with_db_restores_the_ledger_too(rig):
    assert rig.deploy("--apply").returncode == 0
    r = rig.deploy("--rollback", "--with-db")
    assert r.returncode == 0, out(r)
    assert rig.version() == rig.head - 1
    assert (rig.release() / "ledger-before-restore.db").exists()


def test_without_cadence_publish_the_ports_come_from_the_serve_container_on_apply_and_on_rollback(rig):
    del rig.env["CADENCE_PUBLISH"]
    r = rig.deploy("--apply")
    assert r.returncode == 0, out(r)
    r = rig.deploy("--rollback")   # a rollback stops serve, never removes it: the run script reads the ports off it
    assert r.returncode == 0, out(r)
    serve = json.loads((rig.fake / "containers" / "cadence-serve").read_text())
    assert serve["running"] and serve["ports"] == ["127.0.0.1:8765"]
    (rig.fake / "unhealthy_when_version").write_text(rig.new)
    r = rig.deploy("--apply")      # and so does the automatic rollback of a release that does not come up healthy
    assert r.returncode == 1 and "ROLLED BACK" in out(r), out(r)
    assert json.loads((rig.fake / "containers" / "cadence-serve").read_text())["running"]


def test_the_image_check_also_sees_the_web_dependencies(rig):
    (rig.app / ".pydeps-web").mkdir()
    (rig.app / ".pydeps-web" / "only_in_web_deps.py").write_text("")
    (rig.repo / "cadence" / "uses_web_deps.py").write_text("import only_in_web_deps  # noqa: F401\n")
    rig.git("add", "-A"); rig.git("commit", "-q", "-m", "web deps")
    rig.new = rig.git("rev-parse", "HEAD").stdout.strip()
    r = rig.deploy()
    assert r.returncode == 0 and "release imports" in out(r), out(r)


def test_the_newest_releases_are_kept_and_old_ones_pruned(rig):
    rig.env["CADENCE_DEPLOY_KEEP"] = "2"
    for i in range(4):
        (rig.repo / "cadence" / "NEW_FILE.py").write_text(f"# {i}\n")
        rig.git("commit", "-q", "-am", f"c{i}")
        rig.new = rig.git("rev-parse", "HEAD").stdout.strip()
        r = rig.deploy("--apply", baseline=(i == 0))
        assert r.returncode == 0, out(r)
        os.utime(rig.release(), None)
    assert len(list((rig.app / ".deploy" / "releases").iterdir())) == 2


def test_no_deploy_script_pipes_into_grep_q_under_pipefail():
    """`printf ... | grep -q` fails now and then under pipefail: grep exits at the first match, printf dies of SIGPIPE, and
    the pipeline reports "not found". apply-release.sh once held a release for a migration that was already applied."""
    for script in (ROOT / "deploy" / "cadence").glob("*.sh"):
        text = script.read_text()
        if "pipefail" in text:
            bad = [ln.strip() for ln in text.splitlines() if not ln.lstrip().startswith("#") and re.search(r"\|\s*grep\s+-\w*q", ln)]
            assert not bad, f"{script.name}: {bad}"
