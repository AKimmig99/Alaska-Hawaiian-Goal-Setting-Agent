"""The scripted coach's full behaviour as one JSON document, for the golden-parity test.

Ported unchanged from the parity script used for the agent_config.yaml move (it lived outside the
repo, in the Orca chat scratch folder). Sections:
- golden: every answer path x 2 variants through compose_draft (the .NET export's 5,416 drafts);
- conversations: every answer path driven event by event through coach_step, the session JSON after
  every event, then regenerate x2, revise, re-pick, restart, and every invalid event at every step;
- reflections: every progress x follow-up x next step, plus synthetic contexts;
- smart, sizing, pace;
- http: sessions, events, request validation (status + full body), reflections and observations
  over the API, and the OpenAPI document.
The caller provides isolation (conftest: no network, connectors mock, snapshots in a temp folder).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient

from app.api.schemas import proposal_json, session_json
from app.coach.goal_drafts import FREE_TEXT_MAX, CoachAnswers, compose_draft, normalize_free_text
from app.coach.personas import PERSONAS
from app.coach.reflection import ReflectContext, create_reflection, reflect_step
from app.coach.role_profiles import role_profile
from app.coach.smart_observations import SMART_CLOSING, observe_goal
from app.coach.state_machine import CoachEvent, coach_step, create_session, default_latency
from app.coach.scripted import REDUCED_MOTION_LATENCY_MS
from app.coach.stage_sizing import sizing_note, stage_label, stage_name, stage_quote
from app.patterns import find_threads
from app.web import Settings, create_app
from conftest import all_answer_paths
import sf_mock


def build(tmp: Path) -> dict:
    out: dict = {}

    # -- golden (byte-compatible with export_golden.py's content) ---------------------------------
    _LONGEST = normalize_free_text(("I want to get much better at this particular part of my work " * 3)[:FREE_TEXT_MAX])
    FREE_TEXT = CoachAnswers(work_type="project", work_text=_LONGEST, focus="interpersonal", focus_text=_LONGEST, measure_text=_LONGEST)
    paths = [(p, a) for p in PERSONAS for a in [*all_answer_paths(p), FREE_TEXT]]
    out["golden"] = [proposal_json(compose_draft(p, a, v)) for p, a in paths for v in range(2)]


    # -- conversations -----------------------------------------------------------------------------
    def ids():
        n = [0]

        def make():
            n[0] += 1
            return f"m{n[0]}"

        return make


    ALL_EVENTS = [
        CoachEvent("start"),
        CoachEvent("choose", option_id="nope"),
        CoachEvent("chooseMany", option_ids=("nope",)),
        CoachEvent("text", text="hello there"),
        CoachEvent("text", text="x" * (FREE_TEXT_MAX + 1)),
        CoachEvent("text", text="   "),
        CoachEvent("regenerate"),
        CoachEvent("revise"),
    ]


    def sj(s):
        return session_json("sid", s)


    def probe(s, make):
        """Every generic event at this step: unchanged, or the session it leads to."""
        res = []
        for e in ALL_EVENTS:
            n = coach_step(s, e, make)
            res.append("same" if n is s else sj(n))
        return res


    def events_for(p, a):
        prof = role_profile(p.role_family)
        ev = [CoachEvent("start"), CoachEvent("choose", option_id=a.work_type)]
        if a.work_text:
            ev.append(CoachEvent("text", text=a.work_text + " .  "))
        elif prof.work_types[a.work_type].kind == "multi":
            ev.append(CoachEvent("chooseMany", option_ids=tuple(reversed(a.work_ids))))
        else:
            ev.append(CoachEvent("choose", option_id=a.work_ids[0]))
        ev.append(CoachEvent("choose", option_id=a.focus))
        ev.append(CoachEvent("text", text=a.focus_text) if a.focus_text else CoachEvent("choose", option_id=a.focus_id))
        ev.append(CoachEvent("text", text=a.measure_text) if a.measure_text else CoachEvent("choose", option_id=a.measure_id))
        return ev


    convs = []
    probed = set()
    for p, a in paths:
        make = ids()
        s = create_session(p)
        trail = []
        for e in events_for(p, a):
            prev = s
            s = coach_step(s, e, make)
            trail.append({"changed": s is not prev, "latency": default_latency(s, prev), "session": sj(s)})
            key = (p.id, s.step, a.work_type, a.focus)
            if key not in probed:  # probe each step shape once per persona/work type/focus
                probed.add(key)
                trail[-1]["probe"] = probe(s, ids())
        for e in [CoachEvent("regenerate"), CoachEvent("regenerate"), CoachEvent("revise"), CoachEvent("choose", option_id=a.focus)]:
            prev = s
            s = coach_step(s, e, make)
            trail.append({"changed": s is not prev, "latency": default_latency(s, prev), "session": sj(s)})
        s = coach_step(s, CoachEvent("restart"), make)
        trail.append({"session": sj(s)})
        convs.append(trail)
    out["conversations"] = convs


    # -- reflections -------------------------------------------------------------------------------
    def contexts(p):
        found = find_threads(sf_mock.own.goals_for(p.id), p.role_family, 2027)
        res = []
        for t in found:
            newest = t.goals[-1]
            res.append(ReflectContext(t.id, t.plan_years, t.topic, newest.description, t.current_ref, newest.category, newest.initiatives))
        base = ReflectContext("synthetic", (2025, 2026), "Keep getting better at Python", "x", "G1-1", None, ())
        res += [base, replace(base, topic=None, current_ref=None), replace(base, topic="SQL tuning", plan_years=(2026,)), replace(base, category="Skills Development", initiatives=("Be Best in Class Operators",))]
        return res


    refl = []
    for p in PERSONAS:
        for ctx in contexts(p):
            make = ids()
            s0 = reflect_step(create_reflection(p, ctx), CoachEvent("start"), make)
            refl.append({"start": sj(s0), "probe": [("same" if (n := reflect_step(s0, e, ids())) is s0 else sj(n)) for e in ALL_EVENTS]})
            for prog in [o.id for o in s0.prompt.options]:
                s1 = reflect_step(s0, CoachEvent("choose", option_id=prog), make)
                for fol in [o.id for o in s1.prompt.options]:
                    s2 = reflect_step(s1, CoachEvent("choose", option_id=fol), make)
                    for nxt in [o.id for o in s2.prompt.options]:
                        m = ids()
                        s3 = reflect_step(s2, CoachEvent("choose", option_id=nxt), m)
                        trail = [sj(s1), sj(s2), sj(s3), default_latency(s3, s2)]
                        s = s3
                        for e in [CoachEvent("regenerate")] * 3 + [CoachEvent("revise"), CoachEvent("choose", option_id="narrow"), CoachEvent("restart")]:
                            n = reflect_step(s, e, m)
                            trail.append("same" if n is s else sj(n))
                            s = n
                        refl.append(trail)
    out["reflections"] = refl

    # -- smart, sizing, pace -------------------------------------------------------------------------
    smart_inputs = [
        ("", "", "", None, []),
        ("Develop deep skill", "", "", None, []),
        ("a b c d e f g h i j k l", "by June", "", "Skills Development", []),
        ("x", "costs reduced 10%", "2027-12-31", None, ["Be Best in Class Operators"]),
    ]
    out["smart"] = {"closing": SMART_CLOSING, "obs": [[o.__dict__ for o in observe_goal(*i)] for i in smart_inputs]}
    stages = ["CORE", "PROFESSIONAL", "ADVANCED_PROFESSIONAL", "LEADERSHIP", "SENIOR_LEADERSHIP", "ENTERPRISE_LEADERSHIP"]
    out["sizing"] = [[st, stage_name(st), stage_label(st), stage_quote(st), sizing_note(st, "data-engineering"), sizing_note(st, "people-hr"), sizing_note(st, "commercial-sales")] for st in stages]
    out["pace"] = REDUCED_MOTION_LATENCY_MS

    # -- http ----------------------------------------------------------------------------------------
    app = create_app(Settings(db_url=f"sqlite:///{tmp}/t.db", dist_dir=None, scripted_delay=False))
    http = []
    with TestClient(app) as c:
        for p in PERSONAS:
            H = {"X-Demo-Persona": p.id}
            r = c.post("/api/coach/sessions", headers=H)
            sid = r.json()["session"]["id"]
            rec = [[r.status_code, r.json()]]
            a = all_answer_paths(p)[7]
            for e in events_for(p, a):
                body = {"type": e.type}
                if e.option_id:
                    body["optionId"] = e.option_id
                if e.option_ids:
                    body["optionIds"] = list(e.option_ids)
                if e.text:
                    body["text"] = e.text
                r = c.post(f"/api/coach/sessions/{sid}/events", headers=H, json={"event": body, "pace": "reduced"})
                rec.append([r.status_code, r.json()])
            bad = [
                {"event": {"type": "bogus"}},
                {"event": {"type": "choose"}},
                {"event": {"type": "choose", "optionId": "x" * 65}},
                {"event": {"type": "chooseMany", "optionIds": ["a"] * 11}},
                {"event": {"type": "text", "text": "x" * 2001}},
                {"event": {"type": "start", "extra": 1}},
                {"event": {"type": "start"}, "pace": "fast"},
                {"event": {"type": "regenerate"}, "pace": "normal"},
                {},
                {"event": {"type": "text", "text": "y" * 91}},
            ]
            for b in bad:
                r = c.post(f"/api/coach/sessions/{sid}/events", headers=H, json=b)
                rec.append([r.status_code, r.json()])
            for b in [{"reflectOn": "x" * 65}, {"reflectOn": "nope"}, {"reflectOn": None}, {"other": 1}]:
                r = c.post("/api/coach/sessions", headers=H, json=b)
                rec.append([r.status_code, r.json()])
            pats = c.get("/api/career-runway/patterns", headers=H).json()
            for t in pats.get("threads", pats.get("patterns", [])) if isinstance(pats, dict) else []:
                r = c.post("/api/coach/sessions", headers=H, json={"reflectOn": t["id"]})
                sid2 = r.json()["session"]["id"]
                rec.append([r.status_code, r.json()])
                r = c.post(f"/api/coach/sessions/{sid2}/events", headers=H, json={"event": {"type": "start"}})
                rec.append([r.status_code, r.json()])
            for b in [
                {"description": "Develop x", "measure": "10%", "dueDate": "2027-12-31", "category": "Skills Development", "initiatives": []},
                {"description": "x"},
                {"description": "x" * 5001},
                {"description": "x", "initiatives": ["a"] * 9},
                {"description": "x", "bogus": 1},
            ]:
                r = c.post("/api/observations", headers=H, json=b)
                rec.append([r.status_code, r.json()])
            for rr in rec:
                if isinstance(rr[1], dict) and "session" in rr[1]:
                    rr[1]["session"]["id"] = "sid"
                    proposal = rr[1]["session"].get("proposal")
                    if proposal and "draftId" in proposal:  # minted at random per proposal: checked, then masked
                        assert re.fullmatch(r"[0-9a-f]{32}", proposal["draftId"])
                        proposal["draftId"] = "<draft-id>"
            http.append(rec)
        out["http"] = http
        out["openapi"] = c.get("/api/openapi.json").json()

    return out


def serialise(section) -> str:
    """The exact serialisation the original script wrote (json.dump, sort_keys, indent=0)."""
    return json.dumps(section, ensure_ascii=False, sort_keys=True, indent=0)


def digests(out: dict) -> dict[str, str]:
    """SHA-256 of each section and of the whole document."""
    d = {k: hashlib.sha256(serialise(v).encode()).hexdigest() for k, v in out.items()}
    d["__all__"] = hashlib.sha256(serialise(out).encode()).hexdigest()
    return d
