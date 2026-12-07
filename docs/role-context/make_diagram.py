"""Render the role-grounded goal drafting architecture (architecture.svg + architecture.png, beside this file).

    python3 docs/role-context/make_diagram.py

Standard library only. The PNG is rendered by local Google Chrome in headless mode, at 2x.
Layout follows the IG architecture-diagram format: inputs on the left, one numbered row of steps (1-7),
side paths lettered A-C underneath, outputs on the right, and what is recorded or kept out along the bottom.
The colour of the left bar says who does the work. This is the PROPOSED design, not what the app does today.
"""
from __future__ import annotations

import base64
import subprocess
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
SVG_OUT = HERE / "architecture.svg"
PNG_OUT = HERE / "architecture.png"
LOGO = HERE / "assets" / "ig-logo.png"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

W, H = 2000, 960
INK, MUTED, SOFT, LINE = "#111111", "#4A4A4A", "#8C8C8C", "#7A7A7A"
CARD, EDGE = "#F7F7F7", "#DCDCDC"
SKY, GOLD, MAG = "#61D3ED", "#F2C94C", "#EA336B"
BAR = {"ai": SKY, "code": INK, "human": GOLD, "alert": MAG, None: None}

out: list[str] = []
_ids = iter(range(10_000))


# ------------------------------------------------------------------------------------------------ primitives
def text(x, y, s, size=14, weight=400, fill=MUTED, anchor="start", spacing=0.0):
    ls = f' letter-spacing="{spacing}"' if spacing else ""
    out.append(f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" fill="{fill}" '
               f'text-anchor="{anchor}"{ls}>{escape(s)}</text>')


def section(x, y, s):
    text(x, y, s.upper(), size=10.5, weight=800, fill=INK, spacing=2.6)


def badge(right, y, s, color):
    w = 6.3 * len(s) + 16
    out.append(f'<rect x="{right - w}" y="{y - 8}" width="{w}" height="16" rx="8" fill="#FFFFFF" '
               f'stroke="{color}" stroke-width="1.3"/>')
    text(right - w / 2, y + 3.6, s, size=9.5, weight=800, fill=INK, anchor="middle", spacing=0.6)


def card(x, y, w, h, kind=None, title="", sub=(), tag=None, tag_color=None, border=None, dashed=False,
         big_title=False):
    cid = f"k{next(_ids)}"
    stroke, sw = (border, 1.5) if border else (EDGE, 1)
    da = ' stroke-dasharray="5 4"' if dashed else ""
    fill = "#FFFFFF" if dashed else CARD
    out.append(f'<clipPath id="{cid}"><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="4"/></clipPath>')
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="4" fill="{fill}" stroke="{stroke}" '
               f'stroke-width="{sw}"{da} filter="url(#sh)"/>')
    if BAR[kind]:
        out.append(f'<rect x="{x}" y="{y}" width="4" height="{h}" fill="{BAR[kind]}" clip-path="url(#{cid})"/>')
    ty = y + 28
    text(x + 14, ty, title, size=17 if big_title else 17.5, weight=800, fill=INK, spacing=0 if big_title else 0.3)
    ty += 20
    for s in sub:
        text(x + 14, ty, s, size=14.5, weight=700, fill=INK)
        ty += 18.5
    if tag:
        badge(x + w - 8, y, tag, tag_color or INK)


def path(d, color=LINE, width=1.4, dash=False, head="end", halo=False):
    if halo:  # white underlay so a crossing line reads as passing under this one
        out.append(f'<path d="{d}" fill="none" stroke="#FFFFFF" stroke-width="8"/>')
    m = {LINE: "g", MAG: "m", GOLD: "y", INK: "b", SKY: "s"}[color]
    da = ' stroke-dasharray="5 4"' if dash else ""
    me = f' marker-end="url(#{m})"' if head in ("end", "both") else ""
    ms = f' marker-start="url(#{m}s)"' if head == "both" else ""
    out.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width}"{da}{me}{ms}/>')


