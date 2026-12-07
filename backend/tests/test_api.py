import re
import uuid

from fastapi.testclient import TestClient

from app.settings import Settings
from app.web import create_app
from conftest import H

DE_EVENTS = [
    {"type": "start"},
    {"type": "choose", "optionId": "run"},
    {"type": "chooseMany", "optionIds": ["reliability", "dq-checks", "incidents"]},
    {"type": "choose", "optionId": "technical"},
    {"type": "choose", "optionId": "dq"},
    {"type": "choose", "optionId": "incident-reports"},
]

GOAL_KEYS = {"id", "description", "category", "measure", "startDate", "dueDate", "status", "initiatives", "source", "savedAt"}


def goal(**over):
    body = {
        "description": "Develop a calmer on-call routine",
        "category": "Skills Development",
        "measure": "",
        "startDate": "2027-01-01",
        "dueDate": "2027-12-31",
        "status": "Not Started",
        "initiatives": ["Be Best in Class Operators", "Invest in our People and Culture"],
        "source": "self",
        "position": 0,
    }
    body.update(over)
    return body


def test_health(client):
    assert client.get("/api/health").json() == {"status": "ok", "coach": "scripted_stub"}


def test_personas(client):
    body = client.get("/api/personas").json()
    assert body["defaultPersonaId"] == "noor"
    noor, ken, imani, leandro, tamsin, rafael = body["personas"]
    assert [p["id"] for p in body["personas"]] == ["noor", "ken", "imani", "leandro", "tamsin", "rafael"]
    assert [p["hasTeam"] for p in body["personas"]] == [False, True, False, True, False, True]
    assert ken["careerStageLabel"] == leandro["careerStageLabel"] == rafael["careerStageLabel"] == "Leadership stage"
    assert noor["roleTitle"] == "Data Engineer" and noor["careerStageLabel"] == "Professional stage"
    assert noor["roleFamily"] == "data-engineering" and noor["careerStageName"] == "Professional"
    assert (imani["roleFamily"], tamsin["roleFamily"]) == ("people-hr", "commercial-sales")
    # The two new families are labelled illustrative on the role card (illustrativeNote is what it shows).
    for p in (imani, leandro, tamsin, rafael):
        assert p["illustrativeNote"].startswith("Illustrative role content: not Talent-approved."), p["id"]
    assert noor["illustrativeNote"] is None
    # The role card shows the step (it's the HR profile); the stage fields never carry it.
    assert noor["careerStep"] == "P2" and imani["careerStep"] == "P2"
    for p in body["personas"]:
        for key in ("careerStage", "careerStageName", "careerStageLabel"):
            assert not re.search(r"\b(C|P|AP|L|SL)\d\b|\bEL\b", p[key]), p[key]


def test_identity_is_required(client):
    assert client.get("/api/drafts").status_code == 401
    assert client.get("/api/drafts", headers=H("someone")).status_code == 401


def test_draft_round_trip(client):
    assert client.get("/api/drafts", headers=H("noor")).json() == {"drafts": []}
    a, b = str(uuid.uuid4()), str(uuid.uuid4())
    r = client.put(f"/api/drafts/{b}", json=goal(position=1, description="Second"), headers=H("noor"))
    assert r.status_code == 200
    saved = client.put(f"/api/drafts/{a}", json=goal(), headers=H("noor")).json()
    assert set(saved) == GOAL_KEYS and saved["savedAt"].endswith("Z")
    drafts = client.get("/api/drafts", headers=H("noor")).json()["drafts"]
    assert [d["id"] for d in drafts] == [a, b]
    # Initiative order is the person's, so an unchanged goal never reads as edited.
    assert drafts[0]["initiatives"] == ["Be Best in Class Operators", "Invest in our People and Culture"]
    # Empty dates round-trip as empty.
    client.put(f"/api/drafts/{a}", json=goal(startDate="", dueDate=""), headers=H("noor"))
    assert client.get("/api/drafts", headers=H("noor")).json()["drafts"][0]["dueDate"] == ""


