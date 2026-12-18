"""deploy/install.sh (the new-server bootstrap), run for real under bash against a fake `docker` that records its calls
and says every container is healthy; plus checks of compose.yaml, the Dockerfile and the scheduler script. No Docker
daemon and no network are needed."""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(not shutil.which("bash"), reason="needs bash")

FAKE_DOCKER = """#!/bin/sh
echo "$*" >> "$FAKE_DOCKER_LOG"
case "$1 $2" in
  "compose version"|"info "*|"inspect -f") ;;
esac
case "$1" in
  info) exit 0 ;;
  inspect) echo healthy; exit 0 ;;
  compose)
    case "$2" in
      version) echo "Docker Compose version v2.0.0"; exit 0 ;;
      ps) echo "cid-$4"; exit 0 ;;
    esac ;;
esac
exit 0
"""


@pytest.fixture
def box(tmp_path):
    """A copy of the repo's deploy bits in tmp_path/repo, a fake docker on PATH, and a runner for install.sh."""
    repo = tmp_path / "repo"
    (repo / "deploy").mkdir(parents=True)
    shutil.copy(ROOT / "deploy" / "install.sh", repo / "deploy" / "install.sh")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    fake = bin_ / "docker"
    fake.write_text(FAKE_DOCKER)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "docker.log"
    log.write_text("")
    (tmp_path / "music").mkdir()

    class Box:
        pass

    b = Box()
    b.repo, b.log, b.tmp, b.music = repo, log, tmp_path, tmp_path / "music"
    b.root = tmp_path / "root"
    b.env = repo / ".env"

    def run(*args, env=None, check=True):
        e = {k: v for k, v in os.environ.items() if k not in ("WIREGUARD_PRIVATE_KEY", "WIREGUARD_ADDRESSES",
                                                              "SLSKD_SLSK_USERNAME", "SLSKD_SLSK_PASSWORD")}
        e.update({"PATH": f"{bin_}:{os.environ['PATH']}", "FAKE_DOCKER_LOG": str(log), "HOME": str(tmp_path)})
        e.update(env or {})
        r = subprocess.run(["bash", str(repo / "deploy" / "install.sh"), "--root", str(b.root), "--library",
                            str(b.music), *args], capture_output=True, text=True, env=e)
        if check:
            assert r.returncode == 0, r.stderr + r.stdout
        return r

    b.run = run
    b.envvars = lambda: dict(l.split("=", 1) for l in b.env.read_text().splitlines()
                             if "=" in l and not l.startswith("#"))
    return b


def test_first_run_creates_private_env_folders_and_starts(box):
    r = box.run()
    assert stat.S_IMODE(box.env.stat().st_mode) == 0o600
    v = box.envvars()
    assert len(v["CADENCE_API_KEY"]) >= 24          # `cadence serve` refuses a shorter key
    assert v["CADENCE_ROOT"] == str(box.root.resolve())
    assert v["CADENCE_BIND"] == "127.0.0.1"          # nothing is exposed unless asked
    assert v["CADENCE_PUBLIC_URL"] == "http://127.0.0.1:8765"
    for d in ("data", "secrets", "staging", "trash", "podcasts", "music-dsd", "slskd/downloads"):
        assert (box.root / d).is_dir(), d
    assert stat.S_IMODE((box.root / "secrets").stat().st_mode) == 0o700
    calls = box.log.read_text().splitlines()
    order = [next(i for i, c in enumerate(calls) if needle in c) for needle in
             ("compose build", "python -m cadence init", "compose up -d")]
    assert order == sorted(order), calls               # build, then migrate the ledger, then start
    assert "Cadence is running" in r.stdout and "8484" in r.stdout


def test_second_run_keeps_env_and_secrets(box):
    box.run()
    before = box.env.read_text()
    (box.root / "secrets" / "token.json").write_text("{}")
    box.run()
    assert box.env.read_text() == before
    assert (box.root / "secrets" / "token.json").read_text() == "{}"


def test_bind_lan_tailscale_and_bad_values(box):
    box.run("--bind", "lan")
    assert box.envvars()["CADENCE_BIND"] == "0.0.0.0"
    box.run("--bind", "10.1.2.3")
    v = box.envvars()
    assert v["CADENCE_BIND"] == "10.1.2.3" and v["CADENCE_PUBLIC_URL"] == "http://10.1.2.3:8765"
    r = box.run("--bind", "the-internet", check=False)
    assert r.returncode != 0 and "--bind takes" in r.stderr


def test_tidal_token_is_copied_private(box):
    tok = box.tmp / "t.json"
    tok.write_text('{"x": 1}')
    r = box.run("--tidal-token", str(tok))
    dst = box.root / "secrets" / "token.json"
    assert dst.read_text() == '{"x": 1}' and stat.S_IMODE(dst.stat().st_mode) == 0o600
    assert "no Tidal session yet" not in r.stderr


