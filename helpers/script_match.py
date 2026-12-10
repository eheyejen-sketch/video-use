#!/Users/mikeattreys/Developer/video-use/.venv/bin/python3
"""script_match.py -- pick the keeper take of every scripted line, deterministically.

Why this exists
---------------
For scripted talking-head videos (emikeboudreau TikToks), the hardest editing call --
"which of these takes is the real one?" -- has an objective answer once you know the
script: the take that says the line, completely, last. Leaving that to an LLM reading a
packed transcript is exactly the kind of judgment call that went wrong before (see
pipeline.py's docstring). This helper makes it code.

What it does
------------
1. Reads the verbatim word transcript(s) in <edit-dir>/transcripts/*.json.
2. Splits the words into utterances at pauses (>= --gap seconds, default 0.6).
3. Scores each utterance against every run of 1-3 consecutive script lines:
     coverage  = share of the script words said, in order
     precision = share of the utterance's words that belong to the script
4. Classifies each utterance: KEEP candidate (coverage >= 0.85 and precision >= 0.75),
   PARTIAL (a false start or incomplete line), or OFF-SCRIPT (asides like "let me redo that").
5. For each script line keeps the LAST full take (people redo flubs; the last take is the
   one they meant). If the last full take is clearly worse than an earlier one, the best wins.
6. Writes, in <edit-dir>:
     script_match.txt         human report: every utterance, its verdict, and why
     script_match.json        the same, machine-readable
     edl.suggested.json       ranges (in script order) + omissions for everything dropped,
                              valid for pipeline.py's EDL gate once copied to edl.json
   and reports MISSING lines (no full take found -> reshoot that line).

It does not decide pacing, grade, captions or overlays. Those stay with the editor.

CLI
---
    script_match.py <edit-dir> --script FILE [--gap 0.6] [--pad-in 0.08] [--pad-out 0.15]
FILE: plain text, one spoken line per line. Text in [square brackets] is ignored.
"""
from __future__ import annotations
import argparse, json, re, sys
from difflib import SequenceMatcher
from pathlib import Path

SMALL = {"0": "zero", "1": "one", "2": "two", "3": "three", "4": "four", "5": "five", "6": "six",
         "7": "seven", "8": "eight", "9": "nine", "10": "ten", "12": "twelve", "20": "twenty"}
FILLERS = {"um", "uh", "erm", "ah", "hmm", "mm", "uhm"}


def norm_tokens(text: str) -> list[str]:
    text = re.sub(r"\[[^\]]*\]", " ", text).lower().replace("’", "'")
    toks = re.findall(r"[a-z0-9']+", text)
    return [SMALL.get(t, t) for t in toks if t not in FILLERS]


def load_words(edit_dir: Path) -> list[dict]:
    files = sorted((edit_dir / "transcripts").glob("*.json"))
    if not files:
        sys.exit("no transcripts in <edit-dir>/transcripts -- run pipeline.py INGEST first")
    if len(files) > 1:
        print(f"note: {len(files)} transcripts; matching across all, in file order", file=sys.stderr)
    words = []
    for f in files:
        d = json.loads(f.read_text())
        src = f.stem
        for w in d.get("words", []):
            if w.get("type", "word") != "word" or w.get("start") is None or w.get("end") is None:
                continue  # video-use schema: {"type","text","start","end"}; skip spacing/audio events
            words.append({"src": src, "word": w.get("text", w.get("word", "")), "start": float(w["start"]), "end": float(w["end"])})
    return words


def utterances(words: list[dict], gap: float) -> list[dict]:
    out, cur = [], []
    for w in words:
        if cur and (w["src"] != cur[-1]["src"] or w["start"] - cur[-1]["end"] >= gap):
            out.append(cur); cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    res = []
    for u in out:
        text = " ".join(w["word"].strip() for w in u)
        res.append({"src": u[0]["src"], "start": u[0]["start"], "end": u[-1]["end"],
                    "text": text, "toks": norm_tokens(text)})
    return res


