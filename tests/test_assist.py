"""The local-model link assistant: it only suggests, its answers are checked, and only `accept` changes the ledger."""
import json

import pytest

from cadence import cli
from cadence.assist import links
from cadence.assist.llm import LLMError, LocalLLM, from_env
from cadence.catalog.link import link_files
from cadence.ledger import db
from tests.test_link_review import add_file, add_rec, mem


class FakeLLM:
    model = "fake-4b"

    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    def json(self, system, user):
        self.prompts.append(json.loads(user))
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a(self.prompts[-1]) if callable(a) else a


def tie(conn=None):
    """One untagged-album file tied between the album cut and the single of the same song (same title, 1 s apart)."""
    conn = conn or mem()
    album = add_rec(conn, "Heart", 199, album="The Album")
    single = add_rec(conn, "Heart", 201, album="Heart - Single")
    add_file(conn, "Will/The Album/03 - Heart.flac", "Heart", 200, tag_track="3")
    link_files(conn)
    assert conn.execute("SELECT COUNT(*) FROM link_review").fetchone()[0] == 1
    return conn, album, single


def file_row(conn):
    return conn.execute("SELECT recording_id, match FROM file").fetchone()


def test_a_suggestion_changes_nothing_until_it_is_accepted():
    conn, album, single = tie()
    llm = FakeLLM({"recording_id": album, "confidence": 0.9, "reason": "track 3 of The Album"})
    assert links.suggest(conn, llm)["suggested"] == 1
    [p] = llm.prompts
    assert p["file"]["path"].startswith("Will/The Album/") and {c["id"] for c in p["candidates"]} == {album, single}
    assert any("The Album" in on for c in p["candidates"] for on in c["on"])
    assert tuple(file_row(conn)) == (None, "unmatched")  # still unlinked
    [s] = links.pending(conn)
    assert (s["recording_id"], s["confidence"], s["model"]) == (album, 0.9, "fake-4b")
    links.accept(conn, s["id"])
    assert tuple(file_row(conn)) == (album, "manual")
    assert conn.execute("SELECT COUNT(*) FROM link_review").fetchone()[0] == 0
    link_files(conn, rematch=True)  # link never undoes a manual link
    assert tuple(file_row(conn)) == (album, "manual")
    with pytest.raises(links.NotApplicable):
        links.accept(conn, s["id"])


@pytest.mark.parametrize("answer, why", [
    ({"recording_id": 999, "reason": "made up"}, "not one of the candidates"),
    ({"recording_id": "x", "reason": "junk"}, "not one of the candidates"),
])
def test_an_answer_outside_the_candidates_is_dropped(answer, why):
    conn, album, single = tie()
    assert links.suggest(conn, FakeLLM(answer))["rejected"] == 1 and links.pending(conn) == []
    [ev] = conn.execute("SELECT * FROM event_log WHERE kind = 'assist.rejected'").fetchall()
    assert why in ev["message"]


def test_a_pick_that_contradicts_the_files_isrc_or_length_is_dropped():
    conn, album, single = tie()
    conn.execute("UPDATE recording SET isrc = 'GBAAA0000001' WHERE id = ?", (single,))
    conn.execute("UPDATE file SET tag_isrc = 'US-XXX-00-00001'")
    conn.commit()
    assert links.suggest(conn, FakeLLM({"recording_id": single, "reason": "the single"}))["rejected"] == 1
    assert links.check({"tag_isrc": None, "duration_s": 200}, {"length_s": 260}) == "length differs by more than 3 s"


def test_none_of_them_is_kept_but_cannot_be_accepted():
    conn, *_ = tie()
    assert links.suggest(conn, FakeLLM({"recording_id": None, "reason": "a live take"}))["none"] == 1
    [s] = links.pending(conn)
    with pytest.raises(links.NotApplicable, match="none of the candidates"):
        links.accept(conn, s["id"])
    links.dismiss(conn, s["id"])
    assert links.pending(conn) == []


def test_a_model_error_is_counted_and_the_file_is_asked_again_next_time():
    conn, album, _ = tie()
    assert links.suggest(conn, FakeLLM(LLMError("model endpoint unreachable")))["errors"] == 1
    assert links.suggest(conn, FakeLLM({"recording_id": album, "reason": "ok"}))["suggested"] == 1
    assert links.suggest(conn, FakeLLM())["asked"] == 0  # a pending suggestion is not asked about again