def number(x, y, s, letter=False):
    """Step marker on a card's top-left corner: filled = main flow (1-7), outlined = side path (A-C)."""
    fill, col = ("#FFFFFF", INK) if letter else (INK, "#FFFFFF")
    out.append(f'<circle cx="{x}" cy="{y}" r="13" fill="{fill}" stroke="{INK}" stroke-width="1.6"/>')
    text(x, y + 5, s, size=14, weight=800, fill=col, anchor="middle")


def label(x, y, s, anchor="start", size=11.5):
    text(x, y, s, size=size, weight=700, fill=INK, anchor=anchor)


# ------------------------------------------------------------------------------------------------ canvas
logo = base64.b64encode(LOGO.read_bytes()).decode()
FONT = "-apple-system, 'SF Pro Text', 'Segoe UI', 'Helvetica Neue', Arial, sans-serif"
out.append(f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="{W}" '
           f'height="{H}" viewBox="0 0 {W} {H}" font-family="{FONT}">')
defs = ['<filter id="sh" x="-5%" y="-5%" width="110%" height="115%">'
        '<feDropShadow dx="0" dy="1" stdDeviation="1" flood-color="#000" flood-opacity=".09"/></filter>']
for key, col in (("g", LINE), ("m", MAG), ("y", GOLD), ("b", INK), ("s", SKY)):
    defs.append(f'<marker id="{key}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
                f'orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="{col}"/></marker>')
    defs.append(f'<marker id="{key}s" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
                f'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{col}"/></marker>')
out.append("<defs>" + "".join(defs) + "</defs>")
out.append(f'<rect width="{W}" height="{H}" fill="#FFFFFF"/>')

# ------------------------------------------------------------------------------------------------ header
section(40, 42, "Alaska Airlines · Goal Coach · Proposed")
text(40, 82, "Role-Grounded Goal Drafting — Architecture", size=36, weight=800, fill=INK, spacing=-0.3)
text(40, 114, "Code puts each person in a role bucket and gives everyone in it the same context pack. "
              "Claude drafts the goal as slots; code checks them and writes the goal. The person decides.",
     size=16, fill=MUTED)
out.append(f'<image x="{1960 - 104}" y="30" width="104" height="32" xlink:href="data:image/png;base64,{logo}"/>')

out.append('<g transform="translate(0,-50)">')  # body sits 50px under the header
section(40, 198, "Inputs")
section(1815, 198, "Outputs")

# ------------------------------------------------------------------------------------------------ layout
Y, HH, CW = 380, 92, 165           # main-row top, height, card width
CY = Y + HH // 2                   # 426: flow line
X = {k: 216 + 225 * i for i, k in enumerate(
    ["resolve", "confirm", "pack", "coach", "validate", "assemble", "accept"])}

# ------------------------------------------------------------------------------------------------ inputs
ANS_Y = 216
card(40, ANS_Y, 142, 66, "alert", "Their answers", ["Typed or tapped"], tag="UNTRUSTED", tag_color=MAG,
     border=MAG, dashed=True, big_title=True)
card(40, CY - 33, 142, 66, "code", "HR profile", ["Title, dept, step"], tag="READ AS PERSON", big_title=True)
LIB_Y = 560
card(40, LIB_Y, 142, 66, "code", "Bucket library", ["Versioned config"], big_title=True)

# ------------------------------------------------------------------------------------------------ main row
card(X["resolve"], Y, CW, HH, "code", "RESOLVE", ["Picks the bucket:", "family × stage"], tag="CODE")
number(X["resolve"], Y, "1")
card(X["confirm"], Y, CW, HH, "human", "CONFIRM", ["Person checks", "the bucket"], tag="HUMAN", tag_color=GOLD,
     border=GOLD)
number(X["confirm"], Y, "2")

