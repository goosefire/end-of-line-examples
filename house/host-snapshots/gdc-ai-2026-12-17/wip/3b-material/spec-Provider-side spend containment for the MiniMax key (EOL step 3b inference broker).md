# RESIDUAL: A citizen VM with full root holds its own EOL_BROKER_ID and seat token but NOT the MiniMax key, and can reach only 10.153.1.1:8788. Through the broker it can call exactly POST /v1/chat/completions, on exactly MiniMax-M3 or MiniMax-M2.7-highspeed, with a body of at most 48 KiB (~16,384 prompt tokens), max_tokens at most 8,000, n=1, non-streaming — a provable worst case of $0.0145 per request. Its dollar ceiling is its class cost bucket: chat $0.3125 in the first hour then $0.0625/hr (~$1.75/day); game-slow $0.625 then $0.125/hr (~$3.50/day); game-fast $0.867 then $0.1667/hr (~$4.70/day, ~324 maximal requests/day, ~5.3M prompt + 2.6M completion tokens/day). Its request-rate ceiling (1,800/hr for game-fast) is never the binding constraint — cost binds at 0.75% of it. If all eight VMs are compromised at once the global bucket binds at ~$16.50 on day one and $14.00/day thereafter (~$430/month), never the $20 sum of per-citizen caps. It cannot read the key (in-process, never emitted, never in a response or error path), cannot repoint the upstream (hard-pinned), cannot reach video/music/voice-clone (route allowlist), cannot pick an expensive model or an unbounded output (allowlist + clamps), cannot spend another citizen's budget (EOL_BROKER_ID attribution, not spoofable source IP), cannot reset its budget (continuous-refill buckets have no rollover boundary; state is a 600-mode host file it cannot reach), and cannot induce its own VM to be killed (the broker never stops a VM). It CAN always release its seat: POST /arena/leave is exempt from every bucket and from the circuit breaker. Compared to the pre-3b status quo — an unlimited key usable from anywhere on the internet against every MiniMax endpoint at 500 RPM / 20,000,000 TPM, a theoretical ~$34,560/day with no natural stop while Autobilling is on and no documented per-key usage alerting — this is roughly a 2,000x reduction. NOT covered: a gdc-ai HOST compromise still recovers the full unlimited key; against that scenario the only surviving controls are the prepaid wallet with Autobilling OFF and the provider's Balance-alert email, which is why that console posture is step 1 and not optional.

>>> # 3b — Provider-side spend containment for the MiniMax key

> Scope: the *dollar* boundary only. Route/upstream pinning, UFW re-lock, arena pass-through
> and seat-token hardening belong to sibling components; this spec depends on them and states
> its dependencies explicitly where they bind.

---

## 0. Bottom line

MiniMax offers **no per-key spend cap, no per-key rate limit, no per-key model scoping, and no
per-key IP allowlist**. The only provider-side hard cap that verifiably exists is the
**prepaid Open Platform wallet balance with Autobilling turned OFF**. Everything else must be
built in the broker.

Therefore the design is: **prepaid balance = the outer hard cap; broker USD-denominated cost
buckets with pre-flight reservation = the inner enforced cap; input clamps (route, model,
body size, `max_tokens`, `n`) = the thing that makes the cost math bounded in the first place.**

Measured baseline fleet spend is **$5.35/day**. The design caps a fully-compromised fleet at
**≈$14–16.50/day** and a single fully-compromised citizen at **$1.75–$4.70/day** depending on
class, versus a status-quo stolen-key ceiling of **≈$34,560/day** from anywhere on the internet.

---

## 1. What MiniMax actually offers today (researched 2026-08-07)

### 1.1 VERIFIED on official docs (platform.minimax.io)

