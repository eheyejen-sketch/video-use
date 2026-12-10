#!/usr/bin/env python3
"""beat_timing.py — time a narrated script's beats from a voice recording.

For motion-graphics videos where the animation must follow a voiceover recorded later.
Input: beats.json  [{"id": "b1", "say": "First sentence ..."}, ...]  (order = script order)
       audio file  (any format ffmpeg reads: phone .m4a, .wav, .mp3, or a video)
Output (stdout or -o): {"audio": path, "duration": s,
                        "beats": [{"id","start","end","say","coverage"}], "words": [...]}
Each beat's start/end are the first/last matched spoken word. Beats that could not be found
(coverage < 0.5) get times interpolated between neighbours and are listed under "missing".
A retake is handled the same way as script_match: the LAST full reading of a beat wins.

Uses the video-use venv's faster-whisper locally (no cloud). Run with:
  ~/Developer/video-use/.venv/bin/python3 helpers/beat_timing.py beats.json voice.m4a -o timing.json
Scratch audio for timing before the real voice exists: macOS `say -v "Reed (English (US))" -o x.aiff "..."`.
"""
import argparse, difflib, json, re, subprocess, sys

FILLERS = {"um", "uh", "erm", "ah", "hmm"}


ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
ORD = {"1st": "first", "2nd": "second", "3rd": "third", "4th": "fourth", "5th": "fifth", "6th": "sixth",
       "7th": "seventh", "8th": "eighth", "9th": "ninth", "10th": "tenth"}


def num_words(n):
    """0-9999 to words; years like 2027 read 'two thousand twenty seven' (the common US reading here)."""
    if n < 20:
        return [ONES[n]]
    if n < 100:
        return [TENS[n // 10]] + ([ONES[n % 10]] if n % 10 else [])
    if n < 1000:
        return [ONES[n // 100], "hundred"] + (num_words(n % 100) if n % 100 else [])
    return num_words(n // 1000) + ["thousand"] + (num_words(n % 1000) if n % 1000 else [])


def norm(text):
    out = []
    text = text.lower().replace("%", " percent").replace("$", " ").replace(",", "")
    for t in re.findall(r"[a-z0-9']+", text):
        t = t.strip("'")
        if t in ORD:
            out.append(ORD[t])
        elif t.isdigit() and len(t) <= 4:
            out.extend(num_words(int(t)))
        elif t and t not in FILLERS:
            out.append(t)
    return [w for w in out if w != "and"]


def transcribe(audio, model_name):
    from faster_whisper import WhisperModel
    m = WhisperModel(model_name, device="cpu", compute_type="int8")
    segs, info = m.transcribe(audio, language="en", word_timestamps=True,
                              condition_on_previous_text=False, vad_filter=True)
    words = []
    for s in segs:
        for w in s.words or []:
            for tok in norm(w.word):
                words.append({"t": tok, "start": round(w.start, 3), "end": round(w.end, 3)})
    return words, info.duration


def best_window(beat_toks, words, lo):
    """Find the last window in words[lo:] that best covers beat_toks. Returns (i, j, coverage)."""
    n = len(beat_toks)
    toks = [w["t"] for w in words]
    best = None
    for i in range(lo, len(toks)):
        if toks[i] not in beat_toks[:2]:
            continue  # windows start on one of the beat's first two words
        j = min(len(toks), i + n + max(4, n // 4))  # a little slack for misheard or extra words
        sm = difflib.SequenceMatcher(None, beat_toks, toks[i:j], autojunk=False)
        matched = sum(b.size for b in sm.get_matching_blocks())
        cov = matched / n
        if cov < 0.5:
            continue
        blocks = [b for b in sm.get_matching_blocks() if b.size]
        end = i + blocks[-1].b + blocks[-1].size - 1
        cand = (i, end, cov)
        if best is None:
            best = cand
        elif i > best[1]:
            # a separate, later reading (a retake): it wins unless clearly worse
            if cov >= best[2] - 0.1:
                best = cand
        elif cov > best[2] + 1e-9:
            # overlapping window inside the same reading: keep the earlier start unless coverage is higher
            best = cand
    return best


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("beats")
    ap.add_argument("audio")
    ap.add_argument("-o", "--out")
    ap.add_argument("--model", default="mobiuslabsgmbh/faster-whisper-large-v3-turbo")
    a = ap.parse_args()

    beats = json.load(open(a.beats))
    words, dur = transcribe(a.audio, a.model)
    if not words:
        sys.exit("no speech found in audio")
    res, lo = [], 0
    for b in beats:
        bt = norm(b["say"])
        hit = best_window(bt, words, lo) if bt else None
        if hit:
            i, j, cov = hit
            res.append({"id": b["id"], "start": words[i]["start"], "end": words[j]["end"],
                        "say": b["say"], "coverage": round(cov, 2)})
            lo = j + 1
        else:
            res.append({"id": b["id"], "start": None, "end": None, "say": b["say"], "coverage": 0})
    # interpolate missing beats between neighbours
    missing = [r["id"] for r in res if r["start"] is None]
    for k, r in enumerate(res):
        if r["start"] is None:
            prev_end = next((x["end"] for x in reversed(res[:k]) if x["end"] is not None), 0.0)
            nxt = next((x["start"] for x in res[k + 1:] if x["start"] is not None), dur)
            r["start"], r["end"] = round(prev_end, 3), round(nxt, 3)
    out = {"audio": a.audio, "duration": round(dur, 3), "beats": res, "missing": missing, "words": words}
    s = json.dumps(out, indent=1)
    if a.out:
        open(a.out, "w").write(s)
        print(f"{len(res)} beats, {len(missing)} missing, audio {dur:.1f}s -> {a.out}")
        for r in res:
            print(f"  {r['id']:>4} {r['start']:7.2f}-{r['end']:7.2f}  cov {r['coverage']:.2f}  {r['say'][:60]}")
    else:
        print(s)


if __name__ == "__main__":
    main()