# 3: the context pack, one box per part
TX, TW = X["pack"] - 12, CW + 24
PARTS = ["Family profile", "Stage sizing", "Enterprise goals", "Goal standard (XYZ)", "Example goals"]
BOX_H, BOX_GAP = 34, 7
TH = 64 + len(PARTS) * BOX_H + (len(PARTS) - 1) * BOX_GAP + 12
TY = 290
card(TX, TY, TW, TH, "code", "CONTEXT PACK", ["Same for the bucket"], tag="CODE")
number(TX, TY, "3")
for i, name in enumerate(PARTS):
    by = TY + 64 + i * (BOX_H + BOX_GAP)
    out.append(f'<rect x="{TX + 12}" y="{by}" width="{TW - 24}" height="{BOX_H}" rx="3" fill="#FFFFFF" '
               f'stroke="{EDGE}"/>')
    out.append(f'<rect x="{TX + 12}" y="{by + 1}" width="3" height="{BOX_H - 2}" fill="{INK}"/>')
    text(TX + 24, by + 22, name, size=13.5, weight=700, fill=INK)

card(X["coach"], Y, CW, HH, "ai", "COACH", ["Interviews, then", "drafts goal slots"], tag="CLAUDE",
     tag_color=SKY)
number(X["coach"], Y, "4")
card(X["validate"], Y, CW, HH, "code", "VALIDATE", ["Checks every slot"], tag="CODE")
number(X["validate"], Y, "5")
card(X["assemble"], Y, CW, HH, "code", "ASSEMBLE", ["Writes the", "goal text"], tag="CODE")
number(X["assemble"], Y, "6")
card(X["accept"], Y, CW, HH, "human", "ACCEPT", ["Person decides"], tag="HUMAN", tag_color=GOLD, border=GOLD)
number(X["accept"], Y, "7")

# outputs
OUTS = ((CY - 113, "Goal form", "Filled, not saved", "code", False),
        (CY - 33, "Saved draft", "Only on Save", "code", False),
        (CY + 47, "Career Runway", "Person files it", None, True))
for oy, name, s, kind, dashed in OUTS:
    card(1815, oy, 145, 66, kind, name, [s], dashed=dashed, border=SOFT if dashed else None, big_title=True)

# ------------------------------------------------------------------------------------------------ lower row
LY, LH = 680, 66
card(216, LY, 400, LH, "human", "AUTHOR OFFLINE", ["Job descriptions → family profiles"],
     tag="AI-ASSISTED · TALENT SIGNS OFF", tag_color=GOLD)
number(216, LY, "A", letter=True)
card(700, LY, 340, LH, "code", "STUDY", ["50 personas: consistency + fairness"], tag="EVAL")
number(700, LY, "B", letter=True)
card(1116, LY, 330, LH, "alert", "FALL BACK", ["Scripted coach, never guesses"])
number(1116, LY, "C", letter=True)

# ------------------------------------------------------------------------------------------------ flow
# inputs
ANS_CY = ANS_Y + 33
path(f"M182,{ANS_CY} L{X['coach'] + 40},{ANS_CY} L{X['coach'] + 40},{Y - 4}", MAG)
label(216, ANS_CY - 8, "the person's own words, as data")
path(f"M182,{CY} L{X['resolve'] - 4},{CY}")
path(f"M182,{LIB_Y + 33} L{TX + TW // 2},{LIB_Y + 33} L{TX + TW // 2},{TY + TH + 4}", halo=True)
label(216, LIB_Y + 25, "profiles, sizing, standard")

# main row
path(f"M{X['resolve'] + CW},{CY} L{X['confirm'] - 4},{CY}")
path(f"M{X['confirm'] + CW},{CY} L{TX - 4},{CY}", GOLD, 1.8)
path(f"M{TX + TW},{CY} L{X['coach'] - 4},{CY}")
label(TX + TW + 22, CY - 8, "pack", anchor="middle", size=10)
path(f"M{X['coach'] + CW},{CY} L{X['validate'] - 4},{CY}")
label(X["coach"] + CW + 30, CY - 8, "slots", anchor="middle", size=10)
path(f"M{X['validate'] + CW},{CY} L{X['assemble'] - 4},{CY}", INK, 1.6)
label(X["validate"] + CW + 30, CY - 8, "pass", anchor="middle")
path(f"M{X['assemble'] + CW},{CY} L{X['accept'] - 4},{CY}")
label(X["assemble"] + CW + 30, CY - 8, "draft", anchor="middle", size=10)
ox = X["accept"] + CW + 30  # output fan-out
path(f"M{X['accept'] + CW},{CY} L{ox},{CY}", GOLD, 1.8, head=None)
path(f"M{ox},{CY - 80} L{ox},{CY + 80}", GOLD, 1.8, head=None)
for oy in (CY - 80, CY, CY + 80):
    path(f"M{ox},{oy} L1811,{oy}", GOLD, 1.8)