def test_server_rejects_what_the_ui_blocks(client):
    did = str(uuid.uuid4())
    r = client.put(f"/api/drafts/{did}", json=goal(description="x" * 503), headers=H("noor"))
    assert r.status_code == 422
    assert r.json()["detail"] == "Shorten the Goal Description by 3 characters. Career Runway accepts up to 500."
    r = client.put(f"/api/drafts/{did}", json=goal(description=" "), headers=H("noor"))
    assert r.json()["detail"] == "Add a Goal Description to save this draft."
    assert client.put(f"/api/drafts/{did}", json=goal(category="Skills"), headers=H("noor")).status_code == 422
    assert client.put(f"/api/drafts/{did}", json=goal(initiatives=["Fly"]), headers=H("noor")).status_code == 422
    assert client.put("/api/drafts/not-a-uuid", json=goal(), headers=H("noor")).status_code == 422


def test_five_goals_at_most_and_people_are_isolated(client):
    ids = [str(uuid.uuid4()) for _ in range(6)]
    for i, did in enumerate(ids[:5]):
        assert client.put(f"/api/drafts/{did}", json=goal(position=i), headers=H("noor")).status_code == 200
    r = client.put(f"/api/drafts/{ids[5]}", json=goal(position=5), headers=H("noor"))
    assert r.status_code == 409 and r.json()["detail"] == "You can have up to 5 goals."
    assert client.put(f"/api/drafts/{ids[0]}", json=goal(), headers=H("imani")).status_code == 404
    assert client.get("/api/drafts", headers=H("imani")).json() == {"drafts": []}
    assert client.delete(f"/api/drafts/{ids[0]}", headers=H("imani")).status_code == 204
    assert len(client.get("/api/drafts", headers=H("noor")).json()["drafts"]) == 5
    assert client.delete(f"/api/drafts/{ids[0]}", headers=H("noor")).status_code == 204
    assert client.delete(f"/api/drafts/{ids[0]}", headers=H("noor")).status_code == 204
    assert len(client.get("/api/drafts", headers=H("noor")).json()["drafts"]) == 4


def _session(client, pid="noor"):
    r = client.post("/api/coach/sessions", headers=H(pid))
    assert r.status_code == 201
    return r.json()["session"]


def test_coach_over_http(client):
    s = _session(client)
    assert s["step"] == "intro" and s["transcript"] == [] and "answers" not in s
    for e in DE_EVENTS:
        r = client.post(f"/api/coach/sessions/{s['id']}/events", json={"event": e}, headers=H("noor"))
        assert r.status_code == 200 and r.json()["changed"] is True
    body = r.json()["session"]
    assert body["step"] == "draft" and "answers" not in body
    p = body["proposal"]
    assert p["description"].startswith("Develop hands-on depth in data quality and observability")
    assert p["generatedBy"] == "scripted_stub"
    assert set(p) == {"description", "measure", "category", "initiatives", "startDate", "dueDate", "status", "sizingNote", "smart", "provenance", "variant", "variantCount", "generatedBy", "draftId"}  # draftId: minted per proposal, echoed back on save (audit log)
    assert re.fullmatch(r"[0-9a-f]{32}", p["draftId"])
    assert all("score" not in o for o in p["smart"])
    # Invalid event: unchanged, no error.
    r = client.post(f"/api/coach/sessions/{s['id']}/events", json={"event": {"type": "choose", "optionId": "x"}}, headers=H("noor"))
    assert r.json()["changed"] is False and r.json()["session"] == body
    # Malformed event.
    r = client.post(f"/api/coach/sessions/{s['id']}/events", json={"event": {"type": "dance"}}, headers=H("noor"))
    assert r.status_code == 422
    # Another person can't read or drive this session.
    r = client.post(f"/api/coach/sessions/{s['id']}/events", json={"event": {"type": "regenerate"}}, headers=H("imani"))
    assert r.status_code == 404
    r = client.post(f"/api/coach/sessions/{s['id']}/events", json={"event": {"type": "regenerate"}}, headers=H("noor"))
    assert r.json()["session"]["proposal"]["variant"] == 1


