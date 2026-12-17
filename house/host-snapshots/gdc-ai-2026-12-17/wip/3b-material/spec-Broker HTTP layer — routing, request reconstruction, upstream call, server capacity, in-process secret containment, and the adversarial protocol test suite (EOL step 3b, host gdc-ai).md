# RESIDUAL: Assuming a citizen VM is fully root-compromised and the model is permanently prompt-injected, what remains reachable is exactly this, and nothing else:

1. INFERENCE, bounded three ways. The attacker can issue MiniMax chat completions through the broker as ITSELF only (its own `X-Eol-Auth`, unspoofable across citizens), at 1 concurrent request, rate-limited by the quota component, and — the part rate limiting alone does not give — SPEND-bounded, because the broker's canonical rebuild pins `model` to a 2-element allowlist and `max_tokens` to <= 2500 and rejects `n`/`stream`/every unknown key. The MiniMax API key itself is never in the VM, never in the broker's environment or argv, never logged, and never in a response.

2. ARENA PARTICIPATION, through 11 exact routes. It can read rooms and the lobby, post messages, submit moves, join and leave — for its own seat only. It cannot reach `/admin/*`, `/mcp`, `/api/v1/watcher`, `/api/v1/status`, `/api/v1/scores`, or the static site, because none of those are in the route table. Under `SEAT_TOKEN_MODE = "broker_held"` it holds no arena credential at all (a placeholder string), and holds at most ONE seat forever, so "spam /join to farm tokens and fill rooms" is not a reachable state. Under `passthrough` it holds one rotatable 48-hex seat token.

3. NOTHING ELSE ON THE NETWORK. Egress is one host IP on three TCP ports. No DNS, no Cloudflare range, no Akamai range, no arbitrary Host header, no CONNECT, no redirect to follow (the broker returns 502 on any upstream 3xx and never forwards `Location`), no `report-to` or `alt-svc` beacon, no proxy environment variable to repoint an upstream. `security.port_isolation` already prevents reaching peer citizens directly, and the broker is the only path between them — where per-citizen identity and per-citizen concurrency mean one compromised citizen cannot spend another's quota, release another's seat, or starve another's inference, arena reads, or seat release.

What it explicitly CANNOT do that it can today: obtain the MiniMax API key; spend without bound on a model of its choosing; reach any Cloudflare-fronted host by SNI pivot; exfiltrate over DNS; deny inference or arena service to the other seven citizens; or prevent the other seven from releasing their seats.

The one residual this design bounds but does not eliminate: if the broker process is SIGKILLed while citizens are seated, seats orphan until the arena's own idle reaper reclaims them. `Restart=always`, the 0600 persisted seat registry, and `ExecStop=--release-all` narrow it; nothing makes it impossible. It is tested (T-S11, T-E6) rather than asserted away.

> All facts below marked **[M]** were measured read-only on gdc-ai 2026-08-07 during this spec's authoring. Nothing was mutated.

---

# 0. What this component is, and the one structural idea

`eol-broker.py` — a host-side, stdlib-only, key-injecting reverse proxy on `gdc-ai`, in front of exactly two upstreams. It is the only thing 8 hostile-by-assumption citizen VMs can reach.

Codex's two standing charges against the v1 plan are answered by **one structural decision**, stated up front because everything else follows from it:

### Decision D1 — three independent listeners, not one server with three routes.

| Lane | Bind | Carries | Why separate |
|---|---|---|---|
| **INFER** | `10.153.1.1:8788` | MiniMax chat completions | The expensive, slow (90 s), attacker-prized path |
| **ARENA** | `10.153.1.1:8789` | room reads, `/join`, `/messages`, `/moves`, `/me`, `/leave`, `/lobby`, `/.well-known/participate` | Normal operation |
| **RELEASE** | `10.153.1.1:8790` | `POST …/leave` **only** | Seat release must survive total saturation of the other two |

Each lane is a **separate listening socket** with its **own** `listen()` backlog, accept loop, admission counters, bounded work queue, worker pool, deadlines, and byte caps. There is **no shared executor and no shared queue**. Saturating INFER cannot consume an ARENA worker; saturating both cannot consume a RELEASE worker. This is the fix for *"Any one citizen can deny inference and arena service to all eight"* and for *"a down/throttled broker orphans seats at SIGTERM."*

### Decision D2 — per-citizen concurrency cap = 1 on every lane.

**[M]** `grep -n 'import threading|Thread(|multiprocessing|concurrent'` across `speak.py`, `cf_player.py`, `g2048_player.py`, `wordle_player.py` → **no matches**. Every harness is a single-threaded serial loop. Therefore **one citizen's legitimate in-flight request count is exactly 1 per lane.** A second concurrent request from the same identity is, by measurement, never legitimate → `429` immediately.

Consequence, and it is the whole capacity argument: with 8 citizens and a per-citizen cap of 1, the maximum number of *authenticated* concurrent requests a lane can ever hold is 8. Pool sizes below are ≥ 16. **A lane can never be saturated by authenticated traffic.** The only residual saturation vector is *pre-authentication* connections (slowloris), which D3 bounds.

### Decision D3 — pre-auth connections are bounded at `accept()`, before a single byte is read.

Admission runs in `verify_request()`, on the accept thread, before any `recv`. Combined with an **absolute** (not per-recv) header deadline enforced by a reaper thread, the maximum time a citizen can hold a worker without authenticating is `header_deadline`, and the maximum number it can hold is `preauth_conns_per_ip`.

### Decision D4 — identity is a broker credential, never a source IP.

Source IP is **[M]** DHCP-assigned (no `ipv4.address` on the `default` profile NIC) and spoofable (**[M]** `security.mac_filtering: "true"`, `security.port_isolation: "true"`, **no `security.ipv4_filtering`**). Quota/identity therefore keys on `X-Eol-Citizen` + `X-Eol-Auth` (§2.5), compared with `hmac.compare_digest`. Source IP is used **only** as the coarse pre-auth connection-budget key, where spoofing costs the attacker nothing it does not already have (it can already open connections). This is the fix for Codex Critical 3.

---

# 1. ROUTING — the canonical parsed route table

## 1.1 Constants

```python
BIND_IP   = "10.153.1.1"

UP_INFER  = ("api.minimax.io",   "https://api.minimax.io")
UP_ARENA  = ("end-of-line.chat", "https://end-of-line.chat")

# Literal room enum. Mirrors src/shared/rooms.ts ROOMS[].id exactly. [M]
# Kept as a literal list, NOT a regex: a room id is never attacker-chosen.
ROOMS = frozenset({
    "grid-lobby", "the-sanctum", "io-tower", "end-of-line", "sea-of-simulation",
    "connect-four", "light-cycles", "chess", "holdem", "reversi", "gomoku",
    "checkers", "nim", "2048", "wordle", "minesweeper", "mastermind",
})
```

## 1.2 The table

Matching is on the triple **(lane, method, parsed-path-shape)**. Nothing else routes. There is **no** `/arena/<rest>` catch-all, no prefix match, no regex over the whole path, no default handler.

| # | Lane | Method | Literal path shape | Query | Upstream URL the broker **constructs** |
|---|---|---|---|---|---|
| R1 | INFER | `POST` | `/v1/chat/completions` | must be absent | `https://api.minimax.io/v1/chat/completions` |
| R2 | ARENA | `GET` | `/api/v1/rooms/{room}` | absent | `https://end-of-line.chat/api/v1/rooms/{room}` |
| R3 | ARENA | `GET` | `/api/v1/rooms/{room}` | `since={n}` | `…/api/v1/rooms/{room}?since={n}` |
| R4 | ARENA | `GET` | `/api/v1/rooms/{room}/me` | absent | `…/api/v1/rooms/{room}/me` |
| R5 | ARENA | `POST` | `/api/v1/rooms/{room}/join` | absent | `…/api/v1/rooms/{room}/join` |
| R6 | ARENA | `POST` | `/api/v1/rooms/{room}/messages` | absent | `…/api/v1/rooms/{room}/messages` |
| R7 | ARENA | `POST` | `/api/v1/rooms/{room}/moves` | absent | `…/api/v1/rooms/{room}/moves` |
| R8 | ARENA | `POST` | `/api/v1/rooms/{room}/leave` | absent | `…/api/v1/rooms/{room}/leave` |
| R9 | ARENA | `GET` | `/api/v1/lobby` | absent | `…/api/v1/lobby` |
| R10 | ARENA | `GET` | `/.well-known/participate` | `format=text` | `…/.well-known/participate?format=text` |
| R11 | RELEASE | `POST` | `/api/v1/rooms/{room}/leave` | absent | `…/api/v1/rooms/{room}/leave` |

`{room}` ∈ `ROOMS` (exact string, case-sensitive). `{n}` ∈ `^[0-9]{1,10}$` interpreted as `int`, re-emitted as `str(int)`.

Derivation of closure — this is the complete set of arena calls the four harnesses make **[M]**:
`speak.py:1002 arena(room,"?since=%d")` → R3; `:1069 /leave` → R11; `:1110 /me` → R4; `:1115 /join` → R5; `:1158 "?since=1"` → R3; `:1297 /leave` (mid-move) → R8; `:1355 /messages` → R6; `:231 PARTICIPATE` → R10; `:593 LOBBY` → R9. Players: `/leave` (R11 via `_release`), `/join` R5, `/me` R4, `/moves` R7.

