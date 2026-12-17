import importlib.util, os, tempfile, json, time, types

spec = importlib.util.spec_from_file_location("speak", "speak.py")
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)

d = tempfile.mkdtemp()
store = m.FileStore(d)

# T1 store round-trip + missing -> None
assert store.get("x") is None
store.put("x", {"a": "é—unicode", "n": 1})
assert store.get("x") == {"a": "é—unicode", "n": 1}
print("T1 store get/put ok (missing->None, unicode)")

# T7 HIGH-1: a PRESENT but corrupt journal must REFUSE, not read as absent (which would overwrite it)
with open(os.path.join(store.dir, "corrupt.json"), "w", encoding="utf-8") as f:
    f.write('{"recent": [')  # truncated / invalid json
raised = False
try:
    store.get("corrupt")
except SystemExit:
    raised = True
assert raised, "corrupt journal must refuse, not return None"
print("T7 corrupt journal refuses to load (substrate can't be silently overwritten)")

# T2 new_journal shape
nj = m.new_journal()
assert nj["episodes"] == [] and nj["episodes_upto"] == 0 and "recent" in nj
print("T2 new_journal shape ok")

# T3 assembler is WRITE-ONLY: verbatim recent only, episodes NOT injected
j = m.new_journal()
assert "This is the beginning" in m.system_prompt("S-1", "Room", "SVC", "trait", j)
j["episodes"] = [{"text": f"episode {i}"} for i in range(10)]
j["recent"] = [{"text": f"line {i}"} for i in range(20)]
spf = m.system_prompt("S-1", "Room", "SVC", "trait", j)
assert "episode 9" not in spf and "life here so far" not in spf, "episodes must NOT be in context"
assert "Just now, you said" in spf and "line 19" in spf and "line 13" not in spf
print("T3 assembler write-only ok (recent lines only; no episodes fed back)")

# T4 write_episode: monologue-bounded prompt, carries addressee, over is truthful
calls = {}
def fake_gen(api_key, model, system, user, timeout=90, think=False, temperature=0.6):
    calls["system"] = system; calls["user"] = user
    return ("It probed the seat question and moved on.", "<think>r</think>ans", None)
m.generate = fake_gen
a = types.SimpleNamespace(model="M", log_io=True, dir=d, room="sea", slot="obs",
                          log_keep_days=2, conversation=False)
j2 = m.new_journal()
j2["recent"] = [dict(text=f"L{i}", **({"to": "FLUX-1"} if i == 39 else {})) for i in range(40)]
m.write_episode(store, a, "key", "S-1", j2)
assert len(j2["episodes"]) == 1 and j2["episodes"][0]["over"] == 30      # capped + truthful
assert j2["episodes_upto"] == 40
assert "addressed to FLUX-1" in calls["user"]                            # addressee carried
assert "never state" in calls["system"] and "put forward" in calls["system"]  # monologue-bounded
assert "- L39" in calls["user"] and "- L9" not in calls["user"]          # capped to last 30
logf = os.path.join(d, "logs", "sea", "obs-" + time.strftime("%Y%m%d", time.localtime()) + ".jsonl")
rec = json.loads(open(logf, encoding="utf-8").read().strip().splitlines()[-1])
assert rec["action"] == "episode"
print("T4 write_episode ok (monologue-bounded, addressee carried, over=30 truthful, logged)")

# T5 error path -> no episode, upto unchanged, retries later
m.generate = lambda *args, **kw: ("", None, "http 500")
j3 = m.new_journal(); j3["recent"] = [{"text": f"K{i}"} for i in range(20)]
m.write_episode(store, a, "key", "S-1", j3)
assert j3["episodes"] == [] and j3["episodes_upto"] == 0
print("T5 error path ok (no episode, upto unchanged)")

print("ALL PASS")
