"""Routine backups (keep the newest, remove only our own) and the health check's alerts (once per change)."""
from datetime import datetime, timedelta, timezone

import requests

from cadence import cli, ops
from cadence.ledger import db

T0 = datetime(2026, 11, 3, 12, 0, tzinfo=timezone.utc)


def ledger(tmp_path):
    conn = db.connect(tmp_path / "c.db")
    db.migrate(conn)
    conn.execute("INSERT INTO artist(name, norm_name) VALUES ('A', 'a')")
    conn.commit()
    return conn


def test_backup_keeps_the_newest_and_never_touches_other_files(tmp_path):
    conn = ledger(tmp_path)
    folder = tmp_path / "backups"
    folder.mkdir()
    (folder / "cadence.db.bak-pre-deploy").write_text("the owner's")
    (folder / "cadence-notes.db").write_text("also not ours")
    made = [ops.backup(conn, folder, keep=2, now=T0 + timedelta(days=i))["path"].name for i in range(4)]
    left = sorted(p.name for p in folder.iterdir())
    assert left == sorted([made[2], made[3], "cadence.db.bak-pre-deploy", "cadence-notes.db"])
    b = db.connect(folder / made[3])
    assert b.execute("SELECT name FROM artist").fetchone()[0] == "A"
    assert db.get_setting(conn, ops.LAST_BACKUP) == (T0 + timedelta(days=3)).isoformat(timespec="seconds")


class Notes:
    def __init__(self):
        self.sent = []

    def send(self, title, message, actions=(), tags=(), priority=None):
        self.sent.append((title, message))


class Http:
    def __init__(self, fail=False):
        self.fail = fail

    def get(self, url, **kw):
        if self.fail:
            raise requests.ConnectionError("down")
        return type("R", (), {"status_code": 200})()


def test_health_alerts_once_per_change_and_says_when_it_is_clear(tmp_path):
    conn = ledger(tmp_path)
    n = Notes()
    res = ops.check(conn, url="http://serve:8765", http=Http(fail=True), now=T0)
    assert any("not answering" in p for p in res["problems"]) and any("never been backed up" in p for p in
                                                                     res["problems"])
    assert ops.report(conn, res, n) == "Cadence needs a look"
    assert ops.report(conn, ops.check(conn, url="http://serve:8765", http=Http(fail=True), now=T0), n) is None
    ops.backup(conn, tmp_path / "b", now=T0)
    db.log_event(conn, "hook.failed", "jellyfin", "jellyfin not told about 1 album(s): HTTP 401")
    conn.commit()
    res = ops.check(conn, url="http://serve:8765", http=Http(), now=T0 + timedelta(hours=1))
    assert res["problems"] == ["1 new hook.failed event(s), e.g. jellyfin not told about 1 album(s): HTTP 401"]
    assert ops.report(conn, res, n) == "Cadence needs a look"
    res = ops.check(conn, url="http://serve:8765", http=Http(), now=T0 + timedelta(hours=2))
    assert res["problems"] == []  # the failure was reported; only newer ones count
    assert ops.report(conn, res, n) == "Cadence is healthy again"
    assert ops.report(conn, ops.check(conn, url="http://serve:8765", http=Http(), now=T0), n) is None
    assert len(n.sent) == 3
    late = ops.check(conn, url="http://serve:8765", http=Http(), now=T0 + timedelta(days=3))
    assert late["problems"] == ["no ledger backup since 2026-11-03 12:00 UTC"]


def test_cli_backup_and_health(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CADENCE_DB", str(tmp_path / "c.db"))
    for v in ("CADENCE_BACKUP_DIR", "CADENCE_HEALTH_URL", "CADENCE_LIBRARY", "CADENCE_NTFY_URL", "CADENCE_NTFY_TOPIC"):
        monkeypatch.delenv(v, raising=False)
    assert cli.main(["health"]) == 1 and "never been backed up" in capsys.readouterr().out
    assert cli.main(["backup"]) == 0 and len(list((tmp_path / "backups").glob("cadence-*.db"))) == 1
    capsys.readouterr()
    assert cli.main(["health"]) == 0
    assert cli.main(["health", "--record-failure", "watch:1"]) == 1
    assert "schedule.failed" in capsys.readouterr().out
    assert cli.main(["health", "--send"]) == 2  # no ntfy configured


class FakeFallback:
    def __init__(self, name, problem=None, disabled=None, ip=None):
        self.name, self._problem, self.disabled, self.public_ip = name, problem, disabled, ip

    def check(self):
        return self._problem


def test_cli_fallbacks_reports_each_preflight(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CADENCE_DB", str(tmp_path / "c.db"))
    monkeypatch.delenv("CADENCE_FALLBACKS", raising=False)
    assert cli.main(["fallbacks"]) == 0 and "none configured" in capsys.readouterr().out
    monkeypatch.setattr(cli, "fallbacks_from_env", lambda names: (
        [FakeFallback("soulseek", ip="185.1.2.3"), FakeFallback("orpheus")], None))
    assert cli.main(["fallbacks", "soulseek", "orpheus"]) == 0
    out = capsys.readouterr().out
    assert "public IP 185.1.2.3" in out and "all ready" in out
    monkeypatch.setattr(cli, "fallbacks_from_env", lambda names: (
        [FakeFallback("soulseek", disabled="VPN is down"), FakeFallback("orpheus", problem="no orpheus.py")], None))
    assert cli.main(["fallbacks", "soulseek", "orpheus"]) == 1
    out = capsys.readouterr().out
    assert "off: VPN is down" in out and "NOT READY: no orpheus.py" in out
    monkeypatch.setattr(cli, "fallbacks_from_env", lambda names: ([], "fallback soulseek needs CADENCE_SLSKD_URL"))
    assert cli.main(["fallbacks", "soulseek"]) == 2