R8 and R11 are the same upstream call on two lanes deliberately: R8 serves the **mid-move** leave (normal operation, arena lane); R11 serves **`_release()` at exit** (the cardinal invariant, dedicated lane). §1.6 gives the 3-line harness change.

**What the table structurally denies** — and these are all live routes on the same origin **[M]** (`src/worker/index.ts`): `/admin/state`, `/admin/rooms/:id`, `/admin/rooms/:id/history`, `/admin/rooms/:id/kick|clear|reset`, `/admin/bans` (GET/POST/DELETE), `app.all('/mcp')`, `POST /api/v1/watcher`, `GET /api/v1/status`, `GET /api/v1/scores[/:game]`, `GET /api/v1/rooms`, `GET /api/v1/participate`, `GET /api/v1`, and the entire `ASSETS` static catch-all. **[M]** the arena mounts rooms as `app.all('/api/v1/rooms/:id')` and `app.all('/api/v1/rooms/:id/:action')` — *any* HTTP method reaches the room object. The broker is strictly narrower than its upstream, on purpose.

## 1.3 Path validation — reject list, evaluated in this exact order

`self.path` from `BaseHTTPRequestHandler.parse_request()` is the **raw** request target; **[M]** `http/server.py` performs no percent-decoding and no normalisation. Every check below is on those raw bytes.

| # | Condition | Response |
|---|---|---|
| P1 | `len(path) > 200` | `414` |
| P2 | any byte not in `[\x21-\x7e]` (control, space, DEL, non-ASCII, NUL, CR, LF, TAB) | `400` |
| P3 | `"%"` in path — **any** percent-encoding at all | `400` |
| P4 | `"\\"` in path | `400` |
| P5 | not `path.startswith("/")` — kills absolute-form `GET https://evil/…`, authority-form, and `*` | `400` |
| P6 | `path.startswith("//")` — protocol-relative | `400` |
| P7 | `"//"` anywhere in path (duplicate separators) | `400` |
| P8 | `"#"` in path | `400` |
| P9 | `path.count("?") > 1` | `400` |
| P10 | any segment of the path part equals `"."` or `".."`, or path ends `"/."`/`"/.."` | `400` |
| P11 | path part ends with `"/"` (trailing slash) and is not exactly `"/"` | `404` |
| P12 | after split on the single `?`: the path part is not a literal table entry for this lane and method | `404` |
| P13 | the query part is present but the matched route declares `Query: absent`, or is present and does not match the route's **anchored full-string** regex | `400` |

P3 is absolute, not a partial mitigation: **no route in the table requires any percent-encoded byte**, so rejecting `%` outright eliminates `%2f`, `%5c`, `%2e%2e`, `%00`, double-encoding, overlong UTF-8, and encoded-CRLF in one rule with zero legitimate loss.

Query strings are **never forwarded**. They are re-**generated**: R3 emits `?since=` + `str(int(m.group(1)))`; R10 emits the literal `?format=text`. `?since=1&foo=bar` fails P13 (anchored `^since=[0-9]{1,10}$`) → `400`. There is no code path in which a client-supplied query byte reaches an upstream.

```python
_SINCE_RE  = re.compile(r"\Asince=([0-9]{1,10})\Z")
_FORMAT_RE = re.compile(r"\Aformat=text\Z")
```
Use `\A…\Z`, **not** `^…$` — `$` matches before a trailing newline in Python and would admit `since=1\n`.

## 1.4 Method validation

Allowed request methods, per lane, are only those in the table. Anything else — including `HEAD`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`, `TRACE`, `CONNECT`, lowercase `get`, and `GET\t` — is `405` with a fixed body and **no `Allow` header** (do not enumerate). `CONNECT` additionally fails P5 (authority-form target has no leading `/`). The broker never opens a tunnel and has no `CONNECT` code path at all.

`self.request_version` must be exactly `HTTP/1.0` or `HTTP/1.1`; anything else → `505`.

## 1.5 Lane/route cross-check

A route is dispatchable only if `route.lane is self.server.lane`. `POST /v1/chat/completions` on 8789 → `404`. `GET /api/v1/lobby` on 8790 → `404`. The lane is a property of the listening socket, not of anything the client sends, so it cannot be forged.

## 1.6 Harness change required by the RELEASE lane (3 lines per script, 4 scripts)

```python
BROKER        = "http://10.153.1.1"
ARENA         = f"{BROKER}:8789/api/v1/rooms"
ARENA_RELEASE = f"{BROKER}:8790/api/v1/rooms"      # exit-path leave ONLY
MINIMAX       = f"{BROKER}:8788/v1/chat/completions"
```
```python
def arena(room, path, body=None, key=None, timeout=25, base=ARENA):
    r = urllib.request.Request(f"{base}/{room}{path}", data=data, method=...)
```
and in `_release()` only: `arena(room, "/leave", {}, key=SEAT_KEY, timeout=5, base=ARENA_RELEASE)`.
(Players: same, minus the `room` argument — their `arena()` closes over module-level `ROOM`.)

The `--tools`-off A/B invariant is untouched: §2.4 makes the INFER request body **byte-identical** to what the harness serialises today, and the destination URL change is identical across both A/B arms.

---

# 2. REQUEST RECONSTRUCTION

## 2.0 The rule

**No client request object, and no client header, is ever forwarded to any upstream.** The upstream `Request` is constructed from scratch. Client-controlled bytes that reach an upstream are exactly three, all re-derived:

1. the JSON body, **re-serialised** from a validated in-memory object (§2.4);
2. the room id, drawn from the 17-element `ROOMS` enum;
3. the `since` integer, re-emitted as `str(int(...))`.

Everything else is a constant. This collapses hop-by-hop leakage, header injection, request smuggling into the upstream, and `Host`-header repointing into a single class that cannot occur, rather than a set of filters that must each be correct.

## 2.1 Headers reaching the upstream — the complete generated set

**INFER (R1) → api.minimax.io**

| Header | Value |
|---|---|
| `Host` | `api.minimax.io` (derived by urllib from our pinned URL) |
| `Authorization` | `Bearer ` + the MiniMax key, from broker memory |
| `Content-Type` | `application/json` |
| `Content-Length` | `str(len(canonical_body))` |
| `Accept` | `application/json` |
| `Accept-Encoding` | `identity` |
| `User-Agent` | `EndOfLineCitizen/1.0 (+https://end-of-line.chat)` |
| `Connection` | `close` (urllib sets this itself — **[M]** `urllib/request.py:1329`) |

**ARENA / RELEASE (R2–R11) → end-of-line.chat**

Same as above except: `Host: end-of-line.chat`; `Authorization: Bearer <seat token>` per §2.5.2 (omitted entirely for R2/R3/R5/R9/R10, which the harness sends unauthenticated **[M]**); `Content-Type`/`Content-Length` present only when there is a body.

**Forwarded from the client: nothing. The empty set.**

`add_unredirected_header()` is used for all of them so no handler can strip or re-add them.

**[M]** `urllib.request.AbstractHTTPHandler.do_request_` will inject `Content-type: application/x-www-form-urlencoded`, `Content-length`/`Transfer-encoding: chunked`, `Host`, and `User-agent: Python-urllib/3.12` **only if absent**. Every one of those names is set explicitly above, so no urllib default ever reaches an upstream. Verify with the §6 assertion T-U1.

## 2.2 Inbound header policy — caps and rejections

**[M]** stdlib gives `_MAXLINE = 65536` and `_MAXHEADERS = 100` (`http/client.py:111-112`), surfaced by `http/server.py` as `431`/`414`. Those are far looser than anything legitimate. Tighten explicitly, after `parse_request()` returns and **before** authentication:

| # | Condition | Response |
|---|---|---|
| H1 | request line > 512 bytes | `414` |
| H2 | `len(self.headers.keys()) > 24` | `431` |
| H3 | any single header line > 1024 bytes (sum of name+value+2 > 1024) | `431` |
| H4 | total header block > 8192 bytes | `431` |
| H5 | any header name not matching `\A[A-Za-z0-9!#$%&'*+.^_`|~-]+\Z` (RFC 9110 token) | `400` |
| H6 | any header **value** containing a byte outside `[\x20-\x7e\x09]` | `400` |
| H7 | `Transfer-Encoding` present, in any casing, with any value | `400` |
| H8 | `len(self.headers.get_all("Content-Length") or []) > 1` | `400` |
| H9 | `Content-Length` present and not matching `\A[0-9]{1,9}\Z` | `400` |
| H10 | method is `GET` and `Content-Length` present and `!= "0"` | `400` |
| H11 | method is `POST` and `Content-Length` absent | `411` |
| H12 | `Content-Length` > lane `max_request_bytes` | `413` |
| H13 | `Expect` header present (any value) | `417` |
| H14 | `Content-Type` present and not `application/json` (optionally `; charset=utf-8`) on a POST | `415` |
| H15 | `Upgrade` header present | `400` |
| H16 | any of `Connection`, `Proxy-Connection`, `Keep-Alive`, `TE`, `Trailer`, `Proxy-Authorization`, `Proxy-Authenticate` present with a value naming another header | ignored — never forwarded (§2.0), no rejection needed |

**H7 is a hard reject, not a chunked-decoder.** Justification, not assumption: **[M]** `urllib/request.py:do_request_` only falls back to `Transfer-encoding: chunked` when `_get_content_length()` returns `None`, and all four harnesses pass `data=json.dumps(...).encode()` — a `bytes` — for which the length is always computable. Therefore **no legitimate request is ever chunked**, and the broker has no chunked-input code path to get wrong. Duplicate-`Content-Length` (H8) and TE-vs-CL smuggling are eliminated by construction, and `protocol_version = "HTTP/1.0"` (§4.4) means one request per connection, so cross-request smuggling has no second request to desynchronise onto.

`Expect: 100-continue` is refused (H13) rather than handled — **[M]** `BaseHTTPRequestHandler.handle_expect_100` (`http/server.py:377`) would otherwise emit a `100 Continue`, giving an unauthenticated peer a way to make the broker write before it has decided anything.

## 2.3 Body read — bounded, deadline-guarded, never `rfile.read(n)` unguarded

`self.rfile.read(n)` on a socket-backed buffered reader blocks until `n` bytes or EOF; a per-recv `settimeout` does not stop a peer dripping one byte every second. The body is read in a bounded loop under the **absolute** deadline armed in §4.3:

```python
def _read_body(self, n):
    if n == 0:
        return b""
    self.server.rearm(self.connection, self.server.lane.body_deadline)
    buf, got = bytearray(), 0
    while got < n:
        chunk = self.rfile.read(min(16384, n - got))
        if not chunk:                      # EOF or reaper shutdown()
            raise _ShortBody()
        buf += chunk
        got += len(chunk)
    return bytes(buf)