# unusable reply: re-ask once
LOOP_Y = 318
path(f"M{X['validate'] + 40},{Y} L{X['validate'] + 40},{LOOP_Y} L{X['coach'] + 88},{LOOP_Y} "
     f"L{X['coach'] + 88},{Y - 4}", MAG)
label((X["validate"] + 40 + X["coach"] + 88) / 2, LOOP_Y - 8, "unusable → re-ask once", anchor="middle")

# offline authoring publishes to the bucket library
path(f"M216,{LY + 33} L111,{LY + 33} L111,{LIB_Y + 66 + 4}")
label(119, LY + 25, "publishes")

# the study replays fixed answer sheets through the coach
path(f"M{X['coach'] + 80},{LY} L{X['coach'] + 80},{Y + HH + 4}", SKY, 1.6, dash=True)
label(X["coach"] + 88, 600, "fixed answer sheets × 3 runs")

# fallback
path(f"M{X['validate'] + 82},{Y + HH} L{X['validate'] + 82},{LY - 4}", MAG)
label(X["validate"] + 90, 600, "fails twice")

# ------------------------------------------------------------------------------------------------ bottom strip
out.append(f'<line x1="40" y1="800" x2="1960" y2="800" stroke="{EDGE}" stroke-width="1"/>')
section(40, 834, "Recorded, and kept out of the model")
records = (("code", "Audit log", "Every turn and decision, metadata only"),
           ("code", "Trace", "Each model call: tokens, latency, cost, bucket"),
           ("alert", "Never sent to Claude", "Own job description, pay, ratings, demographics"))
for i, (kind, name, s) in enumerate(records):
    card(40 + i * 648, 856, 624, 66, kind, name, [s], big_title=True)

# ------------------------------------------------------------------------------------------------ footer
FY = 975
out.append(f'<image x="40" y="{FY - 13}" width="58" height="18" xlink:href="data:image/png;base64,{logo}"/>')
lx = 132
for col, s, dashed in ((SKY, "Claude", False), (INK, "code", False), (GOLD, "human", False),
                       (MAG, "untrusted input · fallback · kept out", False), (SOFT, "outside this system", True)):
    if dashed:
        out.append(f'<rect x="{lx}" y="{FY - 11}" width="14" height="14" rx="2" fill="none" stroke="{col}" '
                   f'stroke-dasharray="3 2"/>')
        text(lx + 22, FY, s, size=13, weight=600, fill=INK)
        lx += 22 + 6.6 * len(s) + 28
    else:
        out.append(f'<rect x="{lx}" y="{FY - 12}" width="3" height="16" fill="{col}"/>')
        text(lx + 11, FY, s, size=13, weight=600, fill=INK)
        lx += 11 + 6.6 * len(s) + 28
text(lx + 24, FY, "Claude on Microsoft Foundry", size=13, weight=600, fill=SOFT)
text(1960, FY, "Insight Global · Forward Deployed Engineering", size=11, weight=700, fill=MUTED,
     anchor="end", spacing=1.2)

out.append("</g>")
out.append("</svg>")
svg = "\n".join(out)

if __name__ == "__main__":
    SVG_OUT.write_text(svg)
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "diagram.html"
        page.write_text(f"<html><body style='margin:0'>{svg}</body></html>")
        subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                        f"--window-size={W},{H}", "--force-device-scale-factor=2",
                        f"--screenshot={PNG_OUT}", page.as_uri()],
                       check=True, capture_output=True, timeout=60)
    print(f"wrote {SVG_OUT.name} and {PNG_OUT.name} in {HERE}")
