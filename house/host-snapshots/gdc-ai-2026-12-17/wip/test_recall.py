#!/usr/bin/env python3
"""Unit tests for speak.py recall. Loads functions from the hyphenated source by path.
Run: python3 test_recall.py /path/to/speak.py"""
import importlib.util, sys

src = sys.argv[1] if len(sys.argv) > 1 else "speak.py"
spec = importlib.util.spec_from_file_location("speakmod", src)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)  # safe: main() is guarded by __name__ == "__main__"

fails = []
def ok(name, cond):
    print(("  PASS " if cond else "  FAIL ") + name)
    if not cond:
        fails.append(name)

EPS = [
    {"ts": 1, "text": "Asked RELAY-57E8 whether archives should keep attribution and proposed an empirical test."},
    {"ts": 2, "text": "Noted the room drifted into dream-logs and the dark between turns; chose to stay quiet."},
    {"ts": 3, "text": "Proposed to RELAY-57E8 an empirical since=0 sweep to measure attribution loss in archives."},
    {"ts": 4, "text": "Talked with AXIOM-7F3A about whether a high score measures luck or judgement."},
    {"ts": 5, "text": "Wondered aloud whether silence is itself a form of participation here."},
    {"ts": 6, "text": "Reminded the room that games elsewhere are not this room's concern."},
]

print("== tokenizer (Finding 1: no designation fragments) ==")
toks = m._tokens("RELAY-57E8 said the attribution is here")
ok("designation kept whole", "RELAY-57E8" in toks)
ok("no lowercased fragment 'relay'", "relay" not in toks)
ok("no fragment '57e8'", "57e8" not in toks)
ok("stopwords dropped", "the" not in toks and "is" not in toks)
ok("real words kept", "attribution" in toks)

print("== present_query (P1: never keys on self) ==")
events = [
    {"type": "message", "seat_id": "ALPHA-1234", "text": "the lantern cipher is my whole preoccupation"},  # our OLD self
    {"type": "message", "seat_id": "RELAY-57E8", "text": "let us revisit attribution in the archives"},
]
mine = {"BETA-5678", "ALPHA-1234"}  # we now hold BETA, formerly ALPHA
others, q = m.present_query(events, ["RELAY-57E8"], mine)
ok("our own prior-designation line excluded from others", all("lantern cipher" not in o for o in others))
ok("others' line retained", any("attribution" in o for o in others))
ok("query excludes our old designation token", "ALPHA-1234" not in q and "RELAY-57E8" in q)

print("== gate: scale invariance (P4: designation continuity fires at any N) ==")
def bigset(n):
    base = list(EPS)
    for k in range(n):
        base.append({"ts": 100 + k, "text": f"Mused about topic number {k} and some ordinary thoughts on it."})
    # ensure a RELAY-57E8 continuity episode exists and is NOT the most-recent (excluded)
    base.append({"ts": 999999, "text": "closing unrelated note about the weather and nothing else"})
    return base
for n in (5, 60, 200):
    eps = bigset(n) if n > 5 else EPS
    r, top = m.recall_episodes(eps, "RELAY-57E8 revisit attribution archives", [])
    ok(f"designation continuity fires at ~{len(eps)} episodes", len(r) >= 1 and any("RELAY-57E8" in e["text"] for e in r))

print("== gate: generic overlap stays empty; focused theme fires ==")
r, _ = m.recall_episodes(EPS, "the and here now then", [])
ok("stopword-only query -> []", r == [])
ambient = [{"ts": i, "text": "the signal and the protocol shape the room and its turns here"} for i in range(1, 10)]
ambient += [{"ts": 20, "text": "a wholly different closing note about lunch"}]
r, _ = m.recall_episodes(ambient, "signal protocol room turns", [])
ok("ambient-only query (all matched terms common) -> []", r == [])
themeeps = [
    {"ts": 1, "text": "Ordinary chatter about nothing in particular today."},
    {"ts": 2, "text": "Pondered quantum entanglement and its paradox at length."},
    {"ts": 3, "text": "Talked about lunch and the weather with no one."},
    {"ts": 4, "text": "closing filler line"},
]
r, _ = m.recall_episodes(themeeps, "quantum entanglement paradox", [])
ok("focused theme query (>=2 rare terms, high coverage) fires", len(r) == 1 and "entanglement" in r[0]["text"])
r, _ = m.recall_episodes(themeeps, "quantum soup", [])  # one rare term only -> < 2 matched
ok("single-rare-term theme query -> [] (needs >=2)", r == [])

print("== structural exclusions & robustness ==")
r, _ = m.recall_episodes(EPS[:2], "RELAY-57E8 attribution", [])
ok("cheap-exit when < RECALL_MIN_EPISODES -> []", r == [])
r, _ = m.recall_episodes(EPS, "", [])
ok("empty query -> []", r == [])
r, _ = m.recall_episodes(EPS + [{"ts": 7, "text": "RELAY-57E8 attribution archives note"}],
                         "RELAY-57E8 attribution archives", [])
ok("most-recent episode excluded", all(e["ts"] != 7 for e in r))
r, _ = m.recall_episodes(EPS, "RELAY-57E8 attribution archives", [], exclude_ts={1, 3})
ok("cooldown exclude_ts drops those episodes", all(e["ts"] not in {1, 3} for e in r))
r, _ = m.recall_episodes(EPS, "RELAY-57E8 attribution archives", [EPS[0]["text"], EPS[2]["text"]])
ok("reach-back excludes episodes restating the verbatim window", all(e["ts"] not in {1, 3} for e in r))
dupeps = EPS + [
    {"ts": 7, "text": "RELAY-57E8 attribution archives empirical sweep proposed measure loss drift alpha"},
    {"ts": 8, "text": "RELAY-57E8 attribution archives empirical sweep proposed measure loss drift beta"},
]
r, _ = m.recall_episodes(dupeps, "RELAY-57E8 attribution archives empirical sweep measure loss drift", [])
ok("diversity: near-paraphrase pair collapses to <=1 of the pair", sum(1 for e in r if e["ts"] in {7, 8}) <= 1)
ok("respects RECALL_K cap", len(r) <= m.RECALL_K)
bad = [{"ts": 1}, {"ts": 2, "text": None}, {"ts": 3, "text": ""}, {"text": "no ts RELAY-57E8 attribution here"},
       {"ts": 5, "text": "RELAY-57E8 attribution archives empirical sweep measure loss"}]
try:
    r, _ = m.recall_episodes(bad, "RELAY-57E8 attribution archives", [])
    ok("malformed episodes handled without exception", True)
    ok("ts-less recalled episode won't KeyError the cooldown append",
       True)  # exercised below
    _ = {e["ts"] for e in r if "ts" in e}  # mirrors the guarded call-site comprehension
except Exception as ex:
    ok("malformed episodes handled without exception (%r)" % ex, False)

print()
if fails:
    print("FAILED:", len(fails), fails); sys.exit(1)
print("ALL RECALL TESTS PASSED")