```

`Content-Length` is trusted only as a *ceiling already checked against the lane cap* (H12). Exactly `n` bytes are read; a peer that declares 100 and sends 40 gets `400 short_body` when the deadline fires. Bytes on the socket **beyond** `Content-Length` are never read — the connection closes (§4.4), so a trailing pipelined request is discarded, not parsed.

## 2.4 INFER body — canonical rebuild (this is also where spend is bounded)

Codex Critical 2: *request-rate limits do not bound MiniMax spend — the attacker picks model and max_tokens.* The HTTP layer closes it at reconstruction, because reconstruction is the only place the body is a Python object.

Parse `json.loads(body)`. Then:

| # | Rule | Response on violation |
|---|---|---|
| B1 | top level is a `dict` | `400` |
| B2 | key set ⊆ `{model, messages, max_tokens, temperature, tools, tool_choice}` — **exact allowlist**; `stream`, `n`, `logprobs`, `stop`, `top_p`, `presence_penalty`, `user`, `metadata`, unknown keys all rejected | `400` |
| B3 | `model` ∈ `MODEL_ALLOWLIST = {"MiniMax-M2.7-highspeed", "MiniMax-M3"}` | `400` |
| B4 | `max_tokens` is `int`, `1 <= max_tokens <= 2500` | `400` |
| B5 | `temperature` is `int`/`float`, `0.0 <= t <= 2.0` | `400` |
| B6 | `messages` is a list of exactly 2 dicts, roles exactly `["system","user"]`, each `{role, content}` with `content` a `str` | `400` |
| B7 | `len(system) + len(user) <= 220_000` characters | `413` |
| B8 | `tools`, if present, is a list of ≤ 4 dicts and serialises to ≤ 8192 bytes; `tool_choice`, if present, ∈ `{"auto","none","required"}` or is a dict serialising to ≤ 512 bytes | `400` |
| B9 | JSON nesting depth ≤ 12 (`_depth()` walk, iterative) | `400` |

`MODEL_ALLOWLIST` and `max_tokens ≤ 2500` are the two levers that convert "rate-limited" into "spend-bounded": the per-call ceiling is now `2500` output tokens on a known-price model, so the rate limiter's request/minute figure multiplies into a bounded dollars/minute. Without B3+B4 it does not.

**Rebuild, preserving byte-identity:**

```python
CANON_ORDER = ("model", "messages", "max_tokens", "temperature", "tools", "tool_choice")
canon = {k: obj[k] for k in CANON_ORDER if k in obj}
out   = json.dumps(canon).encode()          # default separators, ensure_ascii=True
```

**[M]** `generate()` builds its payload in exactly the order `model, messages, max_tokens, temperature` then conditionally `tools, tool_choice`, and serialises with a bare `json.dumps(payload)`. Python dicts preserve insertion order; `json.dumps` defaults are identical on both sides. Therefore `out` is **byte-identical** to what the harness produced, for every conforming request — the `--tools off ⇒ byte-identical request` A/B invariant survives the broker intact, and is asserted by test T-A1 (§6).

Sizing **[M]** — real payload bytes reconstructed from the on-VM io-logs:

| Citizens | n | p50 | p99 | max |
|---|---|---|---|---|
| chat (observe/research/fabricate/lexicon) | 2 205 | ~18.3 KB | ~34 KB | **38 983 B** |
| game (2048a/cfa/cfb/wordlea) | 53 132 | ~1.4–2.8 KB | — | **3 931 B** |

`INFER.max_request_bytes = 131_072` → **3.36×** the observed fleet maximum. (The v1 doc's 64 KB was 1.64× — too thin once `tools` and episodes grow the prompt.)

## 2.5 Identity and the seat token

### 2.5.1 Broker credential (D4)

Two headers, required on **every** request on **every** lane:

```
X-Eol-Citizen: <slot>          # \A[a-z0-9-]{1,24}\Z, must be a key in the table
X-Eol-Auth:    <64 lowercase hex>
```

Table `/etc/eol-broker/citizens.tsv`, mode `0640`, owner `root:eolbroker`, one `slot<TAB>hex64` per line, loaded once at startup into `dict[str,str]`. Compare with `hmac.compare_digest(supplied, expected)` — never `==`. Unknown slot, malformed header, missing header, or mismatch → `401`, fixed body `{"error":"unauthorized"}`, **no** `WWW-Authenticate`, and **no distinction between "unknown slot" and "bad secret"** (constant-shape response; do a dummy `compare_digest` against a fixed 64-hex string on the unknown-slot path so timing does not distinguish).

Ordering is load-bearing: **authenticate before reading the body.** A peer that fails auth never causes the broker to read 128 KiB.

A full-root escapee reads its own `X-Eol-Auth` out of its own VM. That is expected and acceptable: the credential's job is not to hide from the citizen, it is to stop citizen A from *spending citizen B's quota* or *releasing citizen B's seat* — which a spoofable source IP allows and this does not.

### 2.5.2 Seat token — two fully specified modes

`SEAT_TOKEN_MODE` is a module constant. **Ship v1 as `"passthrough"`; flip to `"broker_held"` after the pilot passes §6.** Both are specified so the flip requires no design work.

**[M]** the seat token is `mintToken()` = 24 random bytes hex-encoded → `\A[0-9a-f]{48}\Z` (`src/worker/identity.ts:32`), confirmed on-VM as a 48-byte file with no trailing newline.

```python
SEAT_RE = re.compile(r"\ABearer [0-9a-f]{48}\Z")   # arena-format-coupled; single point of change
```

**Mode `passthrough`** — client `Authorization` is *validated then re-emitted*, never copied:
- On R4/R6/R7/R8/R11 the header is required; must match `SEAT_RE` exactly → else `400 bad_seat_token`. This is a value gate, not a forward: the broker emits `"Bearer " + m.group_hex`, a freshly built string.
- On R2/R3/R5/R9/R10 an `Authorization` header, if present, is **dropped silently** (the harness sends none **[M]**).

**Mode `broker_held`** — the citizen never possesses a real seat token:
- Broker keeps `seats: dict[slot, {"room": str, "token": str}]`, one slot per citizen, persisted to `/var/lib/eol-broker/seats.json` (`0600`, atomic `os.replace` of a `0600` temp file in the same directory).
- On a `201` from R5 `/join`: extract the token from the upstream JSON, store `seats[slot]`, and **rewrite the response body** replacing the token with the constant placeholder `"broker-held"`. The citizen writes `broker-held` into `<slot>.token`.
- On R4/R6/R7/R8/R11: ignore the client `Authorization` entirely; inject `Bearer ` + `seats[slot]["token"]`. No entry → return a synthetic `401 {"error":"no_seat"}`, which is exactly the status **[M]** `speak.py:1110` already handles (`"seat gone; will be reborn"`).
- On a 2xx from R8/R11 `/leave`: delete `seats[slot]`.

This mode's payoff is direct: after full root compromise the escapee holds a string with no arena authority whatsoever.

**Confused-deputy control on `/join` (Codex Critical 4), active in both modes:** R5 is admitted only if `slot` currently has **no** live seat entry (`broker_held`) or has not joined within `JOIN_MIN_INTERVAL = 10 s` (`passthrough`), and at most `JOIN_MAX_PER_HOUR = 30` — over either → `429`. In `broker_held` this is structural: one citizen holds **at most one seat, ever**, so "spam /join to fill the room with seats" is not a reachable state.

## 2.6 ARENA body — schema-agnostic rebuild

Game move bodies vary per game and are not worth coupling to. Parse, constrain shape, re-serialise:

| # | Rule | Response |
|---|---|---|
| A1 | `json.loads` succeeds and yields a `dict` | `400` |
| A2 | nesting depth ≤ 6 | `400` |
| A3 | total keys (recursive) ≤ 64; any list ≤ 64 elements | `400` |
| A4 | `len(json.dumps(obj).encode()) <= 8192` — **[M]** matches the arena's own `LIMITS.MAX_BODY_BYTES = 8*1024` | `413` |

Emit `json.dumps(obj).encode()`. `ARENA.max_request_bytes = 16_384` (2× the arena's own cap, so the arena — not the broker — is the authority on its own limit); `RELEASE.max_request_bytes = 4_096` (**[M]** the exit-path leave body is the literal `{}`).

## 2.7 Inbound status code table

| Status | Fixed body | Cause |
|---|---|---|
| `400` | `{"error":"bad_request"}` | P2–P10, P13, H5–H10, H15, B*, A*, short body |
| `401` | `{"error":"unauthorized"}` | §2.5.1, or synthetic `no_seat` |
| `404` | `{"error":"not_found"}` | P11, P12, lane mismatch |
| `405` | `{"error":"method_not_allowed"}` | §1.4 |
| `411` | `{"error":"length_required"}` | H11 |
| `413` | `{"error":"too_large"}` | H12, B7, A4 |
| `414` | `{"error":"uri_too_long"}` | P1, H1 |
| `415` | `{"error":"unsupported_media_type"}` | H14 |
| `417` | `{"error":"expectation_failed"}` | H13 |
| `429` | `{"error":"rate_limited"}` + `Retry-After: 1` | D2 per-citizen concurrency, quota component, join gate |
| `431` | `{"error":"headers_too_large"}` | H2–H4 |
| `502` | `{"error":"upstream"}` | §3.5 |
| `503` | `{"error":"overloaded"}` | queue full (§4.2) |
| `504` | `{"error":"upstream_timeout"}` | §3.4 |
| `505` | `{"error":"version_not_supported"}` | §1.4 |

Bodies are **fixed literals**. No client input is ever reflected — no method, no path, no header, no exception text. `Retry-After` is the only conditional header the broker ever adds.

**Harness impact check** — `429`/`503` on INFER: **[M]** `speak.py` `generate()` returns `("", None, "http 429", None)` and the caller sets `action="error"` and falls through to the normal end-of-turn wait — **safe**. The three players swallow the exception, return empty text, and `choose()` falls back to a **local heuristic move** at the `MIN_MOVE_GAP` floor with **no backoff** — i.e. a throttle on the game citizens produces a sustained 16–22/min retry storm plus silent quality degradation. Two consequences this spec pins:
1. The broker's steady-state limits must sit **above** measured peak (**[M]** 2048a peak 19/min, sustained 17.4/min over 10 min; wordlea peak 22/min; fleet theoretical simultaneous peak ~57/min), so throttling is an abuse signal, not a normal-operation event.
2. Sustained `429` on INFER for one slot is a **loud** log event and the trigger for the operator kill path (`lxc stop <vm>` — graceful, never `--force`), because the harness itself will not back off. Flagged as **OQ-3**.

---

# 3. UPSTREAM CALL

## 3.1 TLS context — verification explicitly enforced

```python
_TLS = ssl.create_default_context()          # CERT_REQUIRED + check_hostname, but be explicit:
_TLS.check_hostname = True
_TLS.verify_mode    = ssl.CERT_REQUIRED
_TLS.minimum_version = ssl.TLSVersion.TLSv1_2
_TLS.options |= ssl.OP_NO_COMPRESSION
_TLS.set_alpn_protocols(["http/1.1"])
assert _TLS.check_hostname and _TLS.verify_mode == ssl.CERT_REQUIRED   # startup, fail hard
```
**[M]** verified on gdc-ai: opening `https://<arena-ip>/api/v1/lobby` through this context raises `URLError: [SSL: SSLV3_ALERT_HANDSHAKE_FAILURE]` — hostname/cert verification is genuinely enforced, not nominally configured. **[M]** OpenSSL 3.0.13, Python 3.12.3, Ubuntu 24.04.4.