def test_prompts_carry_the_free_text_limit(client):
    s = _session(client, "imani")
    for e in [{"type": "start"}, {"type": "choose", "optionId": "project"}]:
        r = client.post(f"/api/coach/sessions/{s['id']}/events", json={"event": e, "pace": "reduced"}, headers=H("imani"))
    prompt = r.json()["session"]["prompt"]
    assert prompt["allowText"] is True and prompt["textMax"] == 90


def test_reset_clears_drafts_and_sessions(client):
    client.put(f"/api/drafts/{uuid.uuid4()}", json=goal(), headers=H("noor"))
    client.put(f"/api/drafts/{uuid.uuid4()}", json=goal(), headers=H("imani"))
    s = _session(client)
    # Needs the identity header, so a plain cross-site form post (no preflight) can't trigger it.
    assert client.post("/api/demo/reset").status_code == 401
    assert client.post("/api/demo/reset", headers=H("imani")).status_code == 204
    for pid in ("noor", "imani"):
        assert client.get("/api/drafts", headers=H(pid)).json() == {"drafts": []}
    r = client.post(f"/api/coach/sessions/{s['id']}/events", json={"event": {"type": "start"}}, headers=H("noor"))
    assert r.status_code == 404


class _Meddling:
    """A coach that lets something else happen while it is "thinking", then replies."""

    def __init__(self, during):
        self.during = during

    async def respond(self, session, event, make_id):
        from app.coach.state_machine import coach_step

        nxt = coach_step(session, event, make_id)
        self.during()
        return nxt


def test_a_reply_that_lands_after_a_reset_is_not_written_back(client):
    s = _session(client)
    store = client.app.state.sessions
    client.app.state.make_coach = lambda _pace: _Meddling(store.clear)
    r = client.post(f"/api/coach/sessions/{s['id']}/events", json={"event": {"type": "start"}}, headers=H("noor"))
    assert r.status_code == 404
    assert store.get(s["id"], "noor") is None  # not resurrected


def test_a_reply_that_lands_after_another_tab_moved_on_is_refused(client):
    s = _session(client)
    store = client.app.state.sessions
    from dataclasses import replace

    def other_tab():
        other = store.get(s["id"], "noor")  # another tab's request, written back first
        assert store.save(other, replace(other.session)) == "saved"

    client.app.state.make_coach = lambda _pace: _Meddling(other_tab)
    r = client.post(f"/api/coach/sessions/{s['id']}/events", json={"event": {"type": "start"}}, headers=H("noor"))
    assert r.status_code == 409


def test_dates_are_checked_with_the_ui_reasons(client):
    did = str(uuid.uuid4())

    def detail(**over):
        return client.put(f"/api/drafts/{did}", json=goal(**over), headers=H("noor")).json()["detail"]

    assert detail(startDate="2027-07-01", dueDate="2027-06-30") == "Start Date must be on or before Due Date."
    assert detail(startDate="1900-01-01") == "Start Date must fall between 2026 and 2029."
    assert detail(dueDate="9999-12-31") == "Due Date must fall between 2026 and 2029."
    assert detail(startDate="20270101") == "Start Date must be a date (YYYY-MM-DD)."
    assert client.put(f"/api/drafts/{did}", json=goal(startDate="2027-06-01", dueDate="2027-06-01"), headers=H("noor")).status_code == 200