def score(utt_toks: list[str], line_toks: list[str]) -> tuple[float, float]:
    if not utt_toks or not line_toks:
        return 0.0, 0.0
    m = sum(b.size for b in SequenceMatcher(None, utt_toks, line_toks, autojunk=False).get_matching_blocks())
    return m / len(line_toks), m / len(utt_toks)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("edit_dir")
    ap.add_argument("--script", required=True)
    ap.add_argument("--gap", type=float, default=0.6)
    ap.add_argument("--pad-in", type=float, default=0.08)
    ap.add_argument("--pad-out", type=float, default=0.15)
    a = ap.parse_args()
    edit = Path(a.edit_dir).resolve()
    lines = [l.strip() for l in Path(a.script).read_text().splitlines() if norm_tokens(l)]
    ltoks = [norm_tokens(l) for l in lines]
    utts = utterances(load_words(edit), a.gap)

    def best_match(toks):
        best = None
        for i in range(len(lines)):
            for k in (1, 2, 3):
                if i + k > len(lines):
                    break
                cov, prec = score(toks, sum(ltoks[i:i + k], []))
                key = (cov >= 0.85 and prec >= 0.75, cov * prec, -k)
                if best is None or key > best[0]:
                    best = (key, i, k, cov, prec)
        (_, i, k, cov, prec) = best
        return list(range(i, i + k)), cov, prec

    RETAKE = re.compile(r"\b(again|redo|re-do|start over|one more|sorry|scratch that|take two)\b", re.I)
    for j, u in enumerate(utts):
        ls, cov, prec = best_match(u["toks"])
        u.update(lines=ls, coverage=round(cov, 2), precision=round(prec, 2))
        if cov >= 0.85 and prec >= 0.75:
            u["verdict"] = "KEEP-CANDIDATE"
        elif prec >= 0.6:
            u["verdict"] = "PARTIAL"
        else:
            u["verdict"] = "OFF-SCRIPT"; u["lines"] = []
    # A take followed by an off-script "let me do that again" is a flub, however complete it looks.
    for j, u in enumerate(utts[:-1]):
        nxt = utts[j + 1]
        if u["verdict"] == "KEEP-CANDIDATE" and nxt["verdict"] == "OFF-SCRIPT" and RETAKE.search(nxt["text"]):
            u["verdict"] = "PARTIAL"; u["flagged_retake"] = True

    # Candidate takes are groups of 1-3 consecutive utterances: a line said in two breaths with a
    # pause between still counts, and the pause is cut because each utterance becomes its own range.
    groups = [((j,), utts[j]["lines"], utts[j]["coverage"] * utts[j]["precision"])
              for j, u in enumerate(utts) if u["verdict"] == "KEEP-CANDIDATE"]
    for j in range(len(utts)):
        for n in (2, 3):
            g = tuple(range(j, j + n))
            if g[-1] >= len(utts) or any(utts[x]["verdict"] != "PARTIAL" or utts[x].get("flagged_retake") for x in g):
                continue
            ls, cov, prec = best_match(sum((utts[x]["toks"] for x in g), []))
            if cov >= 0.85 and prec >= 0.75:
                groups.append((g, ls, cov * prec))
    chosen: dict[int, dict] = {}
    for g, ls, q in sorted(groups, key=lambda x: utts[x[0][0]]["start"]):
        for li in ls:
            prev = chosen.get(li)
            # later take wins unless clearly worse (>0.15 lower quality)
            if prev is None or q >= prev["q"] - 0.15:
                chosen[li] = {"group": g, "q": q}
    keep_groups = {c["group"] for c in chosen.values()}
    # drop a group if a chosen group fully covers its lines later (avoid double-keeping)
    keep_utts = sorted({x for g in keep_groups for x in g},
                       key=lambda x: (min(li for li, c in chosen.items() if x in c["group"]), utts[x]["start"]))
    for j, u in enumerate(utts):
        u["kept"] = j in keep_utts
        if u["kept"]:
            u["lines"] = sorted(li for li, c in chosen.items() if j in c["group"])
            u["why"] = "last full take of this line" + (" (said in parts; pause between them cut)"
                                                        if u["verdict"] == "PARTIAL" else "")
        elif u.get("flagged_retake"):
            u["why"] = "flubbed take: followed by a retake cue"
        elif u["verdict"] == "KEEP-CANDIDATE":
            u["why"] = "earlier take of the same line; a later full take was kept"
        elif u["verdict"] == "PARTIAL":
            u["why"] = "incomplete or flubbed take (false start)"
        else:
            u["why"] = "not in the script (aside, count-in, or chatter)"
    missing = [i for i in range(len(lines)) if i not in chosen]

    inv = json.loads((edit / "inventory.json").read_text()) if (edit / "inventory.json").exists() else {}
    def abs_src(stem: str) -> str:
        for name, m in inv.items():
            if Path(name).stem == stem:
                return str(Path(m.get("path", name)).resolve()) if m.get("path") else name
        return stem
    sources = {}
    for u in utts:
        sources.setdefault(u["src"], abs_src(u["src"]))
    ranges, omissions = [], []
    for j in keep_utts:
        u = utts[j]
        ranges.append({"source": u["src"], "start": round(max(0.0, u["start"] - a.pad_in), 3),
                       "end": round(u["end"] + a.pad_out, 3), "beat": f"line {min(u['lines'])+1}",
                       "quote": u["text"][:120], "reason": "script_match: last full take of script line(s) "
                       + ", ".join(str(x + 1) for x in u["lines"])})
    for u in utts:
        if not u["kept"]:
            omissions.append({"source": u["src"], "start": round(u["start"], 3), "end": round(u["end"], 3),
                              "reason": "script_match: " + u["why"]})
    edl = {"version": 1, "strip_fillers": True, "sources": sources, "ranges": ranges, "omissions": omissions,
           "total_duration_s": round(sum(r["end"] - r["start"] for r in ranges), 2)}
    (edit / "edl.suggested.json").write_text(json.dumps(edl, indent=2))
    (edit / "script_match.json").write_text(json.dumps({"lines": lines, "utterances": [
        {k: v for k, v in u.items() if k != "toks"} for u in utts], "missing": missing}, indent=2))

    rep = [f"SCRIPT MATCH: {len(lines)} script lines, {len(utts)} utterances, "
           f"{len(keep_utts)} kept, {len(missing)} missing",
           f"Raw speech kept: {edl['total_duration_s']}s", ""]
    for u in utts:
        mark = "KEEP" if u["kept"] else "drop"
        ln = ",".join(str(x + 1) for x in u["lines"]) or "-"
        rep.append(f"[{mark}] {u['start']:7.2f}-{u['end']:7.2f}  line {ln:<5} cov {u['coverage']:.2f} "
                   f"prec {u['precision']:.2f}  {u['why']}\n        \"{u['text'][:110]}\"")
    if missing:
        rep += ["", "MISSING (no full take -- reshoot these lines):"] + [f"  {i+1}. {lines[i]}" for i in missing]
    (edit / "script_match.txt").write_text("\n".join(rep) + "\n")
    print("\n".join(rep))


if __name__ == "__main__":
    main()