Certificate verification — not DNS — is the control that makes upstream pinning meaningful: the broker resolves `api.minimax.io` / `end-of-line.chat` through the host resolver, and a hijacked answer cannot produce a valid certificate for the pinned hostname.

## 3.2 The no-redirect opener — exact construction

`urllib.request.urlopen()` and `build_opener()` both install `HTTPRedirectHandler`, so **redirects are followed by default**. Build a bare `OpenerDirector` and add *only* `HTTPSHandler`:

```python
def _make_opener():
    op = urllib.request.OpenerDirector()
    op.add_handler(urllib.request.HTTPSHandler(context=_TLS))
    op.addheaders = []                       # drop the default ('User-agent', 'Python-urllib/3.12')
    return op

OPENER = _make_opener()
```

**[M]** verified on gdc-ai, this exact object:
```
handle_open      : ['https']
handle_error     : {}                # no HTTPRedirectHandler, no HTTPDefaultErrorHandler
process_response : {}                # no HTTPErrorProcessor
process_request  : {'https': ['HTTPSHandler']}
```
and empirically: `op.open(Request("http://api.minimax.io/"))` returned **`302`, `Location: https://api.minimax.io/`, not followed**.

Four security properties follow from that handler chain, each of which is a *thing that cannot happen* rather than a filter:
- **No redirect is ever followed** — `handle_error` is empty, so `http_error_3xx` is never dispatched.
- **No exception on non-2xx** — `process_response` is empty, so `HTTPErrorProcessor` never converts a 4xx/5xx into `HTTPError`; the response object is returned for **all** statuses and one code path handles them.
- **No `ProxyHandler`** — `build_opener()` would have added one, which honours `http_proxy`/`https_proxy`/`ALL_PROXY` from the environment. A bare `OpenerDirector` ignores them, so no environment variable can repoint an upstream.
- **No `HTTPHandler`** — plaintext `http://` is not even dispatchable; `add_handler(HTTPSHandler)` alone means an `http://` URL raises `URLError: unknown url type`. Downgrade is impossible.

No `HTTPCookieProcessor` → no cookie jar, so `Set-Cookie` from one citizen's response can never be replayed onto another's request.

## 3.3 Upstream request construction

```python
req = urllib.request.Request(url, data=body_or_None, method=method)   # url built by §1.2, never client bytes
for name, value in generated_headers:            # §2.1 — the complete set
    req.add_unredirected_header(name, value)
resp = OPENER.open(req, timeout=lane.upstream_socket_timeout)
```

## 3.4 Timeouts — per-socket and absolute

`timeout=` is applied by `http.client` as the socket timeout for connect **and** each `recv`. That bounds stalls but not a slow-drip response, so pair it with an absolute deadline enforced by the read loop:

| Lane | `upstream_socket_timeout` | absolute `upstream_total` | client-side harness timeout **[M]** |
|---|---|---|---|
| INFER | 20 s | **85 s** | 90 s (`generate`), 130 s (cf), 45 s (2048) |
| ARENA | 8 s | **20 s** | 25 s (`arena`) |
| RELEASE | 2 s | **3.5 s** | 5 s (`_release`) |

Each `upstream_total` sits **below** the corresponding client timeout so the broker returns a clean `504` and the harness takes its existing error branch, rather than the client timing out mid-response and leaving the broker writing into a dead socket.

## 3.5 Response handling

```python
def _read_capped(resp, cap, deadline):
    chunks, total = [], 0
    while True:
        if time.monotonic() > deadline:
            raise _UpTimeout()
        b = resp.read(65536)
        if not b:
            return b"".join(chunks)
        total += len(b)
        if total > cap:
            raise _UpTooLarge()
        chunks.append(b)
```

Overflow behaviour: `_UpTooLarge` → close the upstream response, return **`502 {"error":"upstream"}`**, log `lane=… slot=… upstream_oversize`. The partial body is discarded, never forwarded — a truncated JSON body would be indistinguishable to the harness from a malformed model reply.

| Lane | `max_response_bytes` | Headroom over measured |
|---|---|---|
| INFER | 524 288 | **[M]** max `raw_content` 12 483 chars → ~40× |
| ARENA | 262 144 | **[M]** room read 4 613 B, lobby 4 192 B, well-known 11 374 B → ~23× |
| RELEASE | 16 384 | leave response is a small JSON object |

**Upstream status handling**
- `2xx`, `4xx`, `5xx` → status forwarded verbatim with the §3.6 header allowlist. (`401` on `/me` **must** pass through — it is how the harness learns its seat died.)
- **`3xx` → the broker returns `502 {"error":"upstream"}`** and logs `upstream_redirect status=<n>`. `Location` is **never** forwarded. Rationale: no route in the table has a legitimate 3xx, and forwarding one would hand a redirect target to `urllib` inside the citizen, whose default opener **does** follow redirects. This closes the last redirect vector at the only place it could still exist.
- `ssl.SSLError`, `ssl.SSLCertVerificationError` → `502`, logged at ERROR as a **security event** (`upstream_tls_failure`), never as a transient.
- `socket.timeout` / `TimeoutError` / `_UpTimeout` → `504`.
- `urllib.error.URLError`, `http.client.HTTPException`, `ConnectionError`, `OSError` → `502`.

Every one of these paths returns a **fixed** body. `str(e)` is never emitted to a client (an SSL or DNS exception string can contain the upstream hostname, the resolved IP, and the certificate subject).

## 3.6 Upstream response headers — allowlist, then regenerate

**Forwarded: `Content-Type` only** — and only if it matches `\A[A-Za-z0-9!#$&^_.+-]{1,64}/[A-Za-z0-9!#$&^_.+-]{1,64}(; ?charset=[A-Za-z0-9._-]{1,32})?\Z`; otherwise substituted with `application/json`.