def test_oversized_text_gets_the_same_reason_and_huge_bodies_are_refused(client):
    did = str(uuid.uuid4())
    r = client.put(f"/api/drafts/{did}", json=goal(description="x" * 6000), headers=H("noor"))
    assert r.status_code == 422
    assert r.json()["detail"] == "Shorten the Goal Description by 5500 characters. Career Runway accepts up to 500."
    r = client.put(f"/api/drafts/{did}", json=goal(measure="y" * 1003), headers=H("noor"))
    assert r.json()["detail"] == "Shorten the Measure of Success by 3 characters. Career Runway accepts up to 1000."
    assert client.put(f"/api/drafts/{did}", json=goal(description="x" * 70_000), headers=H("noor")).status_code == 413
    s = _session(client)
    r = client.post(
        f"/api/coach/sessions/{s['id']}/events", json={"event": {"type": "choose", "optionId": "x" * 65}}, headers=H("noor")
    )
    assert r.status_code == 422


def test_saved_order_follows_the_page_after_removals(client):
    a, b, c, d = (str(uuid.uuid4()) for _ in range(4))
    for n, did in enumerate((a, b, c)):
        client.put(f"/api/drafts/{did}", json=goal(description=did, order=[a, b, c][: n + 1]), headers=H("noor"))
    client.delete(f"/api/drafts/{a}", headers=H("noor"))
    client.delete(f"/api/drafts/{b}", headers=H("noor"))
    # The page now shows C, then a new D below it.
    client.put(f"/api/drafts/{d}", json=goal(description=d, order=[c, d]), headers=H("noor"))
    assert [x["id"] for x in client.get("/api/drafts", headers=H("noor")).json()["drafts"]] == [c, d]


def test_the_same_new_id_saved_twice_at_once_is_a_conflict_not_a_crash(client, monkeypatch):
    from sqlalchemy.exc import IntegrityError

    repo = client.app.state.drafts
    real = repo._renumber

    def boom(*_a, **_k):
        raise IntegrityError("insert", {}, Exception("UNIQUE constraint failed"))

    monkeypatch.setattr(repo, "_renumber", boom)
    r = client.put(f"/api/drafts/{uuid.uuid4()}", json=goal(), headers=H("noor"))
    assert r.status_code == 409
    monkeypatch.setattr(repo, "_renumber", real)
    assert client.get("/api/drafts", headers=H("noor")).json() == {"drafts": []}  # rolled back


def test_observations(client):
    r = client.post("/api/observations", json={"description": "help out more"}, headers=H("noor"))
    body = r.json()
    assert [o["status"] for o in body["observations"]] == ["worth-a-look", "worth-a-look", "present", "worth-a-look", "worth-a-look"]
    assert all(set(o) == {"letter", "name", "definition", "status", "note"} for o in body["observations"])
    assert body["closing"].startswith("Not every goal needs all five.")


def test_static_bundle_is_served_from_the_same_origin(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><title>goal coach</title>")
    app = create_app(Settings(db_url=f"sqlite:///{tmp_path}/s.db", dist_dir=dist, scripted_delay=False))
    with TestClient(app) as c:
        assert "goal coach" in c.get("/").text
        assert c.get("/api/health").json()["status"] == "ok"


def test_an_empty_dist_setting_turns_static_serving_off(monkeypatch):
    from app.settings import Settings as S

    monkeypatch.setenv("GOAL_COACH_DIST", "")
    assert S().dist_dir is None
    monkeypatch.setenv("GOAL_COACH_DIST", "  ")
    assert S().dist_dir is None


def test_chunked_bodies_are_capped_too(client):
    # No Content-Length: the body is counted as it's read, so streaming can't dodge the cap.
    did = str(uuid.uuid4())
    chunks = (b"x" * 40_000 for _ in range(3))
    r = client.put(f"/api/drafts/{did}", content=chunks, headers={**H("noor"), "Content-Type": "application/json"})
    assert r.status_code == 413
    assert r.json()["detail"] == "That request is too large."
    # A normal request still goes through.
    assert client.put(f"/api/drafts/{did}", json=goal(), headers=H("noor")).status_code == 200
