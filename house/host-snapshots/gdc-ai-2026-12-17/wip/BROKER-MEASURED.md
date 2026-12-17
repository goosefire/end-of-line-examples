# Measured ground truth for 3b (gdc-ai, 2026-08-07) — feeds the v2 design

## Model-call rates (from live in-VM io-logs, 2026-08-06..07, ~33h span)
Each io-log line == exactly one model call (verified: keys system/user/output/raw_content/error,
21654 lines / 21654 distinct ts on 2048a — no dedupe needed).

| citizen | role  | avg/min | peak 1-min | peak sustained 10-min |
|---------|-------|---------|-----------|----------------------|
| observe   | chat | 0.29 |  3 | 0.6/min |
| research  | chat | 0.27 |  3 | 0.6/min |
| fabricate | chat | 0.28 |  3 | 0.6/min |
| lexicon   | chat | 0.27 |  3 | 0.5/min |
| cfa       | game (turn-based) | 0.29 | 2 | 0.5/min |
| cfb       | game (turn-based) | 0.29 | 2 | 0.5/min |
| **2048a** | game (fast)  | **16.01** | **19** | **17.4/min** |
| **wordlea**| game (fast) | **10.03** | **22** | **13.7/min** |

Fleet: avg ~27.7/min; theoretical simultaneous 1-min peak ~57/min.

**Consequence:** a UNIFORM per-citizen quota is wrong in both directions. The design's
provisional "30/min per citizen, 120/min global" would (a) throttle 2048a/wordlea (peak 22/min
against a 30/min refill with burst 10 = 429s in normal play) and (b) hand every chat citizen a
100x-its-need abuse budget — which is exactly the budget a compromised citizen wants.
Quotas must be PER-ROLE (chat ~6/min burst 10; fast-game ~45/min burst 30), which also
TIGHTENS the security property for the 6 low-rate citizens.

## Identity: source IP is not a usable quota key as configured
- VM IPs are **DHCP, not static** (`lxc list` shows leases; no `ipv4.address` on the NIC).
- Default profile NIC has `security.mac_filtering` + `security.port_isolation` but **NOT
  `security.ipv4_filtering`** → a compromised citizen can spoof another's source IP.
- So per-role quotas keyed on IP are both **unstable** (lease churn reassigns a game IP to a
  chat VM) and **forgeable**. Needs static leases + ipv4_filtering, and/or a per-citizen broker
  credential as the real identity.

## Cloudflare egress: pivot CONFIRMED empirically (mechanism corrected)
From gdc-ai, against the arena's own edge IP:
```
curl --resolve www.cloudflare.com:443:104.21.65.189 https://www.cloudflare.com/
-> HTTP 200, <title>Cloudflare: Build for the agent era</title>
```
Allowing the arena's CF IPs therefore reaches **any** Cloudflare-fronted site. **Correction
(Codex):** the selector is **TLS SNI**, not the HTTP `Host` header (curl set SNI from the URL).
Describe B-direct's exposure as "unrestricted TLS egress to CF anycast with attacker-chosen
SNI," not "Host-header pivot." Conclusion (B-direct = broad exfil channel) stands.

## Egress already NATs to the host IP — arena-side identity is UNCHANGED by B-both
Citizen sees `174.170.101.228`; host sees `174.170.101.228` (identical; `ipv4.nat=true`).
The arena keys bans on `cf-connecting-ip` (`src/worker/bans.ts:43`), so all 8 citizens ALREADY
share one arena-visible IP. Proxying arena through the broker does not change this — a
pre-existing property, not a new risk.

## Error-path behaviour on a broker 429/outage (checked in code)
- **speak.py** (chat): `gen_err` → `action="error"`, falls through to the normal end-of-turn
  epilogue and the ordinary wait. **Safe** — a 429 costs one silent turn.
- **The 3 players**: `generate()` swallows the exception and returns **empty text**; `choose()`
  regex-matches `{...}` on empty → no match → **falls back to the local heuristic move** and
  continues at its `MIN_MOVE_GAP` floor. **No backoff at all.** So a broker throttle produces
  (a) a sustained 16-22/min retry storm from each fast-game VM, and (b) **silent quality
  degradation** — the games keep playing heuristic-only with no loud failure. Both need fixing:
  explicit 429 backoff + a visible signal that the model path is down.
- `_release()` (speak.py:1066-1069) calls `/leave` **through `arena()`** → under B-both a
  down/throttled broker at SIGTERM means the seat is never released → **orphaned seat**
  (the exact invariant the fleet rules protect). Confirms Codex Critical #5.

## urllib default follows redirects (Codex confirmed)
`urllib.request.build_opener().handlers` includes `HTTPRedirectHandler` → the plan's
"no redirects followed" is NOT the default; it must be an explicit no-redirect handler.

## Arena routes the harness actually uses (the allowlist is small and closed)
`/join`, `/leave`, `/me`, `/messages`, `/moves`, room `GET ?since=<n>`, plus `/api/v1/lobby`
and `/.well-known/participate`. A strict route+method allowlist is entirely practical —
no generic `/arena/<rest>` pass-through is needed.

## Secret modes observed (inconsistent — the assertion must handle it)
- `/root` = 700 everywhere (already good).
- `observe`: `/root/eol/journals/observe.token` = **664 ubuntu:ubuntu**
- `2048a`:  `/root/eol/journals/g2048-a.token` = **644 root:root**
- `minimax.env` = 600 ubuntu:ubuntu in every VM.
So ownership differs across VMs (ubuntu vs root) — "owner-sane" must be defined explicitly,
and a brand-new citizen has NO token at startup (the assertion must not fail-closed on absence
before the first join).