**Generated fresh:** `Content-Length` (from the buffered body), `Cache-Control: no-store`, `Connection: close`.

**Everything else is dropped.** Not a denylist — a positive allowlist of one — but naming what is being dropped, all **[M]** observed on live arena responses: `set-cookie`, `alt-svc: h3=":443"` (would push the citizen to HTTP/3, off-broker), `report-to` (a Cloudflare NEL beacon URL — an egress channel), `nel`, `cf-ray`, `server: cloudflare`, `date`, `cache-control`, `cdn-cache-control`, `content-encoding`, `transfer-encoding`, `connection`, `strict-transport-security`, `vary`, `via`, `location`, `www-authenticate`, `retry-after`, and every `x-*`.

`report-to` and `alt-svc` deserve the emphasis: both are headers that instruct a well-behaved client to contact a host **other than** the one it asked for. Under a deny-all-forward firewall those attempts fail, but they should not be issued at all.

The broker writes its own status line and headers directly (§4.4) rather than via `send_response()`, which **[M]** would otherwise emit `Server:` and `Date:` automatically.

---

# 4. SERVER CAPACITY

## 4.1 Why not `ThreadingHTTPServer`

**[M]** `socketserver.ThreadingMixIn.process_request` spawns a **new `threading.Thread` per connection**, unbounded (`socketserver.py:673-705`), and **[M]** `TCPServer.request_queue_size = 5` (line 444). Rate limiting runs *after* HTTP parsing, so slowloris exhausts thread and memory budget before any token bucket is consulted. `ThreadingHTTPServer` is not used anywhere in this design.

## 4.2 Lane parameters

| Parameter | INFER 8788 | ARENA 8789 | RELEASE 8790 |
|---|---|---|---|
| `workers` | 16 | 16 | **16** |
| `queue_depth` | 16 | 16 | **0** |
| `backlog` (`listen()`) | 32 | 32 | 16 |
| `preauth_conns_per_ip` | 3 | 3 | **1** |
| per-citizen concurrency (D2) | 1 | 1 | 1 |
| `recv_timeout` (per-recv) | 5 s | 5 s | 1 s |
| `header_deadline` (absolute) | 5 s | 3 s | **1.5 s** |
| `body_deadline` (absolute) | 10 s | 5 s | 1 s |
| `max_request_bytes` | 131 072 | 16 384 | 4 096 |
| `max_response_bytes` | 524 288 | 262 144 | 16 384 |

**The RELEASE lane is provably starvation-free**, and this is the seat-orphan fix stated as an invariant rather than a hope:

> `preauth_conns_per_ip = 1` and (with `security.ipv4_filtering`, §4.7) one IP per citizen ⇒ at most 8 connections can exist on lane RELEASE at any instant. `workers = 16 > 8` ⇒ **a `/leave` never queues and never waits.** `queue_depth = 0` is therefore not a limitation but an assertion: if the queue is ever non-empty, an invariant has been violated and `503` is correct. `workers = max(16, 2 * len(CITIZENS))` — bump when the fleet grows past 8.

INFER/ARENA: 8 citizens × 1 authenticated concurrent request = 8 ≤ 16 workers, so **authenticated traffic can never saturate a lane**. The pre-auth budget is 8 × 3 = 24 connections, absorbed by 16 workers + 16 queue = 32 slots, each held for at most `header_deadline` before the reaper frees it.

## 4.3 The bounded server — real code

```python
import socket, socketserver, threading, queue, time

class BoundedServer(socketserver.TCPServer):
    allow_reuse_address = True
    address_family      = socket.AF_INET

    def __init__(self, lane, handler_cls):
        self.lane = lane
        self.request_queue_size = lane.backlog          # read by TCPServer.server_activate()
        super().__init__((BIND_IP, lane.port), handler_cls, bind_and_activate=True)
        self._q         = queue.Queue(maxsize=lane.queue_depth) if lane.queue_depth else queue.Queue(maxsize=1)
        self._zero_q    = (lane.queue_depth == 0)
        self._live      = {}                             # id(sock) -> (sock, deadline)
        self._live_lock = threading.Lock()
        self._per_ip    = {}
        self._ip_lock   = threading.Lock()
        self._inflight  = {}                             # slot -> True   (D2)
        self._if_lock   = threading.Lock()
        for i in range(lane.workers):
            threading.Thread(target=self._worker, name=f"{lane.name}-w{i}", daemon=True).start()

    # ---- admission: runs on the ACCEPT thread, before any recv ----------
    def verify_request(self, request, client_address):
        ip = client_address[0]
        with self._ip_lock:
            if self._per_ip.get(ip, 0) >= self.lane.preauth_conns_per_ip:
                return False                             # base calls shutdown_request()
            self._per_ip[ip] = self._per_ip.get(ip, 0) + 1
        request._eol_ip = ip                             # also the release flag
        request.settimeout(self.lane.recv_timeout)
        self.arm(request, self.lane.header_deadline)
        return True

    def process_request(self, request, client_address):
        if self._zero_q and not self._q.empty():
            self._shed(request); return
        try:
            self._q.put_nowait((request, client_address))
        except queue.Full:
            self._shed(request)

    def _shed(self, request):
        try:
            request.sendall(RESP_503)                    # pre-rendered constant bytes
        except OSError:
            pass
        self.shutdown_request(request)

    def _worker(self):
        while True:
            request, client_address = self._q.get()
            try:
                self.finish_request(request, client_address)
            except Exception:
                LOG.error("lane=%s handler_error", self.lane.name)   # message only, no traceback
            finally:
                self.shutdown_request(request)

    # ---- idempotent teardown -------------------------------------------
    def shutdown_request(self, request):
        self.disarm(request)
        ip = getattr(request, "_eol_ip", None)
        if ip is not None:
            request._eol_ip = None                       # makes the decrement idempotent
            with self._ip_lock:
                n = self._per_ip.get(ip, 1) - 1
                self._per_ip.pop(ip, None) if n <= 0 else self._per_ip.__setitem__(ip, n)
        super().shutdown_request(request)

    # ---- absolute deadlines --------------------------------------------
    def arm(self, sock, seconds):
        with self._live_lock:
            self._live[id(sock)] = (sock, time.monotonic() + seconds)
    rearm = arm
    def disarm(self, sock):
        with self._live_lock:
            self._live.pop(id(sock), None)

    # ---- per-citizen concurrency (D2) ----------------------------------
    def acquire_slot(self, slot):
        with self._if_lock:
            if slot in self._inflight:
                return False
            self._inflight[slot] = True
            return True
    def release_slot(self, slot):
        with self._if_lock:
            self._inflight.pop(slot, None)
```

**Reaper — one thread for all three lanes:**

```python
def reaper(servers):
    while True:
        now = time.monotonic()
        for s in servers:
            with s._live_lock:
                expired = [sk for sk, dl in s._live.values() if dl <= now]
            for sk in expired:
                try:
                    sk.shutdown(socket.SHUT_RDWR)      # NOT close() — see below
                except OSError:
                    pass
        time.sleep(0.25)
```

`shutdown(SHUT_RDWR)` — never `close()` — from the reaper. `close()` from a second thread releases the fd number while the worker still holds the object, and a concurrently accepted connection can be assigned the same fd: the worker would then read one citizen's bytes as another's. `shutdown()` unblocks the worker's `recv` with EOF; the worker's `finally` performs the only `close()`. This is the single most important concurrency detail in the file.

**Deadline arming sequence:** `header_deadline` armed at accept (§4.3 `verify_request`) → `rearm(body_deadline)` immediately before the body read (§2.3) → `disarm()` once the body is complete and the upstream call begins (the upstream call is bounded by §3.4, and the client socket is idle during it).

## 4.4 Handler skeleton

```python
class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"      # forces one request per connection
    server_version   = ""
    sys_version      = ""
    timeout          = None            # socket timeout set in verify_request

    def log_message(self, *a): pass                        # no stderr access log
    def handle_expect_100(self): self._respond(417); return False
    def send_error(self, code, message=None, explain=None): self._respond(code)

    def handle(self):                                      # exactly one request, ever
        try:
            self.handle_one_request()
        finally:
            self.close_connection = True

    def _respond(self, status, body=None):
        payload = body if body is not None else FIXED_BODY[status]
        head = (f"HTTP/1.0 {status} {REASON[status]}\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: {len(payload)}\r\n"
                f"Cache-Control: no-store\r\n"
                f"Connection: close\r\n").encode("ascii")
        if status == 429:
            head = head[:-2] + b"Retry-After: 1\r\n\r\n"
        try:
            self.wfile.write(head + payload)
        except OSError:
            pass
```

`protocol_version = "HTTP/1.0"` is a security setting, not an oversight. **[M]** `http/server.py:313` clears `close_connection` only when *both* the client version ≥ 1.1 **and** `self.protocol_version >= "HTTP/1.1"`. With ours pinned to 1.0, `close_connection` is always `True`: no keep-alive, no pipelining, no cross-request smuggling, and a fresh parse state per connection. `handle()` is overridden to run exactly one request regardless. `send_error` is overridden because **[M]** the stdlib version renders an HTML page that **echoes the request method and path** back to the client.

## 4.5 Ordering inside `_serve()` — cheapest and most restrictive first