def test_a_suggestion_goes_stale_when_the_review_changed():
    conn, album, _ = tie()
    links.suggest(conn, FakeLLM({"recording_id": album, "reason": "ok"}))
    conn.execute("DELETE FROM link_review")
    conn.commit()
    [s] = links.pending(conn)
    with pytest.raises(links.NotApplicable, match="stale"):
        links.accept(conn, s["id"])
    assert tuple(file_row(conn)) == (None, "unmatched")


class FakeHttp:
    def __init__(self, status=200, content='{"recording_id": 1}'):
        self.status, self.content, self.calls = status, content, []

    def post(self, url, **kw):
        self.calls.append((url, kw))
        content = self.content
        return type("R", (), {"status_code": self.status,
                              "json": lambda s: {"choices": [{"message": {"content": content}}]}})()


def test_the_client_speaks_openai_compatible_json_mode():
    http = FakeHttp(content='<think>hmm</think> {"recording_id": 7, "reason": "x"}')
    out = LocalLLM("http://unraid:11434/v1/", "qwen3.5:4b", http=http).json("sys", "user")
    assert out == {"recording_id": 7, "reason": "x"}
    [(url, kw)] = http.calls
    assert url == "http://unraid:11434/v1/chat/completions" and kw["json"]["response_format"] == {"type": "json_object"}
    assert kw["json"]["temperature"] == 0 and kw["headers"] == {}
    assert kw["json"]["reasoning_effort"] == "none"  # thinking off by default
    with pytest.raises(LLMError, match="HTTP 500"):
        LocalLLM("http://x/v1", "m", "secret-key", http=FakeHttp(500)).json("s", "u")
    with pytest.raises(LLMError, match="not a JSON object"):
        LocalLLM("http://x/v1", "m", http=FakeHttp(content="sorry, I can't")).json("s", "u")


def test_from_env_is_off_unless_both_are_set():
    assert from_env({})[0] is None and from_env({"CADENCE_LLM_URL": "http://x/v1"})[1].startswith("set both")
    llm, err = from_env({"CADENCE_LLM_URL": "http://x/v1", "CADENCE_LLM_MODEL": "gemma4:e4b"})
    assert err is None and llm.model == "gemma4:e4b"
    http = FakeHttp()
    llm, _ = from_env({"CADENCE_LLM_URL": "http://x/v1", "CADENCE_LLM_MODEL": "m", "CADENCE_LLM_THINK": "1"})
    llm.http = http
    llm.json("s", "u")
    assert "reasoning_effort" not in http.calls[0][1]["json"]


def test_an_endpoint_that_refuses_reasoning_effort_is_asked_again_without_it():
    class Picky(FakeHttp):
        def post(self, url, **kw):
            self.calls.append((url, kw))
            ok = "reasoning_effort" not in kw["json"]
            return type("R", (), {"status_code": 200 if ok else 400,
                                  "json": lambda s: {"choices": [{"message": {"content": '{"a": 1}'}}]}})()
    http = Picky()
    llm = LocalLLM("http://x/v1", "m", http=http)
    assert llm.json("s", "u") == {"a": 1} and len(http.calls) == 2
    assert llm.json("s", "u") == {"a": 1} and len(http.calls) == 3  # remembered: no second refusal
    with pytest.raises(LLMError, match="HTTP 400"):  # a real 400 without the field still fails
        LocalLLM("http://x/v1", "m", http=FakeHttp(400)).json("s", "u")


def test_cli_assist_round_trip(tmp_path, monkeypatch, capsys):
    path = tmp_path / "c.db"
    conn = db.connect(path)
    db.migrate(conn)
    conn.execute("INSERT INTO artist(name, norm_name) VALUES ('Will', 'will')")
    conn.commit()
    _, album, _ = tie(conn)
    conn.close()
    monkeypatch.setenv("CADENCE_DB", str(path))
    monkeypatch.delenv("CADENCE_LLM_URL", raising=False)
    assert cli.main(["assist", "links"]) == 2 and "CADENCE_LLM_URL" in capsys.readouterr().err
    monkeypatch.setenv("CADENCE_LLM_URL", "http://x/v1")
    monkeypatch.setenv("CADENCE_LLM_MODEL", "fake")
    fake = FakeLLM({"recording_id": album, "confidence": 0.8, "reason": "track 3"})
    monkeypatch.setattr("cadence.assist.llm.from_env", lambda env=None: (fake, None))
    assert cli.main(["assist", "links"]) == 0 and "1 suggestion(s)" in capsys.readouterr().out
    assert cli.main(["assist", "list"]) == 0 and "track 3" in capsys.readouterr().out
    assert cli.main(["assist", "accept", "1"]) == 0 and "linked Will/The Album/03 - Heart.flac" in capsys.readouterr().out
