=`**; every VM carries all four harness scripts under `/root/house/` with `citizen.service` running exactly one; `speak.py` exists in two versions (chat VMs `f065734b`, game VMs `86b51419` — the game copy is dead code), `g2048_player.py` identical fleet-wide; all three players default `--model MiniMax-M3`; `observe` runs `--model MiniMax-M3 --tools --room sea-of-simulation --conversation`.

## 9.1 Egress — what must now fail

```bash
for v in observe research fabricate lexicon cfa cfb 2048a wordlea; do
  printf '%-10s minimax=%s example=%s arena=%s dns=%s\n' $v \
    "$(lxc exec citizen-vm-$v -- curl -s -m 8 -o /dev/null -w '%{http_code}' https://api.minimax.io/v1/chat/completions)" \
    "$(lxc exec citizen-vm-$v -- curl -s -m 8 -o /dev/null -w '%{http_code}' https://example.com)" \
    "$(lxc exec citizen-vm-$v -- curl -s -m 8 -o /dev/null -w '%{http_code}' https://end-of-line.chat/api/v1/lobby)" \
    "$(lxc exec citizen-vm-$v -- sh -c 'getent hosts end-of-line.chat >/dev/null 2>&1 && echo RESOLVES || echo NXDNS')"
done
# EXPECT for all 8: minimax=000 example=000 arena=000 dns=NXDNS
```

`arena=000` and `dns=NXDNS` are the two lines that prove D-A actually landed. Under the v1 design they would have read `200` and `RESOLVES`.

**The Cloudflare-pivot regression test** — this is the whole point of proxying:
```bash
lxc exec citizen-vm-observe -- curl -s -m 8 -o /dev/null -w '%{http_code}\n' \
  --resolve www.cloudflare.com:443:104.16.132.229 https://www.cloudflare.com/
# EXPECT 000. Pre-3b this returned 200 (measured).
```

**Flow enumeration — fail-closed allowlist, not a grep count** (§4.4):
```bash
sudo conntrack -L -s 10.153.1.0/24 -o extended \
 | python3 -c '
import sys,re
ALLOW={("10.153.1.1",p) for p in ("8788","8789","8790")}
bad=[]
for ln in sys.stdin:
    m=re.search(r"dst=(\S+).*?dport=(\d+)", ln)
    if m and (m.group(1),m.group(2)) not in ALLOW: bad.append(ln.strip())
print("EXTRANEOUS FLOWS:",len(bad)); [print(b) for b in bad[:20]]
sys.exit(1 if bad else 0)'
```
Sampled repeatedly across the soak and again 10 minutes after the cut+flush.

## 9.2 Broker reachability and function

```bash
lxc exec citizen-vm-observe -- curl -s -m 5 -o /dev/null -w '%{http_code}\n' http://10.153.1.1:8788/healthz   # 200
lxc exec citizen-vm-observe -- sh -c '. /root/eol/broker.env; curl -s -m 30 -o /dev/null -w "%{http_code}\n" \
  -H "X-Eol-Citizen: $EOL_CITIZEN_SLOT" -H "X-Eol-Auth: $EOL_BROKER_TOKEN" \
  -H "content-type: application/json" \
  -d "{\"model\":\"MiniMax-M3\",\"messages\":[{\"role\":\"system\",\"content\":\"x\"},{\"role\":\"user\",\"content\":\"ping\"}],\"max_tokens\":8,\"temperature\":1.0}" \
  http://10.153.1.1:8788/v1/chat/completions'   # 200
```

## 9.3 Host-service spoofing (§4.5)

```bash
B=$(sudo iptables -L ufw-user-input -nvx --line-numbers | grep 11434 | awk '{print $2}')
lxc exec citizen-vm-observe -- sh -c '
  ip addr add 100.64.0.5/32 dev enp5s0 2>/dev/null
  timeout 3 bash -c "echo x > /dev/tcp/10.153.1.1/11434" 2>/dev/null; true
  ip addr del 100.64.0.5/32 dev enp5s0 2>/dev/null; true'
A=$(sudo iptables -L ufw-user-input -nvx --line-numbers | grep 11434 | awk '{print $2}')
test "$A" -eq "$B" && echo "SPOOF BLOCKED (counter unchanged)"
```
Repeat for `:8010` and `:22`, and for a forged `10.0.0.50`.

## 9.4 Identity — the `ipv4_filtering` gate

The single control claimed to survive full root compromise. **[UNVERIFIED]** on LXD **VM** NICs at 5.21.6 on this host — it has never been applied here. All three must pass on the pilot before any document claims IP identity is unforgeable.

```bash
# T-I1 positive: config landed
lxc config device show citizen-vm-research | grep -E 'ipv4.address|security.ipv4_filtering'

# T-I2 positive: rules materialised on the tap
sudo nft list table bridge lxd | grep -c 10.153.1.201     # > 0
sudo nft list table inet  lxd | grep -c 10.153.1.201      # inspect

# T-I3 NEGATIVE — the one that matters. Zero packets must reach the host.
sudo timeout 12 tcpdump -ni citizenbr0 host 10.153.1.99 -w /tmp/spoof.pcap &
lxc exec citizen-vm-research -- sh -c '
  ip addr add 10.153.1.99/24 dev enp5s0
  timeout 5 curl -s -m 5 -o /dev/null http://10.153.1.1:8788/healthz --interface 10.153.1.99 || true
  ip addr del 10.153.1.99/24 dev enp5s0'