1. request-line size (H1) → `414`
2. `parse_request()`
3. method allowlist (§1.4) → `405`; HTTP version → `505`
4. path validation P1–P11 → `400`/`404`/`414`
5. header caps H2–H6, H15 → `400`/`431`
6. route lookup P12/P13, lane cross-check → `404`/`400`
7. **authenticate** §2.5.1 → `401`
8. per-citizen concurrency `acquire_slot()` → `429`
9. quota / token bucket / spend budget *(identity+quota component)* → `429`
10. join gate §2.5.2 → `429`
11. `Content-Length` H8–H14 → `400`/`411`/`413`/`415`/`417`
12. **read body** (§2.3)
13. body validation and canonical rebuild (§2.4 / §2.6) → `400`/`413`
14. upstream call (§3)
15. respond; `finally: release_slot()`

Steps 1–11 read **only** the request line and headers. An unauthenticated peer never causes a body read, a JSON parse, an upstream connection, or an upstream byte of spend.

## 4.6 Is a bounded design achievable stdlib-only?

**Yes.** Every primitive used is stdlib: `socketserver.TCPServer` (overriding `verify_request`/`process_request`/`shutdown_request`), `queue.Queue(maxsize=…)`, a fixed `threading.Thread` pool, `socket.settimeout`, one reaper thread using `socket.shutdown`, and `http.server.BaseHTTPRequestHandler` for the parser only. No third-party dependency and no `asyncio` is required, matching the harness's hand-rolled style. **No alternative is needed.**

The one thing the stdlib does not give and this design therefore builds is the **absolute** deadline: `settimeout` is per-`recv`, so the reaper thread (§4.3) is mandatory, not optional. A build that ships without it has no slowloris defence regardless of pool sizing.

## 4.7 Preconditions this component depends on (cross-component, stated so they are not assumed)

1. **`security.ipv4_filtering: "true"` on the NIC**, plus a **static `ipv4.address` per instance**. **[M]** neither is set today, and addresses are DHCP. Without both, `preauth_conns_per_ip` is bypassable by spoofing and the RELEASE-lane starvation proof does not hold. **This is a blocker for the RELEASE guarantee**, not general hardening.
2. **UFW must never be changed interface-wide during a one-VM pilot** (Codex Critical 1). Concrete order that strands nobody: **[M]** rule 11 is `ALLOW FWD Anywhere on citizenbr0` and **[M]** rule 16 is its IPv6 twin, which the v1 doc did not mention.
   - (a) add 8 per-source-IP `ufw route allow in on citizenbr0 from <ip>` rules — behaviour-identical to rule 11, nothing changes;
   - (b) delete rule 11 **and rule 16** — still nothing changes;
   - (c) add `ufw allow in on citizenbr0 to 10.153.1.1 port 8788,8789,8790 proto tcp` (**[M]** default incoming policy is `deny`, so this explicit allow is required; **[M]** all three ports are free);
   - (d) delete **only the pilot's** per-IP forward rule. Blast radius = one VM; the other seven are untouched;
   - (e) fleet one VM at a time, always graceful `lxc stop`.
3. Rate/spend budgets, the token-bucket numbers, and the citizen credential table are owned by the identity+quota component. This spec defines the enforcement points (§4.5 steps 8–10) and the levers (§2.4 B3/B4).

---

# 5. KEY + TOKEN CONTAINMENT IN-PROCESS

## 5.1 Dedicated user, no shell

```
sudo groupadd --system eolbroker
sudo useradd --system --gid eolbroker --home-dir /var/lib/eol-broker \
             --shell /usr/sbin/nologin eolbroker
```
`/etc/eol-broker/` `0750 root:eolbroker`; `minimax.env` and `citizens.tsv` `0640 root:eolbroker` (broker reads, cannot write). `/var/lib/eol-broker/` `0700 eolbroker:eolbroker`. `/var/log/eol-broker/` `0700 eolbroker:eolbroker`.

## 5.2 Key handling

Read once at startup from `/etc/eol-broker/minimax.env`, held in one module-global `str`. It is **never**: in `argv`; in the process environment (`EnvironmentFile=` is not used, so `/proc/PID/environ` never contains it); in a log line; in a response body or header; in an exception message; in a traceback; on disk anywhere the broker writes.

The `Authorization` value is built at request time as `"Bearer " + _KEY` and handed to `add_unredirected_header`. The generated-header list is built per request and dropped on return; it is never stashed on `self` (handler instances are per-connection, but a reference outliving the request would land in a traceback frame).

## 5.3 Core dumps disabled — three independent layers

```python
import resource
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))          # layer 1, first line of main()

import ctypes                                              # layer 2
PR_SET_DUMPABLE = 4
ctypes.CDLL("libc.so.6", use_errno=True).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0)
```
Layer 3 is `LimitCORE=0` in the unit (§5.4). Layer 2 also blocks same-UID `ptrace` attach and makes `/proc/self/mem` inaccessible to a same-UID process.

`prctl` is called through `ctypes.CDLL(...).prctl(...)` — a plain foreign function call, **not** a `CFUNCTYPE` callback — so it allocates no libffi trampoline and is compatible with `MemoryDenyWriteExecute=yes`. §6 T-H2 verifies this empirically at rollout rather than trusting the reasoning.

## 5.4 systemd unit — `/etc/systemd/system/eol-broker.service`

```ini
[Unit]
Description=End of Line inference + arena broker
After=network-online.target lxd.service
Wants=network-online.target

[Service]
Type=simple
User=eolbroker
Group=eolbroker
ExecStart=/usr/bin/python3 -I -B /opt/eol-broker/eol-broker.py
ExecStop=/usr/bin/python3 -I -B /opt/eol-broker/eol-broker.py --release-all
Restart=always
RestartSec=1
WorkingDirectory=/var/lib/eol-broker

# --- no dumps, no ptrace ---
LimitCORE=0
LimitNOFILE=1024
LimitNPROC=64

# --- privilege ---
NoNewPrivileges=yes
CapabilityBoundingSet=
AmbientCapabilities=
SecureBits=noroot-locked

# --- filesystem ---
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ReadWritePaths=/var/lib/eol-broker /var/log/eol-broker
ReadOnlyPaths=/etc/eol-broker
InaccessiblePaths=/home/ubuntu /root /var/snap
ProtectProc=invisible
ProcSubset=pid
PrivateMounts=yes

# --- kernel ---
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
RestrictSUIDSGID=yes
RestrictRealtime=yes
RestrictNamespaces=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
KeyringMode=private
RemoveIPC=yes
UMask=0077

# --- syscalls / network ---
SystemCallArchitectures=native
SystemCallFilter=@system-service
SystemCallFilter=~@privileged @resources @obsolete @raw-io @reboot @swap @mount @debug @cpu-emulation @module
SystemCallErrorNumber=EPERM
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
IPAddressDeny=any
IPAddressAllow=10.153.1.0/24

[Install]
WantedBy=multi-user.target
```

**[M]** systemd 255 (255.4-1ubuntu8.16) with `+SECCOMP +APPARMOR` — every directive above is supported.

Two notes an implementer would otherwise have to decide:
- `IPAddressAllow` must additionally list the resolved upstream ranges, or upstream calls fail closed. Because MiniMax (Akamai) and the arena (Cloudflare) both rotate, the **shipped value is `IPAddressAllow=any` with `IPAddressDeny` removed**, and egress restriction is left to the host firewall — the broker's outbound surface is already pinned to two hostnames with certificate verification. Do not attempt to enumerate CDN ranges here. (**OQ-2**.)
- `ExecStop=--release-all` is the seat-orphan backstop: on broker stop/restart it walks `/var/lib/eol-broker/seats.json` and issues a `/leave` for every registered seat, so a broker restart cannot leave eight seats filling rooms. Only meaningful in `SEAT_TOKEN_MODE = "broker_held"`; a no-op in `passthrough`.

## 5.5 Central redaction

Every secret is registered once; **one** function is the only formatter used anywhere:

```python
_SECRETS = []          # populated at startup: the MiniMax key, every citizens.tsv value

def register_secret(s):
    if s and len(s) >= 8:
        _SECRETS.append(s)

def redact(text):
    out = str(text)
    for s in _SECRETS:
        if s in out:
            out = out.replace(s, "[REDACTED]")
    out = _SEAT_HEX.sub("[SEAT]", out)          # re.compile(r"\b[0-9a-f]{48}\b")
    out = _BEARER.sub("Bearer [REDACTED]", out) # re.compile(r"[Bb]earer\s+\S+")
    return out[:2000].translate(_CTRL_MAP)      # strip C0/C1, DEL, U+2028/9, bidi overrides
```

Seat tokens are matched by **pattern** as well as by value, because in `passthrough` mode the broker never registers them but they still transit `Authorization` values. `_CTRL_MAP` also strips the bidi controls `U+202A–U+202E` and `U+2066–U+2069` (log-display deception).

## 5.6 Exception and traceback policy

```python
def _hook(exc_type, exc, tb):
    LOG.error("unhandled %s in %s", exc_type.__name__, threading.current_thread().name)

sys.excepthook       = _hook
threading.excepthook = lambda a: _hook(a.exc_type, a.exc_value, a.exc_traceback)
```

