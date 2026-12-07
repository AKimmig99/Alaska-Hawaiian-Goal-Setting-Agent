"""Show, per section and per persona, what changed between two golden-parity dumps.

    python3 tests/regen_golden.py --dump /tmp/old     # run in a clean copy of the old commit (copy regen_golden.py in if it lacks it)
    python3 tests/regen_golden.py --dump /tmp/new     # run in this checkout
    python3 tests/golden_compare.py /tmp/old /tmp/new

For golden, conversations, reflections and http it splits each section back into people and says, for every
person, whether their items are byte-identical in both dumps, removed or added. For sizing it compares
column by column; openapi, pace and smart are compared whole. Nothing is written.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def load(d: Path, name: str):
    return json.loads((d / f"{name}.json").read_text(encoding="utf-8"))


def split(items: list, struct: dict, per) -> dict[str, list]:
    out, i = {}, 0
    for pid, s in struct.items():
        out[pid] = items[i : i + per(s)]
        i += per(s)
    assert i == len(items), f"structure does not add up ({i} != {len(items)})"
    return out


def split_reflections(items: list, struct: dict) -> dict[str, list]:
    contexts: list[list] = []
    for it in items:
        if isinstance(it, dict) and "start" in it and "probe" in it:
            contexts.append([it])
        else:
            contexts[-1].append(it)
    out, i = {}, 0
    for pid, s in struct.items():
        out[pid] = [x for c in contexts[i : i + s["contexts"]] for x in c]
        i += s["contexts"]
    assert i == len(contexts)
    return out


def report(name: str, old: dict[str, list], new: dict[str, list]) -> None:
    print(f"## {name}: {sum(map(len, old.values()))} items for {len(old)} people -> {sum(map(len, new.values()))} for {len(new)}")
    for pid in old:
        print(f"   {pid}: " + (f"identical ({len(old[pid])} items)" if pid in new and old[pid] == new[pid] else "CHANGED" if pid in new else f"removed ({len(old[pid])} items)"))
    for pid in new:
        if pid not in old:
            print(f"   {pid}: added ({len(new[pid])} items)")


def main(old_dir: str, new_dir: str) -> None:
    o, n = Path(old_dir), Path(new_dir)
    so, sn = load(o, "_structure"), load(n, "_structure")
    for sec, per in (("golden", lambda s: 2 * s["paths"]), ("conversations", lambda s: s["paths"])):
        report(sec, split(load(o, sec), so, per), split(load(n, sec), sn, per))
    report("reflections", split_reflections(load(o, "reflections"), so), split_reflections(load(n, "reflections"), sn))
    report("http", dict(zip(so, load(o, "http"))), dict(zip(sn, load(n, "http"))))
    # sizing rows: [stage, name, label, quote, then one note per family]; the families are named by the dumps' order
    print("## sizing: stage, name, label and quote columns identical:", all(a[:4] == b[:4] for a, b in zip(load(o, "sizing"), load(n, "sizing"))))
    fam_o = sorted({s["family"] for s in so.values()}, key=lambda f: next(i for i, s in enumerate(so.values()) if s["family"] == f))
    fam_n = sorted({s["family"] for s in sn.values()}, key=lambda f: next(i for i, s in enumerate(sn.values()) if s["family"] == f))
    print("   note columns old:", fam_o, " new:", fam_n)
    # the old note columns were [inflight, data-engineering]; the new ones [data-engineering, people-hr, commercial-sales]
    print("   data-engineering note identical:", all(a[5] == b[4] for a, b in zip(load(o, "sizing"), load(n, "sizing"))))
    for sec in ("openapi", "pace", "smart"):
        print(f"## {sec}: identical = {load(o, sec) == load(n, sec)}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
