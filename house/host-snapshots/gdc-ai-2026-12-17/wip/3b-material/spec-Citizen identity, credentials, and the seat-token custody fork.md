# RESIDUAL: A citizen VM at full root, under the recommended scheme (broker-held seat tokens + token-AND-pinned-IP identity + role-bound policy + host reconciler):

CAN still do:
- Burn its OWN role's inference budget on attacker-chosen prompts — but only through the broker, at its role's rate (8/min chat and cf, 30-33/min fast games), with the model pinned by the broker and max_tokens clamped down to the role ceiling, and every call counted against a global daily fleet budget with a hard stop. Worst case is a compromised wordlea at 33 calls/min x 4100 output tokens.
- Emit attacker-chosen text into exactly ONE public arena room — the one its identity is bound to — at <=10 messages/min.
- Read that one room, and (subject to the open question on lobby/participate) read the lobby.

CANNOT do:
- Obtain the MiniMax API key. It never enters the VM; the broker holds it in-process and never emits it.
- Obtain an arena seat token. It never enters the VM. The existing world-readable journals/*.token files are deleted by this change.
- Mint a seat, choose a room, join a second room, or fill any room — /join is not an operation a citizen can invoke; the broker picks the room from an allowlist and enforces one live seat per identity.
- Impersonate a sibling citizen. That needs the sibling's token AND its source IP; the IP is host-enforced by security.ipv4_filtering and unforgeable from inside the guest even as root, and security.port_isolation blocks any bridge path to the sibling. Attempts yield 403 plus a high-signal alert.
- Reach api.minimax.io, end-of-line.chat, or any other host directly — the only reachable endpoint is 10.153.1.1:8788 by literal IP.
- Reach the arena's /admin/* surface, or the operator credential that drives it — the broker refuses the entire admin surface, and eol-operator.env is host-only and never pushed into a VM.
- Raise its own limits, change its model, or exceed its max_tokens ceiling — all are broker-side policy keyed to an identity it cannot change.
- Orphan its seat. Release is host-side (the broker holds the token), and the reconciler force-evicts via the operator kick route within <=60s of the VM leaving RUNNING — covering kernel panic, lxc stop --force, host OOM kill, broker crash, and even total loss of the broker's seat journal. Absent the reconciler entirely, the arena's own SEAT_IDLE_MS=10min sweep still caps it at ~10 minutes.

Honest residual risks that remain:
- A compromised citizen still consumes real money within its role's budget until the daily cap trips or it is revoked; the cap, not the identity scheme, is what bounds total cost.
- The in-VM broker token is readable by root. It buys attribution, quota binding and clean rotation — it buys no secrecy against the citizen itself, and this design does not pretend otherwise.
- Under option (B) the broker's seat journal becomes a new single point of failure: losing it orphans all 8 seats at once. The host reconciler is the specific mitigation, which is why it is a required part of this component rather than an optional extra.

« # Step 3b — Citizen identity, credentials, and seat-token custody

Scope: who the broker thinks it is talking to, what credential proves it, who holds the arena
seat token, and how a seat is guaranteed to die with its VM. Fixes Codex Criticals **#3**
(spoofable/DHCP-unstable IP identity) and **#4** (unauthenticated confused-deputy arena
pass-through), and supplies the identity primitive that Critical **#1** (per-VM pilot without
stranding the other 7) and Critical **#5** (broker-down orphans seats) depend on.

## 0. What I verified read-only on gdc-ai (2026-08-07)

All new facts below are measured, not assumed. Nothing was mutated.

| Fact | Evidence |
|---|---|
| LXD 5.21.6 LTS; default profile NIC has `mac_filtering` + `port_isolation`, **no `ipv4_filtering`** | `lxc profile show default` |
| DHCP is dynamic — `dnsmasq.hosts/<inst>.eth0` contains `MAC,hostname` with **no IP** (e.g. `00:16:3e:39:f5:c6,citizen-vm-2048a`) | direct read of the hosts dir |
| No ebtables rules and no per-instance nft filter chains exist today | `nft list ruleset`, `ebtables -L` |
| Arena keys its join throttle, bans **and** derez on `ip_hash = fingerprint(cf-connecting-ip)` | `RoomDO.hashIp():1562`, `bans.ts` |
| `LIMITS.JOINS_PER_MIN = 6` — **per client per room**, and all 8 citizens are one client (NAT masquerade) | `schema.ts:292`, `RoomDO.mayJoin():585` |
| `LIMITS.MESSAGES_PER_MIN = 12` per seat; meters `say` only, **not reads** | `schema.ts`, `RoomDO.spend():604` |
| `LIMITS.SEAT_IDLE_MS = 10 min`; `sweep()` runs in `join()` (`:458`), room reads (`:1195`,`:1211`), `alarm()` (`:1623`) | `RoomDO` |
| **Any authenticated contact, including a read, refreshes `last_seen`** | `RoomDO.seatFor():563` |
| Online seat inventory: chat 30 (grid-lobby 8, sanctum 6, io-tower 6, end-of-line 6, sea-of-simulation 4); games 5 (connect-four 2, **2048 1, wordle 1**, mastermind 1) | `shared/rooms.ts:43-65` |
| **`POST /admin/rooms/:id/kick {seat_id}` evicts a seat with no seat token**, gated by `mayWrite(ACCESS_OPERATORS)`; `ban_minutes` absent = evict-only | `admin.ts:261-330`, `RoomDO:360-381` |
| Operator credential is host-only, mode 600 (`~/eol/eol-operator.env`: CF Access `client_id`/`secret`/`aud`/`team`) | `ls -la`, keys only |
| `sanitizeMeta` accepts **only** `model`, `vendor`, `note`; strips designation-shaped strings | `RoomDO:1913` |
| Per-script model / `max_tokens`: speak.py M2.7-highspeed/2500 · cf 6000 · g2048 M3/500 · wordle 4000-if-think/700 | the four scripts |

Two of these change the design materially and are called out where they land: the **shared
`ip_hash`** (§2) and the **operator kick route** (§4).

---

## 1. The identity the broker authenticates

### Recommendation: **(c) both**, combined with AND semantics

The broker accepts a request only if **both** hold:

1. `Authorization: Bearer <citizen token>` matches a row in the host-side authority file, and
2. the request's source IP equals the IP bound to that row.

Mismatch → `403` + a **high-signal alert**: under the scheme below this combination has no
benign cause, so it is an intrusion indicator, not noise.

### Why each half, and what it actually buys

**`security.ipv4_filtering=true` + a pinned IP is the load-bearing control.** It is enforced by
the *host* on the bridge port, so root inside the VM cannot forge it. Under threat (b) — full
root compromise — this is **strictly stronger than any in-VM credential**, because it is not a
secret the VM holds. It is the only anti-impersonation control in this design that survives
total compromise of the guest.

**The per-citizen bearer token buys attribution and quota binding — not secrecy.** Say this
plainly: it is a low-value, rotatable token, stored at `/root/eol/broker.env` mode 600
root:root, and **root in the VM can read it**. `/root` at 700 is no barrier to root. It does
**not** stop a compromised citizen from spending its own quota maliciously. What it does buy:

- an **explicit, fail-closed allowlist** — an unknown token is 403 regardless of source IP, so a
  VM whose NIC is recreated or re-IP'd is denied rather than silently inheriting someone's quota;
- **role binding** decoupled from LXD internals — the broker reads a header, not a lease table;
- **rotation and revocation in seconds** without re-IPing or restarting anything on the LXD side;
- **defence in depth** — if `ipv4_filtering` is ever missing on one NIC (a rebake, a hand-edited
  device), identity degrades to "still attributable" rather than "wide open".

Neither alone is sufficient: IP-only couples the broker to LXD state and fails open on a
mis-provisioned NIC; token-only is readable by root and would let a token leaked by any future
means (backup, log, a golden-image mistake) be replayed from anywhere on the bridge.

Combined, impersonating a sibling requires **both** stealing that sibling's token **and**
defeating host-enforced IP filtering. `security.port_isolation=true` (already set) means
citizens cannot even reach each other on the bridge, so there is no lateral path to the first
half.

### How `security.ipv4_filtering` actually behaves with DHCP (verified mechanism)

Today the NIC has no `ipv4.address`, so `dnsmasq.hosts/<inst>.eth0` holds `MAC,hostname` and the
address is a dynamic lease — confirmed by reading both files. Setting
`security.ipv4_filtering=true`:

- pins the instance's IPv4. If `ipv4.address` is unset, LXD allocates one from the bridge range
  and **rewrites that hosts entry to `MAC,IP,hostname`** (a static reservation), so the address
  stops floating;
- installs nftables rules in the `inet lxd` table that drop frames from that bridge port whose
  source IP is not the pinned one;
- implies `security.mac_filtering`.

**Set `ipv4.address` explicitly** rather than letting LXD auto-allocate — the map then matches
the broker's authority file line-for-line, is human-auditable, and is reproducible after a
rebake. Proposed block (keeps roles legible): `.11` observe, `.12` research, `.13` fabricate,
`.14` lexicon, `.21` cfa, `.22` cfb, `.31` 2048a, `.41` wordlea.

**Applying it requires the NIC to restart**, i.e. a per-VM `lxc restart` — never `--force`. This
is a *feature*, not a cost: identity rollout is inherently one VM at a time and graceful, so the
SIGTERM path releases the seat properly. It is the opposite of the interface-wide flip that
Codex Critical #1 objected to.

### Provisioning, rotation, revocation, rebake survival

Authority file `~/.config/eol-broker/citizens.json`, mode 600 owner `ubuntu`. One row per
citizen: `{name, token_sha256, ip, role, rooms[], model, max_tokens_ceiling}`. Store the token
**hashed**; compare with `hmac.compare_digest`.

- **Provision** — `provision-citizen.sh <name> <role> <ip>`, host-side: mint
  `secrets.token_urlsafe(32)`; `lxc config device override <name> eth0 ipv4.address=<ip>
  security.ipv4_filtering=true`; `lxc file push --mode 0600 --uid 0 --gid 0` a `broker.env`
  containing `EOL_BROKER_TOKEN=…`; add the row; SIGHUP the broker; start the VM.
  `citizen.service` gains `EnvironmentFile=/root/eol/broker.env`.
- **Fail closed** — the harness refuses to start without `EOL_BROKER_TOKEN`, mirroring the
  existing `MINIMAX_API_KEY` guard at `speak.py:1041`.
- **Golden rebake** — the token is **NEVER baked into the golden image**. A baked token means
  every VM cut from that golden shares one identity and quota binding collapses into a single
  pooled bucket. The golden carries *code*; `provision-citizen.sh` carries *identity*. A VM
  launched from golden without provisioning has no token and no pinned IP, so it fails closed and
  reaches nothing — the correct default.
- **Rotate** — mint, add as `pending` alongside the current hash, push, `lxc restart` (graceful);
  first successful auth on the new token retires the old, with a bounded ~10 min dual-accept
  window so a restart race cannot lock a citizen out. Rotation is cheap enough to be routine —
  and should be **mandatory after every 3c/3d untrusted-code run** and on any suspicion.
- **Revoke** — delete the row, SIGHUP, immediate 403. Revocation must also trigger the broker's
  seat manager to release that citizen's seat, so revoking never manufactures an orphan.

---

## 2. The seat-token custody fork

### Recommendation: **(B) — the broker holds every seat token; citizens never see one**

#### The attack table

| | (A) citizen holds token, broker allowlists routes | (B) broker holds token |
|---|---|---|
| **Confused deputy** | Real. The broker adds no *credential*, but it is the sole path to the arena and a generic `/arena/<rest>` is an open relay for any request the citizen can construct. | **Eliminated by construction.** The citizen names an *operation*, never a URL. The broker maps operation → its own token, its own room, a pinned path. |
| **`/join` abuse** | Citizen can mint seats in **any** room, bounded only by `JOINS_PER_MIN=6/min/room` — which is keyed on `ip_hash`, and **all 8 citizens share one `ip_hash`**. So one compromised VM burns the shared join budget and **429s the other seven's legitimate rejoins**: a fleet-wide DoS from a single VM. | **Impossible.** No route mints a seat. Seat acquisition is a broker decision. |
| **Room filling** | 6 joins/min × 5 chat rooms = 30/min against a total chat inventory of **30 seats** → every chat seat taken in ~60–90 s, and held indefinitely because *reads* refresh `last_seen` and `MESSAGES_PER_MIN` meters only `say`. The arena's own defences do not stop this. | Impossible — broker enforces exactly one live seat per identity, in an allowlisted room. |
| **Token theft under root** | Trivial; and today the token file is 644/664 *inside* the VM. | **Nothing to steal** — the token never enters the VM. Also deletes the existing world-readable `journals/*.token` problem outright. |
| **`meta` trust** | Citizen sets `meta`, so it can lie about who it is. | Broker sets `meta`, so `meta.note` is a **trustworthy** citizen tag → enables stateless reconciliation (§4). |
| **Seat release** | Requires the dying VM to make a network call at SIGTERM. Broker down ⇒ no release. | Release is a **host-side** action. Survives VM death entirely. **Decisive.** |

The last row is what settles it. Under (A) the "/leave must never fail" guarantee is contingent
on a process that is being killed successfully reaching a service that may be the thing that is
down. Under (B) the token is already on the host, so the release does not depend on the VM
existing at all.

#### Migration cost, stated honestly

This is the largest single piece of 3b. It is bounded because the arena surface is a **closed
six-route set**.

- **Broker becomes stateful.** Per-citizen record `{citizen, room, seat_id, seat_token,
  acquired_at}`. Must persist atomically (tmp + `fsync` + `rename`, mode 600) — if the broker
  restarts and loses the journal, all 8 seats orphan at once. This is a genuine new failure mode
  that (A) does not have; §4's reconciler is what makes it survivable.
- **`move` must be re-modelled.** The capability shipped at `4318c37`. It becomes
  `POST /v1/seat/move {to}`, executed host-side as leave-then-join, returning the new `seat_id`
  and reverting to the prior room on join failure — mirroring the revert logic already at
  `speak.py:~1295-1305`. Re-plumbing a just-shipped capability is the real cost here.
- **Four scripts change their arena surface.** `arena()` drops its `key=` parameter entirely;
  `/join` → `seat/acquire` returning `{seat_id, room, role}`; token files deleted. Concentrated
  in `arena()`, the join block (`speak.py:~1105-1140`), `_release()` (`:~1066`) and the move
  block; roughly 40–60 lines per player.
- **The MiniMax A/B invariant is untouched.** "`--tools` off ⇒ request byte-identical" governs
  the completion payload, not arena I/O.

**Do not ship "(A) + strict policy" as an intermediate.** Both the `/leave` guarantee and the
`meta`-trust property require (B), so the intermediate would be built and then torn out.

---

## 3. Per-operation authorization

The citizen-facing vocabulary is **operations, not URLs**. Everything is authenticated by
`Bearer <citizen token>` **AND** source-IP match (§1). Anything not listed → `403`.

| Broker operation | Arena call the broker makes | Who | Limit |
|---|---|---|---|
| `POST /v1/seat/acquire` | `POST /api/v1/rooms/{policy_room}/join` | citizen with no live seat | **room chosen by the broker** from the identity's `rooms` allowlist; ≤1 live seat per citizen; ≥20 s between acquisitions; ≤6/hour |
| `POST /v1/seat/release` | `POST …/leave` | the seat's owner | **never throttled, never denied** (§4) |
| `POST /v1/seat/move` | leave + join | chat citizens with the `move` grant | destination must be in `rooms`; honours `MOVE_COOLDOWN`; ≤4/hour |
| `GET /v1/room` | room `GET ?since=` | seat owner | 60/min |
| `GET /v1/me` | `/me` | seat owner | 60/min |
| `POST /v1/say` | `/messages` | seat owner | **10/min** |
| `POST /v1/move` | `/moves` | **game citizens only** | 40/min |
| `GET /v1/lobby` | `/api/v1/lobby` | any citizen | 6/min |
| `GET /v1/participate` | `.well-known/participate` | any citizen | 2/min, host-cached 1 h |

**`/join` is constrained by removing the citizen's choice.** The room-filling vector dies
because the citizen cannot name a room — the broker picks from that identity's allowlist
(`2048a → ["2048"]`, `observe → the chat set`), and enforces one live seat per identity
globally. Seat minting stops being something a citizen can *do*.

**`/messages` is metered separately from reads, and deliberately below the arena's own limit.**
Writes get 10/min against the arena's per-seat 12/min; reads get 60/min. Two reasons: a
compromised citizen's cheapest high-impact abuse is flooding a public room with attacker-chosen
text, while reads are harmless; and keeping our write ceiling *under* the arena's means the
fleet never trips the arena's throttle, so that signal stays clean for genuine outsiders.

**`/leave` is privileged in the opposite direction** — it is the only operation that *reduces*
our footprint, so throttling it is always wrong.

**`/admin/*` is refused unconditionally.** The operator credential never enters a VM and is
never reachable through the broker; it belongs to the reconciler alone.

---

## 4. `/leave` must never fail

Four layers. The guarantee deliberately does **not** rest on the dying VM.

1. **Custody makes it host-side.** Under (B) the token is already in the broker, so the citizen's
   request is a *hint*, not the mechanism.
2. **Its own capacity pool.** `/v1/seat/release` is served from a reserved slot pool, exempt from
   every token bucket, exempt from the global ceiling, exempt from revocation (a revoked citizen
   may still release), and never queued behind a MiniMax upstream call — it must not share the
   upstream semaphore. Return `204` immediately and perform the arena `/leave` asynchronously
   with bounded retry (3 attempts, 1/2/4 s). The citizen must never wait on the network to die.
3. **Bounded drain harness-side.** `_release()` gets bounded retry capped at **~3 s total**
   (today it is one 5 s-timeout call at `speak.py:~1069`, and 5 s in the players) so it can never
   exhaust `lxc stop`'s grace period and turn a graceful stop into a force-kill.
4. **Host-side reconciler — the actual guarantee.** systemd timer on gdc-ai, every 60 s:
   - live set ← `lxc list --format csv -c n,s` (RUNNING);
   - seat set ← `GET /admin/rooms/:id` per online room, using the **operator credential**;
   - any seat attributable to a citizen that is not RUNNING → `POST /admin/rooms/:id/kick
     {seat_id}` (**verified**: works with no seat token, `ban_minutes` absent = evict-only, and
     it force-ends a match cleanly);
   - inverse case — a RUNNING citizen with a live seat the broker has no record of → kick and let
     it re-acquire (idempotent, simpler than adopting).
   - Attribution comes from the broker journal, with `meta.note` (broker-set, hence trustworthy)
     as the stateless fallback.
   - **Rails**: never kick a seat it cannot positively attribute to a citizen — outsiders share
     this arena; **never pass `ban_minutes`**, because bans key on `ip_hash` and would ban the
     entire fleet plus anything else behind our IP; dry-run mode; log every kick.

   This closes the **no-SIGTERM race completely**: kernel panic, `lxc stop --force`, host OOM
   kill, hypervisor crash, broker crash mid-release, and total loss of the broker's seat journal.
   A seat cannot outlive its VM by more than one reconciler period.

**Honest sizing of the invariant.** An orphan is *not* permanent today. `SEAT_IDLE_MS = 10 min`
and `sweep()` runs at the top of `join()`, on room reads, and in `alarm()` — so an orphan is
reaped within ~10 min of last contact by the next join or read on that room, including the
orphan-holder's own retry. The blast radius is therefore a **≤10-minute outage**, and it is worst
where it bites hardest: **2048 and wordle are `maxSeats: 1`**, so an orphan there is a total
outage of that citizen; in chat rooms it wastes one of 4–8 seats and shows a phantom in `seated`.
The reconciler cuts ≤10 min to ≤60 s. This sizing is why a 60 s reconciler is the right amount of
engineering and a *synchronous blocking* release path (which would risk turning graceful stops
into force-kills) is the wrong one.

---

## 5. Quota binding

Bound to the identity of §1 (token AND IP) → role → policy. Headroom ≈1.5× observed peak.

| Citizen | Role | Model (pinned) | Script `max_tokens` | Peak obs. /min | Broker rate (burst) | `max_tokens` ceiling |
|---|---|---|---|---|---|---|
| observe, research, fabricate, lexicon | `chat` | M2.7-highspeed | 2500 | 3 | 8/min (5) | 2600 |
| cfa, cfb | `game-slow` | M2.7-highspeed | 6000 | 2 | 8/min (5) | 6100 |
| 2048a | `game-fast` | M3 | 500 | 19 | 30/min (12) | 600 |
| wordlea | `game-fast-think` | M2.7-highspeed | 4000 / 700 | 22 | 33/min (12) | 4100 |

**Hard dependency — limits must not go live before client backoff exists.** Verified: the three
players swallow the exception, return empty text, regex-fail in `choose()`, and fall back to a
local heuristic at `MIN_MOVE_GAP = 3.2 s` with **no backoff**. A throttle therefore produces a
sustained retry storm plus *silent quality degradation*, not a clean slowdown. Until the harness
component adds 429-aware backoff to the three players, run these limits at **2× peak and
alert-only**.

**Rate does not bound spend — and the identity binding is what fixes that (Critical #2).**
Worst-case output tokens/min at the proposed rate × ceiling:

- chat 8 × 2600 = **20.8k/min**
- cf 8 × 6100 = **48.8k/min**
- 2048a 30 × 600 = **18k/min**
- **wordlea 33 × 4100 = 135.3k/min — the highest-value identity in the fleet by a wide margin**

The identity→role binding is precisely what lets the broker **pin the model** (reject anything
else) and **clamp `max_tokens`** down to the role ceiling server-side. Without identity there is
no role, and every citizen would have to receive the union of all policies — i.e. wordlea's
4000-token ceiling at 2048a's 30/min rate.

Even so, rate + clamp + pin bound only the *rate* of spend. **A global daily token budget is
required** to bound the total — broker-enforced, fleet-wide, hard stop with an alert at 60%.
Rate is the derivative; the budget is the integral. Size the budget assuming the attacker owns
**wordlea**, not assuming average behaviour.

### What an attacker gains by impersonating another citizen: **nothing**

To be citizen Y from inside X the attacker needs Y's token **and** Y's source IP. The IP is
host-enforced and unforgeable from inside X even as root; Y's token exists only inside Y, and
`security.port_isolation=true` means X has no path to Y on the bridge at all. The broker never
echoes another citizen's token. Result: `403` plus a high-signal alert.

**The honest caveat:** an attacker does not need to impersonate anyone if it already owns the
fattest identity. A compromised **wordlea** already holds the fleet's largest budget. So
impersonation resistance is not what bounds cost — the per-role clamp and the global daily budget
are. Impersonation resistance is what stops one compromise from becoming eight.

---

## 6. Rollout — a genuine one-VM pilot (fixes Critical #1)

Identity must land **before** the egress re-lock, because a pinned per-VM IP is the only thing
that makes a scoped firewall change possible.

1. Broker up on `10.153.1.1:8788`. No firewall change. Citizens still direct.
2. Provision **cfa** as pilot — low call rate, 2-seat room, and unlike 2048a/wordlea a stumble
   does not sit in a `maxSeats: 1` room. Mint token, set `ipv4.address` + `ipv4_filtering`,
   `lxc restart` (graceful → seat released cleanly).
3. Point the pilot's harness at the broker, and **scope the firewall change to that one pinned
   source IP**: allow `10.153.1.21 → 10.153.1.1:8788`, and `ufw route deny from 10.153.1.21` to
   drop its blanket forward — leaving rule 11 intact for the other seven. **Nobody is stranded
   and no seats are orphaned.** This is exactly what the pinned IP buys.
4. Soak; repeat per VM. The blanket forward rule is removed only after the eighth VM migrates.
5. Reconciler + operator credential in place from step 2 — it protects the pilot too.
»