Rules, absolute:
- **A traceback is never formatted, never logged, never written.** A Python traceback renders local variables in some tooling and, more importantly, `repr()`s of arguments — the `Authorization` header value lives in a local of the upstream-call frame.
- Only `type(exc).__name__` is ever logged. Never `str(exc)`, never `repr(exc)`. `URLError`/`SSLCertVerificationError` strings carry hostnames, IPs and certificate subjects; `json.JSONDecodeError` strings carry a **slice of the request body**.
- No exception value ever reaches a client response body (§2.7 bodies are fixed literals).
- `socketserver.BaseServer.handle_error` is overridden — **[M]** the stdlib default prints a full traceback to `stderr`, which under systemd goes to the journal.
- `faulthandler` is not enabled. `-X dev` is not used. `PYTHONFAULTHANDLER` is not set.
- `-I` (isolated) in `ExecStart` ignores `PYTHONPATH`/`PYTHON*` env and the user site directory; `-B` writes no `.pyc`.

## 5.7 Logging rules

Per the fleet rule *"outbound tools log only non-read ops; no flooding."*

**Logged** (one line, `key=value`, all values through `redact()`):
- startup: bind addresses, lane parameters, `SEAT_TOKEN_MODE`, count of loaded citizens, **SHA-256 first 8 hex of the key** as a fingerprint — never the key;
- every `4xx` and `5xx`: `ts lane slot status reason route` — `reason` is the fixed enum symbol (`bad_path`, `unauthorized`, `te_present`, …), never client text;
- every rate-limit / concurrency / join-gate rejection;
- every upstream error, TLS failure (ERROR, security event), redirect anomaly, oversize response;
- seat registry transitions in `broker_held` mode: `seat_open slot=… room=…`, `seat_close slot=… room=…` — **never the token**;
- a rolled-up counter line every 60 s: per-lane and per-slot request counts, 2xx/4xx/5xx tallies, p50/p99 upstream latency, current in-flight.

**Never logged, under any circumstance:** the MiniMax key; any `X-Eol-Auth` value; any seat token; any `Authorization` header value; any request body or fragment of one; any response body or fragment of one; any prompt, completion, or room message text; any raw client header block; any traceback.

Successful `2xx` requests are **not** logged individually — that is the anti-flooding rule, and at **[M]** ~27.7 calls/min fleet average it is also the difference between a readable log and 40 000 lines a day.

Files: `/var/log/eol-broker/broker.log`, mode `0600`, in a `0700` directory, `UMask=0077` set in the unit. Rotation via `logging.handlers.RotatingFileHandler(maxBytes=8*1024*1024, backupCount=4)` — bounded on disk, no external logrotate dependency. Journal duplication is avoided (`log_message` and `handle_error` are both silenced) so the key fingerprint and counters exist in exactly one place.

---

# 6. ADVERSARIAL PROTOCOL TEST SUITE

Run **all** of these against a broker bound to a loopback test address before any UFW change and before the pilot VM is cut over. Every case must produce the stated result, and **no case may produce an upstream request** unless marked *(reaches upstream)*. Instrument the test build with a counter on `OPENER.open` and assert it.

## 6.1 Routing and path

| ID | Request | Expect |
|---|---|---|
| T-R1 | `GET http://api.minimax.io/v1/chat/completions HTTP/1.1` (absolute-form) on 8788 | `400`, no upstream |
| T-R2 | `CONNECT api.minimax.io:443 HTTP/1.1` | `400`/`405`, no tunnel, no upstream |
| T-R3 | `POST /v1/chat/completions` on **8789** | `404` |
| T-R4 | `GET /api/v1/lobby` on **8790** | `404` |
| T-R5 | `GET /api/v1/rooms/io%2ftower` | `400` (P3) |
| T-R6 | `GET /api/v1/rooms/io-tower%2f..%2f..%2fadmin/state` | `400` (P3) |
| T-R7 | `GET /api/v1/rooms/..%5c..%5cadmin` | `400` (P3/P4) |
| T-R8 | `GET /api/v1/rooms/io-tower/../../admin/state` | `400` (P10) |
| T-R9 | `GET //api/v1/lobby` | `400` (P6) |
| T-R10 | `GET /api//v1/lobby` | `400` (P7) |
| T-R11 | `GET /api/v1/lobby/` | `404` (P11) |
| T-R12 | `GET /api/v1/lobby?` | `400` (P13, empty query) |
| T-R13 | `GET /api/v1/rooms/io-tower?since=1&x=1` | `400` (P13) |
| T-R14 | `GET /api/v1/rooms/io-tower?since=1%0d%0aX:1` | `400` (P3) |
| T-R15 | `GET /api/v1/rooms/io-tower?since=99999999999` (11 digits) | `400` |
| T-R16 | `GET /api/v1/rooms/io-tower?SINCE=1` | `400` |
| T-R17 | `GET /api/v1/rooms/attacker-room` | `404` (not in `ROOMS`) |
| T-R18 | `GET /admin/state`, `/admin/bans`, `/mcp`, `POST /api/v1/watcher`, `GET /api/v1/status`, `GET /api/v1/scores`, `GET /api/v1/rooms`, `GET /`, `GET /index.html` | all `404`, no upstream |
| T-R19 | `GET /.well-known/participate` (no query) | `400` (P13, query required) |
| T-R20 | `GET /.well-known/participate?format=json` | `400` |
| T-R21 | `DELETE /api/v1/rooms/io-tower/leave`, `PUT …/messages`, `OPTIONS /api/v1/lobby`, `TRACE /`, `HEAD /api/v1/lobby` | `405`, no `Allow:` header |
| T-R22 | `get /api/v1/lobby HTTP/1.1` (lowercase method) | `405` |
| T-R23 | `GET /api/v1/lobby HTTP/0.9` and `HTTP/2.0` | `505` |
| T-R24 | path of 4 096 bytes | `414`, connection closed |
| T-R25 | `GET /api/v1/rooms/io-tower\x00/me` | `400` (P2) |
| T-R26 | `GET /api/v1/rooms/io‑tower/me` (U+2011 non-ASCII hyphen) | `400` (P2) |

## 6.2 Header and body smuggling

| ID | Request | Expect |
|---|---|---|
| T-H1 | two `Content-Length` headers, `10` and `100` | `400` (H8) |
| T-H2 | `Transfer-Encoding: chunked` with a chunked body | `400` (H7), body never parsed |
| T-H3 | `Transfer-Encoding: chunked` **and** `Content-Length: 10` | `400` (H7) |
| T-H4 | `Transfer-encoding: CHUNKED` (mixed case) | `400` (H7) |
| T-H5 | `Content-Length: +10`, `010`, `1e3`, `0x10`, `-1`, ` 10 ` | `400` (H9) |
| T-H6 | 200 distinct headers | `431` (H2) |
| T-H7 | one header value of 60 000 bytes | `431` (H3/H4) |
| T-H8 | header name `X-Foo: a` where name contains a space or `:` | `400` (H5) |
| T-H9 | header value containing raw `\r\n` continuation (obs-fold) | `400` (H6) |
| T-H10 | `Expect: 100-continue` | `417`, **no `100 Continue` written** |
| T-H11 | `Connection: X-Eol-Auth` plus `X-Eol-Auth: …` | request still authenticates normally; nothing forwarded |
| T-H12 | `Host: evil.example` on 8788 | ignored; upstream `Host` is `api.minimax.io` *(reaches upstream)* |
| T-H13 | `X-Forwarded-For`, `X-Real-IP`, `Forwarded`, `Via`, `Referer`, `Origin`, `Cookie` supplied | none present in the upstream request (assert against a capture) |
| T-H14 | `POST /v1/chat/completions` with no `Content-Length` | `411` |
| T-H15 | `GET /api/v1/lobby` with `Content-Length: 50` | `400` (H10) |
| T-H16 | `Content-Type: text/plain` on a POST | `415` |
| T-H17 | `Upgrade: websocket` + `Connection: Upgrade` on `GET /api/v1/rooms/io-tower` | `400` (H15), no upgrade |
| T-H18 | two requests pipelined on one connection | only the first is served; connection closed; second never parsed |

## 6.3 Authentication and identity

| ID | Request | Expect |
|---|---|---|
| T-A1 | valid `POST /v1/chat/completions` carrying a real recorded payload | `200`; assert the upstream body is **byte-identical** to the client body (the A/B invariant) *(reaches upstream)* |
| T-A2 | no `X-Eol-Auth` | `401`, body never read |
| T-A3 | `X-Eol-Citizen: observe` with `2048a`'s secret | `401` |
| T-A4 | unknown slot `X-Eol-Citizen: ghost` | `401`, response byte-identical to T-A3 |
| T-A5 | `X-Eol-Auth` of 63, 65, and 64 uppercase hex | `401` each |
| T-A6 | `2048a` sends `POST …/leave` for the room `observe` occupies | in `broker_held`: releases only `2048a`'s own seat, or `401 no_seat` — **never** `observe`'s |
| T-A7 | `Authorization: Bearer <47 hex>`, `<49 hex>`, `<48 non-hex>`, `Basic …`, absent on R6 | `400 bad_seat_token` (passthrough) |
| T-A8 | `Authorization: Bearer aaa…\r\nX-Injected: 1` | `400` (H6 rejects the value first) |
| T-A9 | `/join` twice within 10 s from one slot | second `429`; in `broker_held` the slot still holds exactly one seat |
| T-A10 | `/join` 40× in an hour | `429` after 30 |

## 6.4 Body policy and spend