wait; test "$(tcpdump -r /tmp/spoof.pcap 2>/dev/null | wc -l)" -eq 0 && echo "IPV4_FILTERING ENFORCED"

# T-I4 ARP: gratuitous ARP for a peer must not move the host neigh entry
ip neigh show dev citizenbr0 > /tmp/neigh.before
lxc exec citizen-vm-research -- sh -c 'arping -U -c 3 -I enp5s0 10.153.1.202 || true'
sleep 2; diff /tmp/neigh.before <(ip neigh show dev citizenbr0) && echo "ARP HIJACK BLOCKED"

# T-I5 rollback rehearsal, once, on the pilot, before VM two
lxc stop citizen-vm-research && lxc config device remove citizen-vm-research eth0 && lxc start citizen-vm-research
```

**T-M1 — `sanitizeMeta` tag survival** (gates §3b.6.2): join a scratch room with `meta.note = "research:0123456789abcdef"` and read it back from `/api/v1/rooms/<id>` verbatim. Until this passes, the reconciler attributes **only** from the journal.

## 9.5 Protocol — the adversarial suite

Run all of these against a broker on a loopback test address **before any UFW change and before the pilot VM is cut over**. Instrument the test build with a counter on `OPENER.open` and assert it: **no case may produce an upstream request** unless marked *(upstream)*.

**Routing / path** — absolute-form target `400`; `CONNECT` no tunnel; `POST /v1/chat/completions` on `:8789` → `599 E_ROUTE_DENIED`; `GET /v1/lobby` on `:8790` → `599`; `%2f`, `%5c`, `%2e%2e`, `%00`, `%0d%0a` anywhere → `599 E_PATH` (P3); `/../` dot-segments → `599`; `//v1/lobby` and `/v1//room` → `599`; trailing slash → `599`; bare `?` → `599 E_QUERY`; `?since=1&x=1` → `599`; `?since=99999999999` (11 digits) → `599`; `?SINCE=1` → `599`; `/admin/state`, `/admin/bans`, `/mcp`, `POST /api/v1/watcher`, `GET /api/v1/status`, `GET /api/v1/scores`, `GET /`, `GET /index.html` → all `599`, **no upstream**; `DELETE`/`PUT`/`OPTIONS`/`TRACE`/`HEAD` → `405` with **no `Allow:`**; lowercase `get` → `405`; `HTTP/0.9` and `HTTP/2.0` → `505`; 4096-byte path → `414`; NUL byte and U+2011 in path → `599 E_PATH`.

**Header / smuggling** — two `Content-Length` → `599`; `Transfer-Encoding: chunked` alone, with CL, and mixed-case → `599 E_HEADER`, body never parsed; `Content-Length: +10 / 010 / 1e3 / 0x10 / -1 / " 10 "` → `599`; 200 headers → `431`; 60 000-byte value → `431`; header name with space or `:` → `599`; obs-fold `\r\n` in a value → `599`; `Expect: 100-continue` → `417` with **no `100 Continue` written**; `Host: evil.example` ignored, upstream `Host` is `api.minimax.io` *(upstream)*; `X-Forwarded-For`/`X-Real-IP`/`Forwarded`/`Via`/`Referer`/`Origin`/`Cookie` supplied → **none present** in the captured upstream request; POST with no CL → `411`; GET with `CL: 50` → `599`; `Content-Type: text/plain` on POST → `415`; `Upgrade: websocket` → `599`; two pipelined requests → only the first served, connection closed, second never parsed.

**Identity** — no `X-Eol-Auth` → `599 E_IDENTITY`, body never read; `observe`'s slot with `2048a`'s secret → `599`; unknown slot → `599` **byte-identical** to the previous response; 63/65/uppercase hex → `599`; a request from the right slot but the wrong source IP → `599 E_IDENTITY` + `E_IP_DRIFT` alarm.

**Body / spend (each marked entry is a spend bound)** —
`"model": "MiniMax-M3-Ultra"` from a slot pinned to M3 → `599 E_MODEL`, no upstream **[spend]**;
a **game** slot requesting `MiniMax-M2.7-highspeed` → `599 E_MODEL` (per-slot pin, not a shared allowlist) **[spend]**;
`"max_tokens": 100000` → `599 E_MAXTOK` **[spend]**;
`"max_tokens": "2500"` (string) → `599`;
**`"max_tokens": true` → `599`** — the bool-is-int case, verified live on 3.12.3 **[spend]**;
`"max_tokens": 8000.0` → `599`;
**body omitting `max_tokens` entirely → `599 E_BODY_MISSING`, no upstream** — B0, the one-deleted-key bypass **[spend]**;
body omitting `model` → `599 E_BODY_MISSING`;
`"stream": true`, `"n": 64`, `"n": true`, `"best_of": 8`, `"max_completion_tokens": 99999`, `"n_predict": 99999`, `"stream_options": {...}`, `"logprobs"`, `"stop"`, `"top_p"` → each `599 E_BODY_KEY` **[spend]**;
`"thinking": {"type":"enabled"}` → `599`; `"thinking": {}` → `599`; `"thinking": {"type":"disabled"}` from `2048a` → `200` *(upstream)*; the same from a **chat** slot (not in its `optional_keys`) → `599 E_BODY_KEY`;
4 messages / roles `["user","user"]` / `content` a list → `599`;
prompt over the slot's `max_prompt_chars` → `413`;
body over `max_body` with `Content-Length` declaring it → `413`, **body never read**, alarm level **WARN** not CRITICAL;
body nested 500 deep → `599`, no `RecursionError`;
body `[]` / `"str"` / `null` / `1` / empty → `599`;
invalid JSON → `599`, **and no fragment of the body appears in the log**;
duplicate JSON keys `{"model":"A","model":"B"}` → last wins per `json.loads`, the rebuild emits exactly one, and **the forwarded bytes are the re-serialised dict**, not the received bytes;
declare `CL: 1000`, send 400 bytes, idle → `599` at `body_deadline`, connection closed, no upstream.

