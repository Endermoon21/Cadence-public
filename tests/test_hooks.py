"""Media-server rescans after placing: what each hook sends, that a failure never stops the others, no secrets out."""
import hashlib
import json

import requests

from cadence import cli, hooks
from cadence.ledger import db


class Resp:
    def __init__(self, code=200, body=None):
        self.status_code, self._body = code, body

    def json(self):
        if self._body is None:
            raise ValueError
        return self._body


class FakeHttp:
    def __init__(self, answers=None):
        self.calls, self.answers = [], answers or {}

    def _answer(self, url):
        for part, a in self.answers.items():
            if part in url:
                if isinstance(a, Exception):
                    raise a
                return a
        return Resp(200, {"subsonic-response": {"status": "ok"}})

    def post(self, url, **kw):
        self.calls.append(("POST", url, kw))
        return self._answer(url)

    def get(self, url, **kw):
        self.calls.append(("GET", url, kw))
        return self._answer(url)


ENV = {"CADENCE_MA_URL": "http://ma:8095", "CADENCE_MA_TOKEN": "ma-secret",
       "CADENCE_JELLYFIN_URL": "http://jf:8096/", "CADENCE_JELLYFIN_TOKEN": "jf-secret",
       "CADENCE_JELLYFIN_ROOT": "/data/music",
       "CADENCE_NAVIDROME_URL": "http://nd:4533", "CADENCE_NAVIDROME_USER": "me",
       "CADENCE_NAVIDROME_PASSWORD": "nd-secret", "CADENCE_HA_WEBHOOK": "http://ha:8123/api/webhook/x"}


def conn():
    c = db.connect(":memory:")
    db.migrate(c)
    return c


def test_each_hook_sends_what_its_server_expects():
    found, err = hooks.from_env(ENV)
    assert err is None and [h.name for h in found] == ["music-assistant", "jellyfin", "navidrome", "home-assistant"]
    http, c = FakeHttp(), conn()
    res = hooks.announce(c, ["Will Paquin/Hi"], found, http=http, out=lambda m: None)
    assert all(v.startswith("ok") for v in res.values())
    ma, jf, nd, ha = http.calls
    assert ma[1] == "http://ma:8095/api" and ma[2]["json"]["command"] == "music/sync"
    assert ma[2]["headers"]["Authorization"] == "Bearer ma-secret"
    assert jf[1] == "http://jf:8096/Library/Media/Updated"
    assert jf[2]["json"] == {"Updates": [{"Path": "/data/music/Will Paquin/Hi", "UpdateType": "Created"}]}
    p = nd[2]["params"]
    assert nd[1] == "http://nd:4533/rest/startScan" and "nd-secret" not in json.dumps(p)
    assert p["t"] == hashlib.md5(("nd-secret" + p["s"]).encode()).hexdigest()
    assert ha[2]["json"] == {"event": "cadence_placed", "albums": ["Will Paquin/Hi"]}


def test_a_failing_hook_is_logged_and_the_rest_still_run():
    found, _ = hooks.from_env(ENV)
    http = FakeHttp({"ma:8095": requests.ConnectionError("x ma-secret"), "jf:8096": Resp(401),
                     "nd:4533": Resp(200, {"subsonic-response": {"status": "failed", "error": {"message": "nope"}}})})
    c = conn()
    res = hooks.announce(c, ["A/B"], found, http=http, out=lambda m: None)
    assert res["music-assistant"] == "failed: unreachable (ConnectionError)"
    assert res["jellyfin"] == "failed: Jellyfin answered HTTP 401"
    assert res["navidrome"] == "failed: Navidrome refused the scan: nope" and res["home-assistant"].startswith("ok")
    events = [tuple(r) for r in c.execute("SELECT kind, subject, message, data_json FROM event_log")]
    assert [e[0] for e in events].count("hook.failed") == 3
    assert not any("secret" in str(e) for e in events)


def test_half_set_groups_are_named_and_nothing_runs_without_dirs():
    found, err = hooks.from_env({"CADENCE_MA_URL": "http://ma", "CADENCE_NAVIDROME_URL": "http://nd"})
    assert found == [] and "CADENCE_MA_TOKEN" in err and "CADENCE_NAVIDROME_USER" in err
    assert hooks.announce(conn(), [], found) == {}


def test_cli_hooks_lists_and_sends(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CADENCE_DB", str(tmp_path / "c.db"))
    for k in ENV:
        monkeypatch.delenv(k, raising=False)
    assert cli.main(["hooks"]) == 0 and "none configured" in capsys.readouterr().out
    monkeypatch.setenv("CADENCE_HA_WEBHOOK", "http://ha/api/webhook/x")
    sent = []
    monkeypatch.setattr(hooks.HomeAssistant, "send", lambda self, http, dirs: sent.append(dirs) or "webhook sent")
    assert cli.main(["hooks", "--send", "Will Paquin/Hi/"]) == 0
    assert sent == [["Will Paquin/Hi"]] and "ok: webhook sent" in capsys.readouterr().out