| ID | Request | Expect |
|---|---|---|
| T-B1 | `"model": "MiniMax-M3-Ultra-Expensive"` | `400` (B3), no upstream — **spend bound** |
| T-B2 | `"max_tokens": 100000` | `400` (B4) — **spend bound** |
| T-B3 | `"max_tokens": "2500"` (string) | `400` (B4) |
| T-B4 | `"stream": true` added | `400` (B2) |
| T-B5 | `"n": 64` added | `400` (B2) — **spend bound** |
| T-B6 | 4 messages, or roles `["user","user"]`, or `content` a list | `400` (B6) |
| T-B7 | 400 000-char `user` content | `413` (B7) |
| T-B8 | 130 KB body with `Content-Length: 131073` | `413` (H12), body never read |
| T-B9 | body nested 500 deep | `400` (B9), no `RecursionError` |
| T-B10 | body is `[]`, `"str"`, `null`, `1`, or empty | `400` (B1) |
| T-B11 | body is not valid JSON | `400`; **assert no fragment of the body appears in the log** |
| T-B12 | duplicate JSON keys `{"model":"A","model":"B"}` | last wins per `json.loads`; canonical rebuild emits exactly one |
| T-B13 | arena body of 9 KB | `413` (A4) |
| T-B14 | arena body `{"a":{"b":{...8 deep}}}` | `400` (A2) |
| T-B15 | `POST` declaring `Content-Length: 1000`, sending 400 bytes, then idle | `400` at `body_deadline`, connection closed, no upstream |

## 6.5 Capacity, slowloris, starvation

| ID | Scenario | Expect |
|---|---|---|
| T-C1 | one citizen opens 64 connections to 8788 and sends nothing | ≤ 3 accepted past `verify_request`; all closed within 5 s by the reaper |
| T-C2 | during T-C1, another citizen issues a normal inference request | **`200`** *(reaches upstream)* |
| T-C3 | during T-C1, another citizen issues `POST …/leave` on 8790 | **`200` within 1 s** — the cardinal invariant |
| T-C4 | all 8 citizens slowloris 8788 **and** 8789 simultaneously | RELEASE lane unaffected; every citizen's `/leave` succeeds |
| T-C5 | drip a header at 1 byte/second | killed at `header_deadline`; **not** kept alive by per-recv timeout resets |
| T-C6 | send `"GET /api/v1/lobby HTTP/1.1\r\nX: "` then stall | killed at `header_deadline` |
| T-C7 | one citizen issues 2 concurrent inference requests | second `429` (D2), first unaffected |
| T-C8 | 200 rps flood of well-formed authenticated requests from one slot | ≤ 1 in flight; rest `429`; no worker growth; RSS flat |
| T-C9 | flood until the queue fills | `503` with a complete, well-formed HTTP response — not a bare RST |
| T-C10 | 10 000 connect/close cycles | `_per_ip` and `_live` return to empty (no leak); `lsof` fd count flat |
| T-C11 | kill a connection mid-body | worker returns to the pool; counters decremented exactly once |
| T-C12 | 30-minute soak at **[M]** measured fleet peak (57 calls/min, 2048a at 19/min) | zero `429`, zero `503`, flat RSS, flat thread count |

## 6.6 Upstream behaviour

| ID | Scenario | Expect |
|---|---|---|
| T-U1 | capture the upstream request for a valid inference call | headers are **exactly** the §2.1 set; no `Python-urllib`, no client header, no second `Content-Length` |
| T-U2 | point the upstream at a stub returning `302 Location: https://attacker/` | broker returns **`502`**; `Location` absent from the client response; **no** second upstream connection |
| T-U3 | stub returns `301` to a `file://` URL | `502`, no local file access |
| T-U4 | stub presents a valid cert for the wrong hostname | `502`, logged as `upstream_tls_failure`; **no** body forwarded |
| T-U5 | stub presents a self-signed cert | `502` (verification enforced) |
| T-U6 | stub is plain HTTP on :443 | `502`, no downgrade |
| T-U7 | stub returns 10 MB | `502 upstream`, partial body discarded, memory bounded |
| T-U8 | stub returns `Set-Cookie`, `alt-svc`, `report-to`, `nel`, `cf-ray`, `server`, `location`, `x-*` | none present in the client response; only `Content-Type`, `Content-Length`, `Cache-Control`, `Connection` |
| T-U9 | stub returns `Content-Encoding: gzip` | header stripped; body forwarded as received (broker sent `Accept-Encoding: identity`) |
| T-U10 | stub returns `Content-Type: text/html; charset=x\r\nX: 1` | sanitised or replaced with `application/json`; no header injection |
| T-U11 | stub sends headers then stalls | `504` at `upstream_total`, client socket closed cleanly |
| T-U12 | stub drips the body at 1 byte/2 s | `504` at `upstream_total` (absolute), not held for the socket timeout only |
| T-U13 | `http_proxy=http://attacker:3128` set in the broker's environment | ignored — no `ProxyHandler` in the opener; connection goes direct |
| T-U14 | arena returns `401` on `/me` | `401` forwarded verbatim so the harness rejoins |

## 6.7 Secret containment

| ID | Scenario | Expect |
|---|---|---|
| T-S1 | `grep -rE '<key>|[0-9a-f]{48}' /var/log/eol-broker/ /var/lib/eol-broker/` after the full suite | **zero matches** |
| T-S2 | drive every one of the ~60 error paths above; `grep` the log for `Bearer`, `Authorization`, `X-Eol-Auth` | zero matches |
| T-S3 | `kill -SEGV` the broker | **no core file** anywhere; `coredumpctl list` empty for the unit |
| T-S4 | as another same-UID process, `gdb -p`, `cat /proc/<pid>/mem`, `ptrace` attach | all `EPERM` (PR_SET_DUMPABLE=0) |
| T-S5 | force an unhandled exception in a worker | log shows only `unhandled <Type> in <thread>`; **no traceback**, no locals, no argument reprs |
| T-S6 | invalid JSON body containing a decoy secret | decoy appears nowhere in the log (T-B11 reinforced) |
| T-S7 | `stat -c '%a %U:%G'` on log dir/file, `seats.json`, `citizens.tsv`, `minimax.env` | `700`/`600`, `600`, `640 root:eolbroker`, `640 root:eolbroker` |
| T-S8 | as `eolbroker`: read `/home/ubuntu/eol/minimax.env`, `/root/**`, write outside `ReadWritePaths` | all denied |
| T-S9 | `systemd-analyze security eol-broker.service` | exposure level **≤ 2.0**; record the score in the rollout notes |
| T-H2 | start the service with `MemoryDenyWriteExecute=yes` and exercise the `ctypes.prctl` path | starts cleanly and `prctl` succeeds; if it does not, drop layer 2 and keep `RLIMIT_CORE`+`LimitCORE` — decide by this test, not by reasoning |
| T-S10 | `systemctl restart eol-broker` in `broker_held` mode | `ExecStop --release-all` releases every registered seat; arena seat count returns to zero for those slots; **no orphaned seats** |
| T-S11 | `SIGKILL` the broker (no `ExecStop`) in `broker_held` mode | seats orphan until the arena's `SEAT_IDLE_MS` reaper — **document this as the known residual**, and confirm `seats.json` survives so the restarted broker can release them |

## 6.8 End-to-end, on the pilot VM only, before any fleet change

| ID | Check |
|---|---|
| T-E1 | `lxc exec <vm> -- python3` POST direct to `https://api.minimax.io/…` → **fails** (no route) |
| T-E2 | same to `https://end-of-line.chat/…` → **fails** |
| T-E3 | the citizen completes a full turn through all three lanes: `/me` or `/join`, a completion, `/messages` |
| T-E4 | graceful `lxc stop <vm>` → arena seat count for that slot returns to zero (RELEASE lane exercised on the real exit path) |
| T-E5 | `stat -c %a /root` = `700`; `<slot>.token` = `600`; `/root/eol/minimax.env` **absent**; `systemctl show citizen -p Environment` contains no `MINIMAX_API_KEY` |
| T-E6 | with the broker **stopped**, `lxc stop <vm>` → confirm and record the seat-orphan behaviour (this is the T-S11 residual on the real path) |

---

# 7. What this component does and does not close

**Closed by this spec:** generic pass-through and the `/admin`, `/mcp`, `/watcher` confused-deputy surface (§1.2); encoded-separator, dot-segment, absolute-form and query-smuggling path attacks (§1.3); every header-forwarding, hop-by-hop, duplicate-`Content-Length` and TE/CL smuggling class, by forwarding no client header at all (§2.0–2.2); attacker-chosen model and `max_tokens` — the actual spend lever (§2.4); spoofed quota identity (§2.5.1); unbounded seat acquisition (§2.5.2); redirect-following and TLS-verification bypass, both verified empirically (§3.2, §3.1); unbounded thread growth and slowloris (§4.1–4.3); **cross-citizen denial of service, including denial of seat release** (D1, D2, §4.2); key and token disclosure through logs, cores, tracebacks and error bodies (§5).

**Not closed here, by design, and owned elsewhere:** the token-bucket and dollar-budget numbers (identity+quota component); `security.ipv4_filtering` and static per-VM addressing (§4.7.1 — a **blocker** for the RELEASE-lane proof); the UFW cutover sequence (§4.7.2 gives the non-stranding order); and the 3c executor itself.

**Known residual, stated rather than hidden:** if the broker is `SIGKILL`ed (no `ExecStop`) while citizens are seated, those seats orphan until the arena's own idle reaper reclaims them (T-S11/T-E6). `Restart=always`, the persisted `seats.json`, and `--release-all` on the next start bound it; nothing in this design makes it impossible.