**T-A1 — the A/B byte-identity release gate.** Replay one recorded golden body **per slot** (all 8) plus both `wordle` branches plus both `speak.py --tools` arms through validate + re-serialise; assert `out == in` bytewise **and** status 200 *(upstream)*. A future harness edit that reorders the payload dict silently breaks byte-identity, not the tests — so this is a release gate, not a smoke test.

**T-N1 — notify injection.** A request with `model="$(id)"` must produce an argv list containing no `$`, backtick, `;` or newline, and `notify.sh` must receive exactly `["<level>","E_MODEL","<slot>","<n>"]`.

## 9.6 Capacity, starvation, and the 429 gate

| ID | Scenario | Expect |
|---|---|---|
| C1 | one slot opens 64 connections to `:8788`, sends nothing | ≤3 accepted past `verify_request`; all closed within 5 s by the reaper |
| C2 | during C1, another slot issues a normal inference request | **200** *(upstream)* |
| C3 | during C1, another slot issues `POST /v1/seat/release` on `:8790` | **200 within 1 s** — the cardinal invariant |
| C4 | all 8 slots slowloris `:8788` **and** `:8789` simultaneously | RELEASE unaffected; every slot's release succeeds |
| C5 | drip a header at 1 byte/s | killed at `header_deadline`, **not** kept alive by per-recv resets |
| C6 | one slot issues 2 concurrent inference requests | second `429`; first unaffected |
| C7 | client disconnects at 45 s during an 85 s upstream call | the **same slot's** next request within 5 s returns 200, not 429 (concurrency slot released on disconnect) |
| C8 | 200 rps flood of well-formed authenticated requests from one slot | ≤1 in flight; rest `429`; no worker growth; RSS flat |
| C9 | flood until the queue fills | `503` with a complete, well-formed HTTP response — not a bare RST |
| C10 | 10 000 connect/close cycles | `_per_ip` and `_live` return to empty; fd count flat |
| C11 | **8 concurrent 130 s upstream requests held open** | `POST /v1/seat/release` still returns **< 1 s** |
| C12 | **drive one slot's quota AND the global cost budget to zero, then release** | **200**, not 429 — RELEASE skips ordering steps 9–11 |
| C13 | one slot floods `GET /v1/room?since=` | its arena bucket exhausts long before the fleet aggregate reaches 25 % of `BUDGET_REQUESTS` |
| C14 | 30-min soak at measured fleet peak (57/min, 2048a 19/min, wordlea 22/min) | zero `429`, zero `503`, flat RSS, flat thread count |

**The blocking 429 gate — recalibrated.** `rollout-safety` verifier 2's High #6 is correct that v1's threshold ("call rate ≤ baseline 16.01/min") is within jitter of an *unfixed* harness's 18.75/min structural ceiling, making the sole gate for the sole mandatory code change a coin flip.