| Capability | Status | Evidence |
|---|---|---|
| RPM / TPM rate limits | **EXISTS, but account-scoped and not user-settable** | [Rate Limits](https://platform.minimax.io/docs/guides/rate-limits): "RPM (Requests Per Minute)… the maximum number of requests that can be sent per minute"; "TPM (Tokens Per Minute)… the maximum number of tokens (input + output) that can be processed per minute". Scope wording is **"The rate limits applied to your account depend on the model and interface you use."** — *account*, not key. |
| Published limits for our models | **MiniMax-M3: 200 RPM / 10,000,000 TPM. MiniMax-M2.7 & M2.7-highspeed: 500 RPM / 20,000,000 TPM.** | Same page's table. |
| Lowering your own rate limit | **DOES NOT EXIST** | The page's only control path is escalation upward: "If the current rate limits do not meet your needs, you can contact our business team via email: api@minimax.io". No self-service reduction, no per-key override. |
| Per-key rate limits | **NOT DOCUMENTED / assume DOES NOT EXIST** | No mention anywhere on the rate-limits page or the key page. |
| Pay-as-you-go pricing | **VERIFIED** | [Pay as You Go](https://platform.minimax.io/docs/guides/pricing-paygo): MiniMax-M3 ≤512k — input **$0.30/M tokens**, output **$1.20/M tokens**; M3 >512k — **$0.60 / $2.40**; MiniMax-M2.7 — **$0.3/M in, $1.2/M out**. |
| Prepaid wallet billing | **VERIFIED** | Same page: "Pay-as-you-go uses standard Open Platform API Keys and **consumes your account balance** by actual usage." |
| **Balance alert (threshold → email)** | **EXISTS** | [About Account](https://platform.minimax.io/docs/faq/about-account): "When your account balance falls below this threshold, the MiniMax Open Platform will notify you via email." Configured under **Account > Billing > Balance**. |
| **Autobilling (auto top-up)** | **EXISTS — and is the enemy of a hard cap** | Same page: "When your account balance drops below this threshold, we will automatically top it up." |
| Insufficient-balance behaviour | **VERIFIED error code** | [Text Generation](https://platform.minimax.io/docs/api-reference/text-post): `1008: Insufficient balance`. Also `1002: Rate limited`. |
| `usage` in the response | **VERIFIED — this is what makes token accounting possible** | Same page: `usage: { total_tokens: integer, prompt_tokens: integer, completion_tokens: integer }`. Responses also carry `base_resp: {status_code, status_msg}`. |
| Any billing/usage/balance **API endpoint** for pay-as-you-go | **DOES NOT EXIST (per docs)** | [API Overview](https://platform.minimax.io/docs/api-reference/api-overview) enumerates LLM, video, speech, voice, image, music and file endpoints — **zero** billing/usage/balance endpoints. |
| Quota-query endpoint | **EXISTS but is Token-Plan-only, NOT pay-as-you-go** | [Token Plan FAQ](https://platform.minimax.io/docs/token-plan/faq) gives `https://www.minimax.io/v1/token_plan/remains` with a Bearer key. [Token Plan Intro](https://platform.minimax.io/docs/token-plan/intro) confirms the Subscription Key "is not interchangeable with pay-as-you-go API Keys". **So this endpoint does not report our balance.** |
| Token Plan quota exhaustion = hard stop? | **NO — it falls through** | Token Plan Intro: on limit, "If purchased Credits are available, usage within Token Plan resource coverage can be automatically covered by purchased Credits". Quota is not a cap. |
| Key creation | **VERIFIED (singular flow only)** | [Prerequisites](https://platform.minimax.io/docs/guides/quickstart-preparation): "Visit API Keys > Create new secret key to get your **API Key**". |
| Multiple keys, key deletion, key rotation, per-key scoping | **NOT DOCUMENTED** | Absent from the Prerequisites page and from About Account. |
| Per-key IP allowlist | **NOT DOCUMENTED / assume DOES NOT EXIST** | No MiniMax result for IP allowlisting; the only search hits were OpenAI/Fireblocks/Fordefi. |

### 1.2 UNVERIFIED — do not build load-bearing design on these

- **"Teams have their own Open Platform wallet."** A third-party summary ([minimax-ai.chat/docs/minimax-token-plan](https://minimax-ai.chat/docs/minimax-token-plan/)) states: *"Each Team has its own Open Platform wallet balance, and a pay-as-you-go API Key created inside a Team consumes that Team's wallet balance."* It cites official URLs but **I could not confirm this wording on platform.minimax.io itself.**
  **If true, this is the single highest-value provider primitive available** — a dedicated Team wallet funded with only the EOL burn allowance is a genuine hard cap that survives even a total gdc-ai host compromise. → **Open question Q2; check the console before final key posture.**
- **"Each account can hold up to MAX_API_KEYS_PER_USER active keys (defaults to 10; configurable via environment variable)."** This traces to `minimax-m2.com`, which is documenting a *self-hosted gateway*, not MiniMax's platform — the phrase "configurable via environment variable" is proof it is not describing MiniMax's console. **Treat the key count as unknown.** The design below needs only **2** simultaneously-live keys, and only during the migration window.

### 1.3 Capabilities that DO NOT EXIST — stated explicitly, not invented around

- ❌ No per-key spend cap.
- ❌ No per-key rate limit.
- ❌ No per-key model or endpoint scoping (a key that can call `/v1/chat/completions` can also call video, music, voice-clone).
- ❌ No per-key IP allowlist.
- ❌ No per-key usage visibility documented.
- ❌ No account-level "hard stop at $X" budget control.
- ❌ No programmatic balance/usage read for pay-as-you-go.
- ❌ No user-settable rate-limit reduction.

---

## 2. Key posture

### 2.1 Account-level configuration (do this FIRST, before any code)

1. **Turn Autobilling OFF** (Account > Billing > Balance). This is the load-bearing step: with
   Autobilling on, there is no ceiling at all, because the balance refills itself. With it off,
   **the wallet balance IS the hard cap** — the only one the provider actually gives us.
2. **Set the Balance alert threshold.** Fund the wallet with a deliberate *burn allowance* and
   set the alert at a level that gives real warning time. Given measured spend of $5.35/day:
   - Fund to **$100** (≈18 days of normal fleet operation, ≈7 days at the broker's global cap).
   - Alert threshold **$60** (≈7 normal days remaining; ≈3 days at the broker's global cap).
   - Refill cadence: manual, monthly. Never enable auto top-up.
   This converts an undocumented-cap situation into a real one. A total gdc-ai compromise
   (attacker reads the key off the host and calls MiniMax directly at 500 RPM) then costs at
   most the remaining wallet balance, not an unbounded credit-card charge.
3. **Verify Q2 (Teams/wallets) in the console.** If a Team with its own wallet exists and a
   pay-as-you-go key can be created inside it, create Team `eol` and put Key A there with a
   $100 wallet — the rest of the account is then insulated even from step 1 being misconfigured.

### 2.2 Keys

Exactly **two** keys exist during migration, **one** after.

| Key | Name | Lives | Scope | Lifetime |
|---|---|---|---|---|
| **A** | `eol-broker-<yyyymmdd>` | `~/.config/eol-broker/minimax.env`, mode 600, owner `ubuntu`, on gdc-ai **only** | The only key the broker holds. Never on a VM, never in the repo, never in a log, never in a response body or header. | Created at start of 3b; rotated on demand thereafter |
| **B** | the existing key | currently `/root/eol/minimax.env` on **all 8 VMs** + `/home/ubuntu/eol/minimax.env` on the host | — | **Treated as already compromised. Deleted at the end of 3b.** |

Key B has sat inside 8 VMs whose models are assumed permanently prompt-injected. Carrying it
forward would make 3b theatre. It is retired, not reused.

### 2.3 Rotation during the migration (Codex finding 1 — no fleet stranding)

The pilot leaves 7 VMs on the direct path. Key B must therefore stay **live** until the last VM
cuts over. Sequence:

1. Create Key A. Write it to `~/.config/eol-broker/minimax.env` (600). Start the broker in
   **count-only mode** (§4.6). Key B untouched — nothing on the fleet changes.
2. Soak the broker ≥24 h in count-only against **synthetic** traffic replayed from the io-logs
   (or against a 9th throwaway VM), confirming the price table and the reservation math.
3. Cut over **one** VM (recommend `research` — lowest volume, 118 calls/day, cheapest to lose):
   re-point `MINIMAX`, provision `EOL_BROKER_ID` (§3.3), remove `MINIMAX_API_KEY` from that VM
   only. **No UFW change yet.** Verify: the VM works, the broker's ledger shows exactly that
   citizen, and `/root/eol/minimax.env` is gone from it.
4. Soak the piloted VM ≥24 h. Arm enforcement (`ENFORCE=True`) only after this soak.
5. Cut over the remaining 7 one at a time, **fast-game VMs last** (2048a, wordlea) — they are
   the highest-rate and the ones that degrade silently under 429.
6. Only after all 8 are verified on the broker: apply the fleet-wide UFW change (sibling
   component), then **delete Key B in the console**.
7. **Prove Key B is dead**: from the host, one `curl` to `/v1/chat/completions` with Key B must
   return an auth error. Record the result. This is the only step that makes 3b real.

**Rotation after 3b is the payoff of centralization**: rotating Key A is *edit one 600-mode file
+ `systemctl restart eol-broker`* — ~30 seconds, zero VM touches, zero seat risk. That is what
makes "rotate on any suspicion, without hesitation" operationally practicable, where the
status quo (8 VM edits, each a restart, each a seat-orphan risk) meant rotation never happened.
Rotate on demand, not on a calendar.

### 2.4 Independent monitoring — what the broker's own buckets structurally cannot see

The buckets only see traffic that goes *through* the broker. They are blind to:

- **(a) Spend from outside the broker** — i.e. Key A leaked off the host and used from the
  internet. This is the residual after a *host* compromise.
- **(b) Accounting drift** — the broker's USD estimate vs. what MiniMax actually bills.
- **(c) Non-chat-completions spend** — video (MiniMax-H3/Hailuo), music, voice-clone. The
  broker never emits these, so *any* such spend is proof of key leakage.

Detectors, in order of signal quality:

1. **MiniMax Balance alert email** (§2.1). Covers (a), (b) and (c) simultaneously, because all
   three land on the same wallet. This is the only detector that survives a full host compromise
   — it lives at the provider, not on gdc-ai. **Weakest link: it is email-only and has no
   documented API**, so it cannot be automated or alerted on from the fleet.
2. **Weekly manual console reconciliation.** Read Account > Billing > Balance drawdown for the
   week; compare to the broker's ledger total (§4.5). Divergence >20% is an investigation.
   This is manual **because no pay-as-you-go usage/balance API is documented** (§1.1) — flagged,
   not worked around.
3. **Upstream `base_resp.status_code == 1002` (rate limited).** By construction (§4.3) the
   broker's own global ceiling of 90 RPM / ~2.2M TPM sits far under MiniMax's 200 RPM /
   10M TPM for M3. **The broker can therefore never cause a 1002 on its own.** Any 1002 means
   another consumer is spending on this key → **CRITICAL alarm, near-certain key leak.**
   This is a free, high-signal external-abuse detector that falls straight out of the design.
4. **Upstream `base_resp.status_code == 1008` (insufficient balance).** Wallet drained →
   CRITICAL. Trips the circuit breaker (§4.7) so 8 citizens don't retry-storm a dead account.
5. **The "impossible request" counters** (§4.8): disallowed model, disallowed route, oversize
   body, `max_tokens` missing/over-ceiling, `n != 1`, unknown citizen id. In normal operation
   every one of these is **exactly 0**, because the harness cannot emit them. Any non-zero
   value is a compromise indicator with no false-positive mode. Highest-signal in-broker
   detector; costs nothing.
6. **Citizen-id / source-IP binding drift** (§3.3): a known `EOL_BROKER_ID` arriving from a
   source IP that differs from its last-seen IP. DHCP churn makes rare changes benign, so this
   is *logged and rate-alarmed*, never blocked — but a compromised 2048a replaying `observe`'s
   token shows up here immediately.

---

## 3. Input clamps — the precondition for bounded cost

Codex finding 2 is correct and is answered here first: **you cannot bound dollars by bounding
requests, because the attacker picks the model, the prompt size, and `max_tokens`.** So the
broker removes those three degrees of freedom before the budget is even consulted. After these
clamps, one request has a *provable* maximum cost, and only then does a token bucket denominated
in dollars mean anything.

### 3.1 Route allowlist

Exactly one upstream route: `POST /minimax/v1/chat/completions` → `https://api.minimax.io/v1/chat/completions`.
Any other path or method → **403**, never forwarded.

This is what keeps video, music, and voice-clone — the genuinely expensive product lines —
entirely unreachable. (I did **not** price those endpoints; see Q8. Directionally they are
orders of magnitude above text per unit, which is exactly why the allowlist is not optional.)

### 3.2 Body-shape clamps (applied to the parsed JSON *before* forwarding)

| Clamp | Value | Derivation |
|---|---|---|
| Max request body | **49,152 bytes (48 KiB)** | Largest observed prompt across all 8 citizens on 2026-08-06 is **26,205 chars** (`observe`); JSON escaping inflates ~10–15% → ~30 KB. 48 KiB is **1.6×** the real-world maximum. Over → **413**. |
| Model allowlist | **`MiniMax-M3`, `MiniMax-M2.7-highspeed`** — nothing else | The only two models the fleet emits (measured: 2048a & wordlea & fabricate & observe on M3; cfa, cfb, lexicon, research on M2.7-highspeed). Any other value → **400**. |
| `max_tokens` | **Required. Integer, 1 ≤ n ≤ 8000.** Missing or over → **400** | Highest legitimate value in the fleet is **6,000** (`cf_player.py`). 8,000 = 1.33× headroom. *Required*, not defaulted, because MiniMax's documented default when omitted is model-dependent and large (M2: 10240) and undocumented for M3/M2.7 (Q7) — and because every fleet script always sets it, so requiring it never touches legitimate traffic and preserves verbatim forwarding. |
| `n` | Must be absent or `1`. Otherwise → **400** | `n=8` × `max_tokens=8000` = 64k output tokens in one request. The fleet never sets `n`. |
| `stream` | Must be absent or `false`. Otherwise → **400** | Confirmed: neither MiniMax nor arena calls stream today (both `read()` the whole body). Streaming would move `usage` into a terminal SSE chunk and break post-flight accounting. Rejecting keeps the accounting path single and correct. |

**Interlock worth naming:** the 48 KiB body cap makes a >512k-token prompt *physically
impossible*, which is what lets the price table carry a single tier for M3 ($0.30/$1.20) instead
of having to detect and price the 2× >512k tier. Raising the body cap silently breaks the price
table — the constant carries that comment.

**Worst-case single request after clamps:**
`49,152 bytes ÷ 3.0 chars/token = 16,384 prompt tokens` + `8,000 completion tokens`
→ `16,384 × $0.30/M + 8,000 × $1.20/M` = `$0.004915 + $0.009600` = **$0.014515 ≈ $0.0145**.

This number is the foundation of everything in §4. (3.0 chars/token is deliberately
conservative — measured wordle `completion_tokens` gives 2.1 chars/token on terse output and
prose runs ~3.5–4.0, so 3.0 over-estimates tokens for prompt text and therefore over-reserves.)

### 3.3 Quota identity — `EOL_BROKER_ID` (Codex finding 3)

Source IP cannot be the quota key: DHCP makes it unstable, and the NIC lacks
`security.ipv4_filtering` so it is spoofable. A per-citizen cost cap keyed on a spoofable
identifier is not a cap.

**Fix:** each VM gets a random 32-byte hex **broker id**, delivered exactly the way the MiniMax
key is delivered today — a 600-mode host-provisioned file loaded by `citizen.service` via
`EnvironmentFile=` as `EOL_BROKER_ID=`. The harness reads it from `os.environ`, never writes it
to disk, never puts it in the model's context. It is sent as header `X-EOL-Citizen: <id>` on
every `/minimax/*` request.

- The broker maps `id → citizen name → class → bucket`. Identity is now **stable across DHCP
  renewal** and **not spoofable between citizens** (2048a cannot spend `observe`'s budget without
  first compromising `observe`).
- This is *not* a high-value secret. Stealing it buys the attacker access to an
  already-bounded per-citizen budget. Its entire value is **attribution**, which is what makes
  the per-citizen cap enforceable at all.
- It also fixes the "a brand-new citizen has no token until after its first join" gap for the
  inference path: the broker id is provisioned at VM build, never earned from the arena.
- Missing or unknown id → **403** with a plain body. Deliberately fail-closed rather than
  falling back to a shared bucket, because a shared fallback bucket is itself a target
  (drop your header, get someone else's budget). The one-VM-at-a-time rollout (§2.3 step 3) is
  what makes a hard 403 safe — a provisioning slip is caught on VM #1, not on all 8.
- `security.ipv4_filtering=true` on the NIC remains worth doing as defence-in-depth, but this
  design **no longer depends on it** for quota integrity.

**Arena exemption (Codex finding 5 — seat orphaning).** The `/arena/*` path is a *different*
concern and must never share fate with the inference budget:

- `/arena/*` is **exempt from the cost budget entirely** (it costs nothing).
- `POST /arena/leave` is **exempt from ALL throttling, unconditionally** — including the request
  bucket, including the global bucket, including the §4.7 circuit breaker. It is the shutdown
  path. A citizen that has exhausted every inference budget must still be able to release its
  seat. Orphaning a seat is worse than any spend this exemption could enable (there is none).
- Other `/arena/*` routes get their own generous request bucket (60/min per citizen, burst 120)
  purely as anti-spam, never a cost bucket.

---

## 4. The broker-side cost budget

### 4.1 The accounting unit: **estimated USD**

Not requests (Codex finding 2: an attacker maximizes cost per request). Not raw tokens either.

- Input and output tokens differ 4× in price ($0.30 vs $1.20/M), so an undifferentiated token
  count under-prices output-heavy abuse by up to 4×.
- Today `MiniMax-M3` and `MiniMax-M2.7-highspeed` are **identically priced**, so USD currently
  collapses to a weighted token count. The USD framing is what keeps the budget correct the
  moment that stops being true (M3 already has a 2× >512k tier; the next model will differ).

**Price table** — a module constant, with `PRICES_ASOF = "2026-08-07"`. The broker logs a
startup WARNING if `PRICES_ASOF` is more than 90 days old. Cheap insurance against silent
mispricing when MiniMax changes rates.

```python
PRICES_ASOF = "2026-08-07"   # platform.minimax.io/docs/guides/pricing-paygo
PRICE = {                    # USD per token, (input, output)
    "MiniMax-M3":               (0.30e-6, 1.20e-6),   # <=512k tier; 48 KiB body cap
    "MiniMax-M2.7-highspeed":   (0.30e-6, 1.20e-6),   # makes >512k unreachable
}
CHARS_PER_TOKEN = 3.0        # conservative (measured 2.1-4.0); over-estimates on purpose
MAX_BODY = 49152
MAX_COMPLETION = 8000
```

### 4.2 Two-phase accounting: reserve, then true up

Post-hoc-only accounting is a hole — one giant request is fully billed before the budget ever
sees it. So the budget binds **before** the spend:

1. **Pre-flight reservation.** `reserve = ceil(len(body)/3.0) × price_in + max_tokens × price_out`.
   Both attacker-controlled levers (prompt size, `max_tokens`) are *inputs to the reservation*,
   so a maximal request costs a maximal reservation and is throttled first. Debit the citizen
   bucket **and** the global bucket by `reserve`. If either lacks `reserve`, return **429**
   without forwarding.
2. **Post-flight true-up.** Parse `usage` from the 200 response; compute
   `actual = prompt_tokens × price_in + completion_tokens × price_out`; **credit back
   `reserve − actual`** to both buckets. Normal chat traffic reserves ~$0.0145 and trues up to
   ~$0.0035, so the reservation is transient and the steady state tracks reality.

**Edge cases — all fail-closed on accounting, never fail-open:**

| Outcome | Accounting |
|---|---|
| HTTP 200, `base_resp.status_code == 0`, `usage` present | True up to `actual`. |
| HTTP 200 but `usage` missing/malformed | **Keep the full reservation.** |
| HTTP 200 but `base_resp.status_code != 0` (MiniMax signals errors inside a 200) | If `usage` present, true up; else keep the reservation. Route 1002/1008 to §4.7. |
| HTTP 4xx/5xx from upstream | Release the reservation (no tokens billed). |
| Client-side timeout / connection reset | **Keep the full reservation** — the request may still have been billed server-side. (Q9: unverified whether MiniMax bills a client-abandoned request.) |

> **This is a genuine trap in MiniMax's API and it must be in the code, not just the doc:
> a `200 OK` can carry `base_resp.status_code: 1002` or `1008` with no `usage` block.
> Accounting keyed on HTTP status alone silently mis-bills and silently misses the two
> highest-signal alarms in §2.4.**

### 4.3 Request-rate buckets (per citizen and global)

Rate buckets exist to keep us under MiniMax's account limits and to bound retry storms — **not**
to bound dollars. They are sized so they **never fire in normal operation**, because the three
game players have *no backoff*: on a 429 they swallow the error, `choose()` regex-fails, and
they fall back to a local heuristic move at the `MIN_MOVE_GAP` floor. A firing rate bucket is
therefore a **sustained 16–22/min retry storm plus silent quality degradation**, not a graceful
slowdown. Headroom is a correctness requirement here, not generosity.

| Class | Citizens | Measured peak | **Refill** | **Capacity (burst)** | Headroom |
|---|---|---|---|---|---|
| `chat` | observe, research, fabricate, lexicon | 3/min | **6/min** | **12** | 2.0× |
| `game-slow` | cfa, cfb | 2/min | **6/min** | **12** | 3.0× |
| `game-fast` | 2048a, wordlea | **22/min** (wordlea); 19/min + 17.4/min sustained (2048a) | **30/min** | **45** | 1.36× vs peak, 1.6× vs the 18.75/min structural ceiling implied by `MIN_MOVE_GAP=3.2s` |
| **global** | all 8 | 57/min theoretical simultaneous peak | **90/min** | **135** | 1.58× |

**Provider-limit interlock — this is what makes detector #3 in §2.4 valid:**
global 90 RPM < M3's 200 RPM and < M2.7's 500 RPM. Worst-case TPM at the global ceiling is
`90 × (16,384 + 8,000) = 2.19M TPM`, against M3's 10M TPM limit. **The broker structurally
cannot trip a MiniMax rate limit**, so an upstream 1002 is unambiguous evidence of a second
consumer on the key.

### 4.4 Cost buckets — one mechanism, no reset boundary

**Measured per-citizen cost, 2026-08-06** (io-logs on gdc-ai, read-only; `usage` is not logged
today so prompt/completion chars were converted at the conservative 3.0 chars/token):

| Citizen | Class | Calls/day | Prompt chars | Completion chars | **$/day** |
|---|---|---|---|---|---|
| wordlea | game-fast | 4,722 | 11,925,608 | 165,692 | **$1.259** |
| 2048a | game-fast | 7,486 | 8,948,448 | 131,498 | **$0.947** |
| cfa | game-slow | 144 | 239,748 | 2,209,693 | **$0.908** |
| cfb | game-slow | 141 | 234,768 | 2,123,402 | **$0.873** |
| fabricate | chat | 114 | 2,052,041 | 481,313 | **$0.398** |
| observe | chat | 119 | 2,132,071 | 431,930 | **$0.386** |
| lexicon | chat | 118 | 2,156,919 | 207,546 | **$0.299** |
| research | chat | 118 | 2,064,463 | 181,403 | **$0.279** |
| **fleet** | | **12,962** | **29,754,066** | **5,932,477** | **$5.349** |

Note the shape: the fast games are **prompt-dominated** (70% of all prompt chars) while the
connect-four players are **completion-dominated** (M2.7-highspeed always reasons; raw content
averages 15,345 chars against `max_tokens: 6000`). A request-count budget would price these two
workloads identically and be wrong about both. A USD budget prices them correctly.

**Mechanism: a continuous-refill token bucket denominated in dollars.** Refill rate = the daily
cap spread evenly per second; capacity = the hourly burst allowance. One mechanism delivers both
windows.

| Class | Measured $/day | **Daily cap** | **Refill ($/s)** | **Capacity ($)** = hourly burst | Headroom |
|---|---|---|---|---|---|
| `chat` | 0.279–0.398 | **$1.50** | 1.736e-5 | **$0.25** | 3.8–5.4× |
| `game-slow` | 0.873–0.908 | **$3.00** | 3.472e-5 | **$0.50** | 3.3–3.4× |
| `game-fast` | 0.947–1.259 | **$4.00** | 4.630e-5 | **$0.70** | 3.2–4.2× |
| **global** | 5.349 | **$14.00** | 1.620e-4 | **$2.50** | **2.6×** |

Design notes on these numbers:

- **Global ($14) is deliberately tighter than the sum of the per-citizen caps ($20).** One fully
  compromised `game-fast` citizen burning its whole $4.00 still leaves $10 for the other seven,
  whose combined normal usage is $4.40. Compromise of one citizen cannot starve the rest.
- **Capacity is sized against the *expensive* request, not the normal one.** `game-fast`
  capacity $0.70 ÷ $0.0145 worst-case = **48 maximal requests absorbable from a full bucket**;
  meanwhile a normal 2048a call costs $0.000127, so the bucket holds ~5,500 normal calls. The
  capacity parameter is doing anti-burst work, and the refill rate is doing sustained-rate work.
- **Which limit binds, by design.** At the `game-fast` rate ceiling of 30/min, maximal requests
  would cost $0.43/min = $26/hr — vastly over the $0.167/hr refill. So for expensive requests
  **the cost bucket binds long before the rate bucket**, and for cheap requests the rate bucket
  binds first. That split is the direct answer to Codex finding 2: rate limits bound requests,
  cost buckets bound dollars, and the cost bucket is always the one that catches an attacker
  who is optimizing for spend.
- **No reset boundary to game.** Continuous refill means there is no midnight rollover handing
  an attacker a fresh full daily budget at 23:59. The daily ledger (§4.5) exists for
  *monitoring* only and has **no enforcement role**, precisely so that its rollover is not a
  bypass.

### 4.5 Persistence — surviving restart without DoS-on-restart and without fail-open

State: `~/.local/state/eol-broker/budget.json`, mode **600** in a **700** dir, owner `ubuntu`.
Unreachable from any citizen (they can only reach `10.153.1.1:8788`).

```json
{"v": 1, "saved_at": 1754582400.12, "cold_starts": [1754500000.0],
 "buckets": {"observe": {"cost": 0.2213, "req": 12.0},
             "__global__": {"cost": 2.1044, "req": 135.0}},
 "ledger": {"2026-08-07": {"observe": {"calls": 119, "ptok": 710690, "ctok": 143977, "usd": 0.386}}}}
```

- Written atomically (`tmp` + `os.replace`) every **30 s** and on **SIGTERM**. Worst-case
  accounting loss on `SIGKILL` is 30 s ≈ $0.0055 of global budget. Acceptable.
- **On restart, apply elapsed-time refill capped at capacity.** This is the anti-DoS-on-restart
  property: a broker down 3 hours comes back with every bucket **full**, so a restart never
  starves citizens. It is **not** fail-open, because the refill is capped at capacity (one
  hour's worth) — a 3-hour outage grants one hour of budget, not three.
- **Missing or corrupt state:** start every bucket at **capacity ÷ 2**, log **ALARM**, and
  append `now` to `cold_starts`. Citizens keep working immediately (no DoS), while an induced
  state loss grants at most half a bucket.
- **Crash-loop guard (this is the real hole in naive persistence).** `Restart=always` plus a
  crash on a poison request would otherwise mean *unbounded budget resets* — every restart
  refills the buckets. So: **if `cold_starts` shows ≥3 cold starts within the trailing hour,
  start buckets at capacity ÷ 8 and raise CRITICAL.** Additionally set
  `StartLimitIntervalSec=60`, `StartLimitBurst=5` on the unit so systemd itself stops the loop.
  A crash-looping broker is a paging event regardless; unbounded budget resets are worse than
  downtime.
- **Ledger:** append-only per-UTC-day, per-citizen `{calls, prompt_tokens, completion_tokens,
  usd}`. Retained 90 days. This is the artifact reconciled against the console in §2.4 (#2), and
  the source of the day-over-day comparison. **It never gates a request.**

### 4.6 Count-only mode (mandatory before enforcement)

Module constant `ENFORCE = False` initially. In count-only mode the broker performs the full
reservation/true-up cycle, logs every would-be 429 with its reason and the bucket level, and
**forwards the request anyway**. Given that the players degrade *silently* under 429, arming
enforcement without a measured soak is the highest-risk act in 3b. Required soak:

- ≥24 h covering a full fast-game cycle, with the piloted VM live.
- Exit criterion: **zero** would-be cost-bucket 429s, and observed minimum bucket level ≥60% of
  capacity for every citizen. That empirically confirms the 3.2–5.4× headroom before it becomes
  load-bearing. If any bucket dips below 60%, raise that class's cap and re-soak — do not arm.

### 4.7 Thresholds and actions

| Condition | Response to citizen | Alarm |
|---|---|---|
| Request bucket empty | **429** + `Retry-After: 5` | Logged; WARN if >10 in 5 min |
| **Cost bucket < reservation** | **429** + `Retry-After: 60` | **ALARM immediately** — with 3.2×+ headroom this is never normal; it means runaway or compromise |
| Bucket level <50% of capacity for 10 consecutive min | none (still serving) | **WARN** + daily digest |
| Disallowed model / route / oversize / bad `max_tokens` / `n≠1` / `stream` / unknown `X-EOL-Citizen` | 400 / 403 / 413 | **CRITICAL** — normally exactly 0; the harness cannot emit these |
| Upstream `base_resp 1002` | 502 to citizen | **CRITICAL** — broker cannot cause this; implies a second consumer on the key |
| Upstream `base_resp 1008` | 502 to citizen | **CRITICAL** — wallet drained |

**Circuit breaker.** On 1002 or 1008, stop forwarding `/minimax/*` for **60 s** (return 429),
then allow a single probe request. Without this, 8 citizens retry-storm a rate-limited or
bankrupt account and turn a $0 failure into an alarm flood. `/arena/leave` is **exempt from the
breaker** (§3.3) — seats release even when inference is entirely dead.

**Explicitly NOT actions of the broker:**
- ❌ Never 5xx-or-hang on budget exhaustion. Only 429/400/403 — statuses the harness already
  treats as a transient miss.
- ❌ Never fail open. A bucket that cannot be evaluated denies.
- ❌ **Never stop or kill a citizen VM.** That would be a self-DoS lever reachable from a
  compromised citizen (drive your own budget to zero, get your VM killed), and an automated
  stop risks a non-graceful shutdown that orphans a seat. Stopping a VM stays a human action via
  graceful `lxc stop`. This preserves the fleet cardinal invariant.

**Notification transport:** the broker invokes `~/.config/eol-broker/notify.sh <level> <one-line
reason>` (700, owner `ubuntu`), rate-limited to **1 per 15 min per (bucket, level)**. The broker
does not know or care what the script does. Notification content never includes a key, a seat
token, an `EOL_BROKER_ID`, or a request/response body.

### 4.8 Logging

Per the fleet logging rules (outbound tools log only non-read ops; no flooding): log **startup**
(including `PRICES_ASOF` age and the loaded caps), **every 429 with reason and bucket level**,
**every 400/403/413 with reason**, **upstream errors**, the **cold-start counter**, and a
**5-minute rolled-up counter line** (`calls, usd, 429s by reason` per citizen). **Never** log a
request or response body, the key, a seat token, or an `EOL_BROKER_ID` (log the citizen *name*
resolved from it). Log file 600 in a 700 dir; escape control characters.

---

## 5. Residual: what a root-compromised citizen can still spend

**Assumptions:** full root in one citizen VM. It holds its own `EOL_BROKER_ID` and the seat
token. It does **not** hold the MiniMax key. Its only network reach is `10.153.1.1:8788`
(sibling UFW component). It can rewrite the harness freely, so `--model`, `max_tokens`, prompt
size and call rate are all fully attacker-chosen — the clamps in §3 are the only thing standing.

### 5.1 One compromised citizen

| Class | First hour (from a full bucket) | Sustained | Per day |
|---|---|---|---|
| `chat` | $0.25 + $0.0625 = **$0.3125** | **$0.0625/hr** | **≈$1.75** |
| `game-slow` | $0.50 + $0.125 = **$0.625** | **$0.125/hr** | **≈$3.50** |
| `game-fast` | $0.70 + $0.1667 = **$0.867** | **$0.1667/hr** | **≈$4.70** |

In tokens, at the maximal per-request mix (16,384 prompt + 8,000 completion, $0.0145):
a `game-fast` citizen's $4.70/day ≈ **324 maximal requests/day ≈ 5.3M prompt + 2.6M completion
tokens/day**. Its *request* bucket would permit 1,800/hr = 43,200/day — **so cost binds at
0.75% of the rate allowance.** That gap is the design working as intended.

### 5.2 All eight compromised simultaneously

The global bucket binds, not the sum of per-citizen caps:
**$2.50 (capacity) + $14.00 (day-1 refill) ≈ $16.50 on day one, $14.00/day thereafter.**
Ceiling: ≈**$430/month** — well inside the $100 wallet's alert-and-refill loop, which means the
Balance alert fires with days of warning rather than after the fact.

### 5.3 Versus the pre-3b status quo (stolen unlimited key)

| | Pre-3b (key on all 8 VMs) | Post-3b |
|---|---|---|
| Where it works from | **Anywhere on the internet** | Only from inside citizenbr0, to one host-local port |
| Endpoints reachable | **All of them** — chat, video (Hailuo/H3), music, voice-clone (Q8: unpriced, but the expensive product lines) | `POST /v1/chat/completions` only |
| Models | Any MiniMax model | 2 allowlisted |
| Prompt size | Unbounded (>512k tier, 2× price) | ≤16,384 tokens |
| `max_tokens` / `n` | Unbounded | ≤8,000 / n=1 |
| Rate ceiling | MiniMax account limits: **500 RPM / 20,000,000 TPM** on M2.7 | 90 RPM global, and cost binds first |
| **Theoretical $/day** | 20M TPM × $1.20/M output = **$24/min = $1,440/hr ≈ $34,560/day** (all-input at $0.30/M still ≈ $8,640/day) | **≈$14–16.50/day** |
| Natural stop | **None if Autobilling is on**; balance if off | Broker buckets, then wallet balance |
| Detection | No per-key usage alerting documented — persists until the bill is noticed | 5 in-broker detectors + provider Balance alert |
| Rotation cost | 8 VM edits, 8 restarts, 8 seat-orphan risks → in practice, never | 1 file edit + 1 service restart, ~30 s |

**Reduction: ~2,000× on the theoretical ceiling** (34,560 → 16.5), with the residual confined to
text chat-completions on two allowlisted models from one host-local port.

The $34,560/day figure is a *rate-limit* ceiling, not a promise MiniMax would serve it; in
practice the wallet balance gates it. That is exactly why §2.1's "Autobilling OFF" step is the
highest-leverage single action in this whole component — it is what makes the wallet a gate
instead of a meter.

### 5.4 What this design does NOT contain

Stated plainly so it is not mistaken for coverage:

- **A gdc-ai host compromise recovers the full unlimited key.** 3b moves the key from 8 weak
  boundaries to 1 strong one; it does not eliminate the boundary. The wallet balance
  (§2.1) and the Balance alert are the only controls that survive it — which is why the
  provider-side posture is specified first and is not optional.
- **A compromised citizen can still burn its own budget with garbage prompts**, degrading its
  own play quality. That is inside the accepted residual.
- **The broker cannot bound spend it does not see.** Weekly console reconciliation (§2.4 #2) is
  manual, because MiniMax documents no pay-as-you-go usage API.

---

## 6. Implementation checklist (ordered; each step independently reversible)

1. Console: **Autobilling OFF**; fund wallet **$100**; **Balance alert $60**. *(Reversible; zero fleet impact.)*
2. Console: verify Q1–Q6. If Teams-with-wallet is real, create Team `eol` and put Key A there.
3. Console: create **Key A** `eol-broker-<yyyymmdd>`. Write `~/.config/eol-broker/minimax.env` (600, ubuntu).
4. Implement clamps (§3.1, §3.2), two-phase accounting (§4.2), buckets (§4.3, §4.4), persistence (§4.5), alarms (§4.7), logging (§4.8). Constants at module top, `ENFORCE=False`.
5. Provision `EOL_BROKER_ID` generation + the `id → name → class` map (host-side, 600).
6. Start `eol-broker.service` with `StartLimitIntervalSec=60`, `StartLimitBurst=5`. Soak ≥24 h in count-only against replayed io-log traffic.
7. Cut over **`research`** only: `MINIMAX` → broker, provision `EOL_BROKER_ID`, delete `/root/eol/minimax.env` on that VM. **No UFW change.** Soak ≥24 h.
8. Arm `ENFORCE=True` only if the §4.6 exit criteria pass.
9. Cut over the remaining 7 one at a time; **2048a and wordlea last**.
10. Sibling component applies the fleet-wide UFW re-lock.
11. **Delete Key B** in the console. **Prove it is dead** with one host-side `curl`. Record the result.
12. Add the weekly console-reconciliation step to the operating cadence.

---

## Sources

- [MiniMax — Rate Limits](https://platform.minimax.io/docs/guides/rate-limits)
- [MiniMax — Pay as You Go](https://platform.minimax.io/docs/guides/pricing-paygo)
- [MiniMax — Prerequisites](https://platform.minimax.io/docs/guides/quickstart-preparation)
- [MiniMax — About Account (FAQ)](https://platform.minimax.io/docs/faq/about-account)
- [MiniMax — Token Plan Overview](https://platform.minimax.io/docs/token-plan/intro)
- [MiniMax — Token Plan FAQ](https://platform.minimax.io/docs/token-plan/faq)
- [MiniMax — API Overview](https://platform.minimax.io/docs/api-reference/api-overview)
- [MiniMax — Text Generation (response schema, error codes)](https://platform.minimax.io/docs/api-reference/text-post)
- *(third-party, UNVERIFIED)* [minimax-ai.chat — Token Plan / Teams](https://minimax-ai.chat/docs/minimax-token-plan/)
- *(third-party, describes a self-hosted gateway — NOT MiniMax's console; disregarded)* [minimax-m2.com — API Key Management](https://minimax-m2.com/docs/api/api-keys)

Measured fleet data: read-only from `/home/ubuntu/eol/logs/*/*20260806.jsonl` on gdc-ai
(12,962 calls) and the harness sources `~/eol-wip/speak.py`,
`~/eol-examples/house/{cf,g2048,wordle}_player.py`. No state was modified.