def test_missing_token_warns(box):
    assert "no Tidal session yet" in box.run().stderr


def test_ledger_restore_never_overwrites(box):
    old = box.tmp / "old.db"
    old.write_bytes(b"SQLite format 3\0old")
    box.run("--ledger", str(old))
    assert (box.root / "data" / "cadence.db").read_bytes() == old.read_bytes()
    r = box.run("--ledger", str(old), check=False)
    assert r.returncode != 0 and "never overwritten" in r.stderr


def test_missing_custom_library_is_an_error(box):
    r = box.run("--library", str(box.tmp / "nope"), check=False)
    assert r.returncode != 0 and "does not exist" in r.stderr


def test_soulseek_waits_for_vpn_details_then_starts(box):
    r = box.run("--with-soulseek", "--no-start")
    v = box.envvars()
    assert v["CADENCE_FALLBACKS"] == "soulseek" and v["CADENCE_SLSKD_URL"] == "http://gluetun:5030"
    assert len(v["CADENCE_SLSKD_API_KEY"]) >= 16 and len(v["CADENCE_GLUETUN_API_KEY"]) >= 16
    assert "COMPOSE_PROFILES" not in v and "not started" in r.stderr
    s = box.root / "secrets"
    for f in ("gluetun.env", "slskd.env", "gluetun-api.key", "gluetun-auth.toml"):
        assert stat.S_IMODE((s / f).stat().st_mode) == 0o600, f
    assert v["CADENCE_GLUETUN_API_KEY"] in (s / "gluetun-auth.toml").read_text()
    assert f";{v['CADENCE_SLSKD_API_KEY']}" in (s / "slskd.env").read_text()

    box.run("--with-soulseek", "--no-start", env={"WIREGUARD_PRIVATE_KEY": "k", "WIREGUARD_ADDRESSES": "10.0.0.2/32",
                                                  "SLSKD_SLSK_USERNAME": "u", "SLSKD_SLSK_PASSWORD": "p$w\\d"})
    assert box.envvars()["COMPOSE_PROFILES"] == "soulseek"
    assert "SLSKD_SLSK_PASSWORD=p$$w\\d" in (s / "slskd.env").read_text()   # compose reads `$$` as a literal `$`
    assert "WIREGUARD_PRIVATE_KEY=k" in (s / "gluetun.env").read_text()


def test_no_build_skips_the_build(box):
    box.run("--no-build")
    assert "compose build" not in box.log.read_text()


# ---- the files it uses ----------------------------------------------------------------------------------------------

def test_scripts_parse():
    for sh, script in (("bash", "deploy/install.sh"), ("sh", "deploy/docker/scheduler.sh")):
        r = subprocess.run([sh, "-n", str(ROOT / script)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr


@pytest.mark.skipif(subprocess.run(["docker", "compose", "version"], capture_output=True).returncode != 0
                    if shutil.which("docker") else True, reason="needs the docker compose plugin")
def test_compose_file_is_valid_with_and_without_soulseek(tmp_path):
    shutil.copy(ROOT / "compose.yaml", tmp_path / "compose.yaml")
    (tmp_path / ".env").write_text(f"CADENCE_ROOT={tmp_path}/root\n")
    (tmp_path / "root" / "secrets").mkdir(parents=True)
    for f in ("gluetun.env", "slskd.env"):   # compose reads these only when the soulseek profile is on
        (tmp_path / "root" / "secrets" / f).write_text("X=1\n")
    for profiles in ("", "soulseek"):
        r = subprocess.run(["docker", "compose", "config", "--format", "json"], cwd=tmp_path, capture_output=True,
                           text=True, env={**os.environ, "COMPOSE_PROFILES": profiles})
        assert r.returncode == 0, r.stderr
        import json
        services = json.loads(r.stdout)["services"]
        assert {"serve", "web", "jobs"} <= set(services)
        assert ("slskd" in services) == bool(profiles)
        web = services["web"]
        lib = next(v for v in web["volumes"] if v["target"] == "/library")
        assert lib["read_only"] is True                      # the web UI only reads the library
        # nothing is published beyond the loopback address unless .env says so
        for name in ("serve", "web"):
            assert all(p["host_ip"] == "127.0.0.1" for p in services[name]["ports"])


def test_dockerfile_ships_the_scheduler_and_the_package_data():
    text = (ROOT / "Dockerfile").read_text()
    assert "deploy/docker/scheduler.sh" in text and "ffmpeg" in text
    assert (ROOT / "deploy" / "docker" / "scheduler.sh").exists()
    ignore = (ROOT / ".dockerignore").read_text().split()
    assert "cadence" not in ignore and "pyproject.toml" not in ignore and ".env" in ignore