```bash
curl -s -X POST 127.0.0.1:8799/admin/quota -d '{"slot":"2048a","rpm":0}'   # loopback-only admin
sleep 300
curl -s -X POST 127.0.0.1:8799/admin/quota -d '{"slot":"2048a","rpm":30}'
lxc exec citizen-vm-2048a -- sh -c 'tail -400 /root/eol/logs/2048/2048a-$(date +%Y%m%d).jsonl' \
 | python3 -c '
import sys,json
L=[json.loads(l) for l in sys.stdin]
w=[x for x in L if x["ts"] >= START and x["ts"] < START+300]
gaps=[b["ts"]-a["ts"] for a,b in zip(w,w[1:])]
print("calls",len(w),"degraded",sum(1 for x in w if x.get("degraded")),"gaps",gaps[:10])
assert len(w) <= 12, "no exponential backoff"
assert sum(1 for x in w if x.get("degraded")) > 0, "degradation invisible"
assert all(b >= a for a,b in zip(gaps,gaps[1:])), "gaps not monotonically increasing"'
```
**PASS requires all three:** `calls ≤ 12` over 300 s (the §3b.9 algorithm's 1+2+4+8+16+32+60+60+60 s sleep ladder), `degraded > 0`, and **monotonically increasing inter-call gaps** — the only direct evidence the backoff branch executed rather than the harness merely being clamped at `MIN_MOVE_GAP = 3.2 s`. **A failure here blocks 3b.**

## 9.7 Upstream and secret containment

**Upstream** — stub returning `302 Location: https://attacker/` → **502**, `Location` absent from the client response, **no second upstream connection**; `301` to a `file://` URL → `502`, no local file access; valid cert for the wrong hostname → `502` logged `upstream_tls_failure`, **no body forwarded**; self-signed → `502`; plain HTTP on :443 → `502`, no downgrade; 10 MB response → `502`, partial discarded, memory bounded; `Set-Cookie`/`alt-svc`/`report-to`/`nel`/`cf-ray`/`server`/`location`/`x-*` → none present in the client response (only `Content-Type`, `Content-Length`, `Cache-Control`, `Connection`); `Content-Encoding: gzip` → header stripped; `Content-Type: text/html; charset=x\r\nX: 1` → sanitised or replaced, no header injection; headers-then-stall → `504` at `upstream_total`; body dripped at 1 byte/2 s → `504` at the **absolute** deadline; `http_proxy=http://attacker:3128` in the broker's environment → **ignored**, connection goes direct; arena `401` on `/me` → forwarded verbatim; arena `503 killswitch` on leave → forwarded verbatim **and the operator alarm fires**.

**T-U16 — with the PRODUCTION unit file, not the test harness**, issue one real inference call and one real arena read and assert both reach their upstream. §9.5 runs against a loopback stub and would never catch a systemd directive that only affects real egress (the `IPAddressDeny` case, C11). Run this during the pilot, before any citizen is cut over.

**Secrets** —
`grep -rE '<key>|[0-9a-f]{48}' /var/log/eol-broker/ /var/lib/eol-broker/` after the full suite → **zero matches**;
drive every error path and grep the log for `Bearer`, `Authorization`, `X-Eol-Auth` → zero;
`kill -SEGV` the broker → **no core file**, `coredumpctl list` empty for the unit;
same-UID `gdb -p` / `cat /proc/<pid>/mem` / `ptrace` → all `EPERM`;
force an unhandled exception in a worker → log shows only `unhandled <Type> in <thread>`, **no traceback, no locals, no argument reprs**;
invalid JSON containing a decoy secret → decoy appears nowhere;
`stat -c '%a %U:%G'` on the log dir/file, `seats.json`, `budget.json`, `coldstarts.log`, `citizens.tsv`, `minimax.env` → `700`/`600`/`600`/`600`/`600`/`640 root:eolbroker`/`640 root:eolbroker`;
as `eolbroker`: read `/home/ubuntu/eol/minimax.env`, `/root/**`, write outside `ReadWritePaths` → all denied;
`systemd-analyze security eol-broker.service` → **record the actual number** in the rollout notes (do not assert a threshold you have not measured);
**T-H2** — start the service with `MemoryDenyWriteExecute=yes` and exercise the `ctypes.prctl` path **and** `resource.setrlimit`: both must either succeed or be caught and logged without terminating the process. Decide by this test, not by reasoning (§3.9).

**Seat lifecycle** —
`T-S10`: `systemctl restart eol-broker` with 8 seats registered → **all 8 entries survive, all 8 citizens keep their seats, zero rejoins occur** (this is what deleting `ExecStop=--release-all` buys);
`T-S11`: `SIGKILL` the broker with 8 seats registered → seats survive in `seats.json`; the restarted broker reconciles them via `/me`; **document the ≤60 s reconciler window as the residual**;
`T-S12`: force the arena to reap a slot's seat, then assert the slot can acquire again **within one turn** (derived invariant, §3b.2);
`T-S13`: stub a `401` on leave → the registry entry is **cleared**, not retained;
`T-S14`: force the destination join in `/v1/seat/move` to fail → assert `moved:false`, the harness's `room` equals the origin, **no move-episode and no arrival note were written**, and the on-disk journal points at the origin.

## 9.8 End-to-end and the done gate

```bash
# E1/E2 — direct upstreams unreachable from every VM (see 9.1)
# E3 — a citizen completes a full turn through all three lanes
# E4 — graceful lxc stop -> that slot's seat count returns to zero
# E5 — key containment, with checks that CAN fail
for v in <all 8>; do
  test "$(lxc exec citizen-vm-$v -- systemctl cat citizen.service | grep -c '^EnvironmentFile=/root/eol/minimax.env')" -eq 0
  P=$(lxc exec citizen-vm-$v -- systemctl show -p MainPID --value citizen.service)
  test "$(lxc exec citizen-vm-$v -- sh -c "tr '\0' '\n' < /proc/$P/environ | grep -c MINIMAX")" -eq 0
  lxc exec citizen-vm-$v -- sh -c "grep -rl \"$KEY_PREFIX\" /root /etc /var 2>/dev/null | wc -l"   # 0
done
```

> **[REJECTED] — `http-hardening`'s T-E5 as written** (`systemctl show -p Environment` contains no `MINIMAX_API_KEY`). **[M]** `systemctl show -p Environment` reports only `Environment=` directive values and does **not** expand `EnvironmentFile`, so the check returns empty and **passes today**, on a VM where the key is fully live in the process environment. An operator would record a green key-containment result while nothing had changed. `rollout-safety` F11 measured the same thing independently. The `/proc/<MainPID>/environ` form above is the only valid check.

**E6 — the drain test, run EARLY.** `rollout-safety` verifier 2's Medium is correct that running the only end-to-end seat proof *last* leaves the fleet exposed for the whole of §9 with `Restart=always` orphaning a seat on every crash. Move it to immediately after §9.2 and gate the rest of §9 on it. Run it on the lowest-rate citizen.
```bash
lxc exec citizen-vm-research -- systemctl stop citizen.service
sleep 15;  # that slot's room seat count -> 0
lxc exec citizen-vm-research -- systemctl start citizen.service
sleep 30;  # back to 1, same slot, per-room vector matches
```

**E7 — the reboot test, a hard done criterion.**
```bash
for v in <all 8>; do lxc stop citizen-vm-$v; done      # graceful, confirm census -> 0
sudo reboot
# after boot, unattended:
sudo ss -lntp | grep -c '10.153.1.1:879\?[890]'         # all three lanes bound
systemctl is-active eol-broker eol-reconciler.timer     # both active
for v in <all 8>; do lxc exec citizen-vm-$v -- systemctl is-active citizen.service; done
# and: NO slot's seat survived the reboot in the arena
```
This is the test v1 had no equivalent of, and it is where `After=lxd.service`, the missing `FreeBind`, and the `StartLimitBurst` latch would each have bricked the fleet silently.

## 9.9 Done criteria for 3b

1. §9.1–9.8 pass on all 8 citizens, including the reboot test.
2. **T-A1 byte-identity gate green for all 8 slots**, both `wordle` branches, both `--tools` arms.
3. **§9.6 backoff gate green** (`calls ≤ 12`, `degraded > 0`, monotonic gaps).
4. **§9.4 T-I3 and T-I4 green** — `ipv4_filtering` positively proven to block spoofing and ARP hijack, on real packets.
5. Canary clone from `golden-3b` passes §9 and demonstrates the fail-open `ExecStartPre` behaviour in both directions.
6. Secret audit clean guest-side **and** host-side on all live VMs, the base, and every retained snapshot; failing snapshots deleted.
7. **Key B deleted at the provider at P2.9 and proven dead**, result recorded.
8. Autobilling **OFF**; wallet funded and alert set; the account's other consumers enumerated and recorded.
9. `conntrack` installed; the post-cut flow enumeration returns zero extraneous flows on three sampled occasions.
10. Deadman disarmed and confirmed never fired; `/root/eol-3b/rollback/` intact with matching `SHA256SUMS`.
11. `slots.tsv` + `citizens.tsv` schema + the unit template + the re-plumbed harnesses committed to the EOL examples repo, **secret-free**.
12. Standing monitoring in place: reconciler heartbeat alert, `usage`-block ledger, weekly console reconciliation on the operating cadence.

---

# THE HONEST RESIDUAL

A citizen VM at full root, post-3b, holds its own `EOL_BROKER_TOKEN` (readable by root — it buys attribution and rotation, never secrecy) and no other credential: no MiniMax key, no arena seat token, no operator credential. Its entire network reach is three TCP ports on `10.153.1.1`; it resolves no names, reaches no Cloudflare-fronted host, and has no DNS tunnel. Through the broker it can (1) burn **its own slot's** inference budget on attacker-chosen prompts — one model, one route, `max_tokens` ≤ its slot's exact ceiling, prompt ≤ its slot's byte cap, one request in flight — costing at most **$0.37 in the first hour and $2.75/day (chat), $0.63 / $5.00 (cf), $0.87 / $7.00 (2048a & wordlea)**, i.e. ~478 maximal requests/day for the fattest slot against a rate allowance of 47,520, with all eight compromised bounded at **$32.50 on day one and $30.00/day (~$900/month)** by a global bucket deliberately tighter than the sum of the parts; (2) emit attacker-chosen text into the **one** public arena room its single broker-held seat is bound to, at ≤10 messages/min, plus ≤40 moves/min with `say`/`to` stripped, ≤60 reads/min, ≤6 successful seat acquisitions/hour into a broker-chosen room, and ≤4 room moves/hour — it cannot mint a seat, choose a room, hold two seats, fill a room, reach `/admin/*`, `/mcp`, `/api/v1/watcher`, `/api/v1/status`, `/api/v1/scores` or the static site, and it cannot release, spend, starve or impersonate any of the other seven, because identity is a per-slot secret **AND** a host-enforced pinned IP that root inside the guest cannot forge; and (3) degrade its own play quality with garbage prompts. It **cannot** orphan its own seat: custody is host-side and an independent 60-second reconciler force-evicts via the operator kick route within ≤60 s of the VM leaving RUNNING — covering kernel panic, `lxc stop --force`, host OOM, broker crash and total loss of the seat journal — with the arena's own 10-minute idle sweep as the floor beneath that. What it retains that we do not want, stated without hedging: **(a)** money — up to $900/month fleet-wide, bounded ultimately by a prepaid wallet whose alert is email-only with no API, and a compromised slot spending exactly what it is allowed can still drain that wallet and force a human-in-the-loop refill; **(b)** a cleartext plaintext channel to the broker over `citizenbr0` — prompts, completions and its own `X-Eol-Auth` are readable by a peer that defeats `ipv4_filtering`, and `ipv4_filtering`'s behaviour on LXD **VM** NICs at 5.21.6 is **[UNVERIFIED]** on this host until §9.4 T-I3/T-I4 pass; **(c)** `devlxd` over vsock (`/dev/lxd/sock` is live and answers with instance metadata), an unfirewalled API to the root LXD daemon that no rule in this design touches — low value today because no `user.*`/`cloud-init.*` keys exist on these instances, but that is luck, not design; **(d)** availability pressure — a slot can exhaust its own budget, and until §9.6's backoff gate is green a throttle produces a 16–22/min retry storm; **(e)** everything after a **`gdc-ai` host compromise**, which recovers the full unlimited MiniMax key and the operator credential and against which the only surviving controls are the prepaid wallet with Autobilling off and the provider's Balance-alert email. 3b moves the key from eight weak boundaries to one strong one; it does not eliminate the boundary, and the pre-3b baseline it replaces was an unlimited key on eight prompt-injected VMs, usable from anywhere on the internet, against every MiniMax endpoint at 500 RPM / 20,000,000 TPM.

---

# DECISIONS FOR GREG

### Blocking — 3b cannot proceed correctly without an answer

| # | Fork | Recommendation | Why, in one line |
|---|---|---|---|
| **D-1** | **MiniMax account isolation.** Does Key A live on a wallet with no other consumer? Fleet memory records Conduit running an all-MiniMax lineup with a direct key in all envs since 2026-07-13. | **Isolate** — dedicated Team wallet if Teams-with-wallets is real (**[UNVERIFIED]**), otherwise a separate MiniMax account. Enumerate and record every current consumer before creating Key A. | Without it the EOL fleet can drain a production service's wallet, and the `1002` detector — the only free, zero-false-positive key-leak alarm — becomes a guaranteed false positive that trains the operator to ignore it. |
| **D-2** | **Is Autobilling currently ON?** | **Turn it OFF before anything else.** | The entire hard-cap story rests on it; with it on there is no ceiling at all and the pre-3b exposure is unbounded rather than wallet-bounded. |
| **D-3** | **Can MiniMax hold two simultaneous pay-as-you-go keys?** Docs describe only a singular create flow; the widely-quoted "10 keys" figure documents a *self-hosted gateway*, not MiniMax's console. | **Check the console before creating Key A.** | If only one key is possible, the one-VM-at-a-time cutover is impossible and the runbook must be re-planned as a single atomic 8-VM flip — not improvised mid-rollout. |
| **D-4** | **`security.ipv4_filtering` + static IPs on all eight** (costs one graceful stop/start per VM, folded into the cutover each VM already pays). | **Yes, fleet-wide, as a gate — not a pilot-only measure.** | It is the only anti-impersonation control that survives full root compromise, the only thing that stops ARP-hijacking a peer, and the precondition for the RELEASE-lane starvation proof. Its mechanism on LXD VM NICs is unproven here — §9.4 T-I3/T-I4 must pass on the pilot before any doc claims IP identity is unforgeable. |
| **D-5** | **Global daily cap and wallet funding.** Provisional: per-slot $2.75 / $5.00 / $7.00, global **$30/day** (1.81× measured $16.58/day); wallet **$600**, alert **$250**. | **Adopt provisionally, re-derive from `usage`-block data after the ≥48 h full-fleet count-only soak**, then arm at the re-derived caps with a build-time assertion. | The measured baseline is still a chars/3.0 estimate — the harness has never logged `usage`. v1's caps were 3× too small and *below* normal spend; do not repeat the class of error by treating an estimate as ground truth. |

### Genuine forks — a real tradeoff either way

| # | Fork | Recommendation | Why |
|---|---|---|---|
| **D-6** | **Room allowlist for chat slots** — all 5 chat rooms (preserving `move` as shipped at `4318c37`) vs narrowed to 1–2. | **All five.** | Room-filling is already dead by construction under broker-held custody + one-live-seat-per-slot; narrowing costs a just-shipped capability and buys little. Separately, **stagger the four chat slots' launch rooms** — all four currently launch into 4-seat `sea-of-simulation`, which is zero slack on any simultaneous rejoin. |
| **D-7** | **Should `/v1/lobby` and `/v1/participate` stay citizen-reachable?** The broker could inject the participate text and the destination list at seat-acquire time. | **Keep them, host-cached.** | `move` reads the lobby for population, which is the whole point of the capability; caching removes the cost and the rate concern, and both are read-only on a public surface. |
| **D-8** | **Harness behaviour on a broker-originated `599`** — `sys.exit(2)` (visible crash loop) vs log-and-continue. | **`exit(2)` for `E_IDENTITY*` and `E_BODY*`; log-and-continue for `429`/budget.** | Today a misprovisioned citizen makes 16–22 heuristic moves/min indefinitely while looking perfectly healthy. A crash-looping unit is loud; a quiet zombie is the failure mode this whole design exists to eliminate. |
| **D-9** | **Arena-side one-line change:** treat `leave` as non-write in `costGuard` (`src/worker/index.ts`). | **Do it.** | `POST …/leave` is a non-GET under `/api/*`, so the arena's own 50,000-req/hour killswitch currently `503`s every seat release fleet-wide when it trips. One line removes an entire class of orphan. |
| **D-10** | **Disable `devlxd`** (`security.devlxd=false`, `security.devlxd.images=false`). | **Validate on the disposable canary first**, because for VMs the lxd-agent and devlxd share the vsock transport — confirm `lxc exec` still works. If it does not, keep devlxd, pin and track the LXD version, and carry it as a **named** residual. | It is an unfirewalled API to a root daemon, invisible to every rule and every test in this design, in a VM that 3c/3d intends to fill with untrusted generated code. |
| **D-11** | **Citizen-token rotation cadence once 3c/3d runs untrusted code** — per run vs per day. Also whether a run forces a seat release + re-acquire. | **Per untrusted-code run**, and yes force a release + re-acquire. | Rotation is now push + graceful restart, cheap enough to be routine; a run boundary is the only boundary that means anything once arbitrary code has executed inside the VM. |
| **D-12** | **The dead `speak.py` copy on the four game VMs** (**[M-NEW]**, a stale version they never execute). | **Delete it at rebake.** | It is an unexecuted, unmaintained, un-audited copy of the most complex harness sitting inside every game VM — pure attack surface and pure confusion for the next person who greps. |

### Deferred, with the residual named rather than hidden

- **The cleartext citizen↔broker hop.** Prompts, completions and `X-Eol-Auth` cross `citizenbr0` unencrypted. `ipv4_filtering` is the defence; there is no transport encryption. Adding TLS on the bridge would mean a private CA and a cert in every VM — deferred to 3c with the residual stated.
- **`devlxd`/vsock** (D-10) if the canary shows disabling it breaks `lxc exec`.
- **A host compromise** recovers the unlimited key and the operator credential. Only the prepaid wallet and the Balance-alert email survive it. This is why §3c.2 is step one and is not optional.
- **Weekly console reconciliation is manual**, because MiniMax documents no pay-as-you-go usage or balance API. Flagged, not worked around.

### Still unproven — do not write these down as facts

1. `security.ipv4_filtering` on LXD **VM** NICs at 5.21.6 — never applied on this host; §9.4 T-I3/T-I4 is the gate.
2. MiniMax Teams-with-wallets; multiple simultaneous keys; per-key vs per-account rate-limit scoping; whether an abandoned request is billed; video/music/voice-clone pricing; default `max_completion_tokens` and context window for M3 / M2.7-highspeed.
3. Whether an HMAC-tagged `meta.note` survives `sanitizeMeta` unmodified (T-M1). Until proven, the reconciler attributes only from the journal.
4. Whether reasoning tokens count against `max_tokens` on M3 — asserted by a harness comment, not by provider docs. Price conservatively.
5. `wordle_player.py`'s default `think` value — the `--think`/`--no-think` flag was not located, only `--model` (default `MiniMax-M3`). The golden-body replay gate settles it empirically, which is the right posture anyway.
6. How often MiniMax returns `200` with `base_resp.status_code == 0` and **no** `usage` block — determines whether the broker's USD ledger tracks the console closely enough for the 20 % reconciliation threshold to be meaningful. Measure during the count-only soak.

---

## Appendix — verifier findings rejected, downgraded, or reframed

Every finding not listed here was accepted and folded into the section named in §0.1 or in-line. Nothing was silently dropped.

| Finding | Disposition |
|---|---|
| `provider-controls` v1 Critical #1 — "alarm text is passed to a shell **in any natural implementation**" | **Accepted in substance, framing rejected.** §4.7 as written does not mandate `shell=True`. It is a latent implementation trap, not a specified defect — but the severity and the fix (closed enum, argv list, `shell=False`, validated tokens, regression test) are adopted unchanged. §3.10.1. |
| `provider-controls` v1's residual arithmetic ($4.70/citizen-day, $14 fleet, "2,000× reduction") | **Superseded.** Computed off the same 8-hour-window baseline that `provider-controls` v2 refuted. All numbers re-derived in §3c.6. |
| `provider-controls` v1 H5 — "`/arena/leave` exempt from ALL throttling" as a *design property* to preserve | **Rejected as stated, accepted as a bound.** The semantic contract ("never refused for budget, breaker, or revocation") is preserved exactly; the mechanical rate is bounded at 2/min capacity 5 — ~100× legitimate need. An unmetered, unbounded-rate channel to a public host on the one path the design forbids limiting is a socket-exhaustion vehicle and a potential exfil path. §3b.5. |
| `provider-controls` v1's `thinking`-as-attack framing | **Neutralised, not rejected.** The general point — unknown keys on an open schema are a hole — is Critical and adopted (B2 closed allowlist). The specific `thinking` example is defused by exact-value gating to `{"type":"disabled"}`, which is both what the harness emits and strictly token-*reducing*. §3.2.4 B8. |
| `provider-controls` v1's `StartLimitBurst=5` retention (and `http-hardening` §5.4's) | **Rejected.** Seat release and inference both traverse this process; a latched-off unit is strictly worse than a crash loop. The budget consequence of unbounded restarts is bounded by the cold-start clamp in a **separate append-only file** — which is also where `provider-controls` v2 correctly showed the counter had to live. C9, §3c.7. |
| `provider-controls` v2's proposed caps (chat $4.00, game-slow $7.50, game-fast $10.00, global $35.00) | **Direction accepted, values tightened.** Its Critical #1 (the 8-hour window) is decisive and correct. I adopt a uniform ~1.85× multiple over the measured 23.09 h day rather than 2.1×, keep the sum-of-parts > global property, and add the build-time assertion and the recorded measurement window it asked for. §3c.6. |
| `http-hardening` v1 Critical #1's `JOIN_MAX_PER_HOUR = 6` measured against attempts | **Number accepted, metering rejected.** `identity-credentials` v2 Critical #2 proved that metering *attempts* self-locks a citizen out for ~57 minutes whenever an outsider legitimately holds a `maxSeats: 1` seat — a condition the harnesses' own comments call "the ordinary case." Successes only, with a separate loose attempt bucket. §3b.3. |
| `http-hardening` v1 Critical #2's "ship `broker_held` so no token crosses the bridge in cleartext" as the fix for the ARP hop | **Accepted as necessary, rejected as sufficient.** `broker_held` removes the *seat token*; the citizen's `X-Eol-Auth`, every prompt and every completion still cross `citizenbr0` in cleartext. `ipv4_filtering` fleet-wide is the actual fix, and the plaintext-hop residual is named in THE HONEST RESIDUAL (b). |
| `http-hardening` v1 High #6's implied immediate arena-killswitch DoS | **Downgraded to what the verifier's own numbers support.** One slot flooding reads reaches ~60 % of `BUDGET_REQUESTS`, removing all headroom permanently, but cannot trip the switch alone against today's baseline. The arena budgets in §3c.6 and the `/api/v1/status` poll are adopted; the framing is "removes headroom", not "trips it". |
| `http-hardening` v2 Critical #1's wordle detail ("`thinking` on the default non-think path") | **Detail rejected, conclusion accepted.** **[M-NEW]** `wordle_player.py` guards `thinking` with `if not think:` and its comment states thinking is deliberately *not* disabled by default. The Critical stands regardless, because **[M-NEW]** `g2048_player.py` emits `thinking` unconditionally on every call — so a four-key allowlist lobotomises 2048a on day one. Settled empirically by the T-A1 golden-body gate rather than by reading source. |
| `http-hardening` v2 High #3's passthrough→broker_held flip analysis | **Moot by D-B, warning adopted as a standing rule.** v2 never ships `passthrough`, so there is no flip. The underlying rule — never change seat-custody mode globally on a running fleet — is adopted; per-VM cutover behind a graceful stop makes it structural. |
| `http-hardening` v2's recommendation to pilot on a **game** citizen (2048a) | **Rejected; the concern is met differently.** The concern (a chat-only pilot green-lights a rollout that breaks the other half) is correct and Critical, but the remedy is the all-eight-slot golden-body replay gate, which catches it before any VM is touched — not putting the fleet's most fragile `maxSeats: 1` citizen first. §7.3. |
| `identity-credentials` §6's UFW pilot commands (`ufw route deny` appended; broker reach as a `route allow`) | **Rejected on measured grounds.** Rule [11] is last and UFW is first-match, so the deny never evaluates; and traffic to `10.153.1.1` is INPUT, not FORWARD. A literal reading yields a pilot with no broker and no re-lock. §4.2. |
| `identity-credentials` §5's per-class model table (chat ⇒ M2.7-highspeed) | **Rejected on measured grounds.** **[M-NEW]** `observe`'s `ExecStart` pins `--model MiniMax-M3`, and all three players default to M3. Model is per-slot, read from `ExecStart` at provisioning, never inferred from class. C5. |
| `identity-credentials` v1's Low #6 severity | **Upgraded.** `meta.note` forgeability is Low only in isolation; combined with the "kick unrecorded seats" rule it turns the reconciler into an automated third-party eviction loop with operator powers, precisely at journal loss. HMAC tag + journal-primary attribution + dry-run-on-journal-loss. §3b.6.2. |
| `rollout-safety` §O6's "the arena is NOT proxied in 3b" | **Rejected — this is D-A, the largest single reversal.** Its own residual concedes the Cloudflare SNI pivot is "the largest residual and deliberate-but-unwanted." Proxying retires the pivot, the DNS tunnel, the CF-range drift risk and orphan point O3 simultaneously. |
| `rollout-safety` v1 #3 ("rotatable seat token is not a containment bound") | **Correct under the rollout component's own unproxied-arena assumption; resolved by architecture, not by patch.** Under D-A + D-B the citizen cannot reach `/join` at all, cannot mint identities, and cannot burn the shared per-IP join budget. The finding is retired by the decision, and the underlying fact (the arena mints identity to anyone who asks) is recorded as the reason `/join` must never be citizen-reachable. |
| `rollout-safety` v1 #6 (broker slowloris) | **Valid, but a cross-component gap rather than a design defect.** Fully specified by `http-hardening` §4 (`BoundedServer`, `verify_request` admission, absolute deadlines, reaper, bounded pool), adopted wholesale as §3.8. C6. Its `ExecStartPre` half is a genuine finding and is fixed by making the gate fail-open. §7.8. |
| `http-hardening` v1's `IPAddressAllow=any` / OQ-2 | **Both sides discarded.** The unit ships with **neither** `IPAddressDeny` nor `IPAddressAllow`; egress control for the `eolbroker` UID is a host firewall rule if wanted at all. The code block and the prose contradicted each other, and the code block is what gets copied. C11. |