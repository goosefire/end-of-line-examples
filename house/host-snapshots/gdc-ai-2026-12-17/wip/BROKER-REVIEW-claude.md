# BROKER-DESIGN.md (3b v1) — fresh-Claude adversarial plan review, 2026-08-07

Independent reviewer, no prior context, probed gdc-ai read-only. Verdict: **NOT SOUND AS WRITTEN.**
All live claims re-verified by the primary session (see "VERIFIED" notes).

## CRITICAL

**C1. The broker runs as `ubuntu` — an account with passwordless root.**
v1 §3 called `ubuntu` "unprivileged; it only needs the key file + outbound net + the bridge bind."
VERIFIED FALSE: `uid=1000(ubuntu) groups=...,27(sudo),101(lxd),994(kvm),112(libvirt)` and
`/etc/sudoers.d/ubuntu:1: ubuntu ALL=(ALL) NOPASSWD: ALL` (`sudo -l -U ubuntu` → `(ALL) NOPASSWD: ALL`).
Scenario: the broker is a hand-rolled `http.server` proxy — the most bug-prone artifact in the system —
and the only network-facing service 8 assumed-hostile clients can reach. Any logic bug yielding code
execution gives passwordless root on gdc-ai ⇒ `lxc exec` into all 8 citizens ⇒ the key, every seat token,
and the hypervisor. **3b's premise is inverted: the key moves into a process whose compromise is strictly
worse than the status quo.**
Fix: dedicated system account (`eol-broker`, no shell, not in sudo/lxd/kvm/libvirt) + systemd hardening
(NoNewPrivileges, ProtectSystem=strict, ProtectHome, PrivateTmp, PrivateDevices, RestrictAddressFamilies,
RestrictNamespaces, SystemCallFilter=@system-service, MemoryMax, TasksMax, CapabilityBoundingSet=,
IPAddressAllow scoped to 10.153.1.0/24 + the two upstreams). Key file owned by that account, 600.

**C2. After 3b, abusing inference requires NO credential — only a TCP socket on the bridge.**
Today stealing inference requires reading `/root/eol/minimax.env` (600, behind `/root` 700). After v1,
`http://10.153.1.1:8788/minimax/v1/chat/completions` is *unauthenticated* and injects the key for anyone
who can open a socket. This is exactly the posture 3c/3d create: boxed code runs uid-dropped as `nobody`
and cannot read a 600 root file — but if `unshare --net`/seccomp has any hole (the parent design's own §2
lists a dozen: inherited connected FDs, AF_VSOCK, pathname sockets), it gets free credential-free inference,
and under B-both free arena access too. **3b LOWERS the bar for the partial-escape case while raising it for
full-root.** Also: no per-client identity ⇒ no revocation at the chokepoint ⇒ 3d's "run_code for fabricate
only" has zero enforcement where 3b exists to create it.
Fix (load-bearing for 3c/3d, absent from v1): a per-VM broker bearer token, provisioned via a 600 root
`EnvironmentFile` — the same slot `minimax.env` vacates — required on every route, individually revocable,
and the key the rate-limit bucket is keyed on (which also removes the spoofable-source-IP problem, H7).

**C3. The "bounded" residual bounds neither spend nor request content — the body is forwarded verbatim.**
v1 rate-limits requests/minute and forwards the JSON body verbatim, so a root-compromised citizen chooses
`model`, `max_tokens`, `n`, `messages` freely. At v1's own numbers: 30 req/min/citizen = 43,200 req/day/citizen;
global 120/min = 172,800 req/day — each at the most expensive model and maximum output. v1 contrasts this
with "unbounded spend" but never computes the new bound: the central claim of 3b is asserted, not established.
Worse, "verbatim body" exposes every server-side capability MiniMax offers on that endpoint: if it accepts
server-executed retrieval/web-search tool types, **the broker is a full SSRF and exfiltration relay to an
attacker-chosen URL and the citizen never needed egress at all.** And in all cases arbitrary attacker-chosen
text reaches a third party that retains prompts — a working exfil channel through the "bounded" path.
Fix: parse and allowlist top-level keys, pin `model` to an enum, clamp `max_tokens`, reject `n>1`, `stream`,
and any `tools`/`tool_choice`/retrieval key not allowlisted; re-serialize. Budget on **tokens** (from the
upstream `usage` block the broker already sees) with rolling daily per-citizen + global caps. State the
worst-case daily spend, and state MiniMax's actual billing model — the residual argument turns on it.

**C4. `ufw delete allow in on citizenbr0` will not delete rule 11 — and the numeric fallback can silently
reopen the tailnet.**
VERIFIED in `/etc/ufw/user.rules:50-51`: rule 11 is a **route** rule
(`### tuple ### route:allow any any 0.0.0.0/0 any 0.0.0.0/0 in_citizenbr0` → `-A ufw-user-forward -i citizenbr0 -j ACCEPT`).
`ufw delete allow in on citizenbr0` resolves to an INPUT tuple that does not exist ⇒ "Could not delete
non-existent rule." Correct form: `ufw route delete allow in on citizenbr0`.
Worse is the fallback v1 invites ("rule 11 (verify number first)"). v1's ordering ADDS an INPUT rule first,
which shifts the route block's numbering; `ufw delete 11` against a number read from the pre-change listing
can delete `100.64.0.0/10 DENY FWD` — **silently granting 8 hostile VMs forward access to the entire tailnet.**
v1 §9 has no test for the private-range denies, so this failure is invisible.
Fix: `ufw route delete allow in on citizenbr0`, never a number; delete BEFORE adding; add §9 assertions from
inside a VM that 100.64/10, 10/8, 172.16/12, 192.168/16 and 169.254.169.254 are unreachable, plus an
`iptables -S ufw-user-forward` diff against a pre-change capture.

**C5. The rate limits are measurably too low, the calibration method cannot measure the traffic that matters,
and a throttled `/leave` orphans a seat.**
Under B-both ALL arena traffic is proxied too. Measured: 2048 `/me`+`/moves` per move plus 2–6s poll loops
≈ 35–50/min; cf/wordle `/me` polls ≈ 10–20/min each; chat `wait_turn` polls every 20s ⇒ ~3.5/min each.
Fleet steady state ≈ **120–130 req/min — at or above v1's proposed global 120/min ceiling on day one**, and
`citizen-vm-2048a` alone exceeds the 30/min per-citizen bucket before a single model call. v1 never says
whether the bucket covers `/arena/*`; both answers are wrong as written.
v1 says to "finalize from observed peak in the io-logs" — but **the io-logs record only model calls**
(`speak.py:1372-1391`), no arena requests at all. The stated calibration procedure cannot measure the
dominant traffic class under the recommended option.
Sharp edge: `_release()` calls `arena(room, "/leave", …)` (`speak.py:1066-1071`). Under B-both that is a
broker request; a citizen that has burned its bucket gets **429 on `/leave` and the seat orphans silently**
(`_release` swallows every failure) — violating the invariant the whole rollout is built around.
Fix: separate pools (tight on `/minimax/*`, loose on `/arena/*`), **exempt `/leave` unconditionally**;
instrument real arena rates in the broker during a shadow period before choosing numbers.

## HIGH

**H1. The stated reason for choosing B-both is factually wrong; the conclusion is right for another reason.**
Tested from gdc-ai: `curl -H 'Host: cloudflare.com' https://end-of-line.chat/` → **403** (Cloudflare blocks
Host-header fronting — that is the domain-fronting mitigation). `curl --resolve cloudflare.com:443:104.21.65.189`
→ **301 from the arena's own edge IP**. So the working pivot is **SNI**, not the `Host` header. The conclusion
(allowlisting CF ranges ⇒ any attacker-controlled CF zone reachable ⇒ B-direct's residual exceeds what was
signed off) is correct and now empirically verified, but an implementer testing the claim as written gets a
403, concludes the risk is imaginary, and picks B-direct. Two omitted facts strengthen the same conclusion:
`104.16.0.0/13` contains `cloudflare-dns.com` (⇒ DoH ⇒ full DNS tunnel even with :53 dropped), and free
Workers/Pages give any attacker an instant endpoint inside those ranges. **B-both remains the right call.**

**H2. `After=lxd.service` means the broker dies BEFORE the VMs — every host reboot orphans all 8 seats.**
systemd stops units in reverse dependency order, so on shutdown the broker stops first, then LXD gracefully
stops the instances — whose `_release()` can only reach the arena through the now-dead broker. 8 zombie seats
per reboot, host update, or `systemctl restart eol-broker`. Cannot happen today (citizens talk to CF directly).
Fix: `Before=lxd.service`, `Wants=network-online.target`, TimeoutStopSec headroom, an operator rule
("never stop the broker while citizens are seated"), and consider a drain mode that keeps serving `/leave`.

**H3. Dropping the `MINIMAX_API_KEY` gate removes the only pre-seat fail-fast.**
`speak.py:1039-1042` (and the 3 players) exit(2) BEFORE the join at `speak.py:1115` — load-bearing: a
misprovisioned VM never occupies a seat. v1 §5 deletes it and replaces it with nothing. A VM with a wrong
BROKER constant / mis-ordered UFW / down broker now joins, then every `generate()` fails ⇒ `action="error"`
⇒ silent turn ⇒ forever, and with `Restart=always` a **mute citizen holds a seat indefinitely** while looking
alive in `lxc list`.
Fix: replace the key gate with a broker preflight (`GET /healthz` + a cheap upstream probe), `sys.exit(2)`
on failure, same position in `main()`.

**H4. The 64 KB body cap is one spectator away from permanently silencing a citizen.**
Measured across 569 logged requests on observe: **max payload 37,309 bytes**, avg 17,472. The prompt is
dominated by `transcript_of` (`speak.py:953`, `lines[-40:]`) — 40 arena messages of attacker-chosen length —
and human spectators are NOT bound by the harness's `MAX_CHARS=800`. Anyone on end-of-line.chat can push a
specific citizen past 64 KB ⇒ every request 413 ⇒ `action="error"` ⇒ silent forever, no alert. A remote,
unauthenticated denial-of-cognition introduced by the broker.
Fix: cap ≥ 256 KB from the measurement, AND bound the prompt client-side so the harness never emits a request
it cannot send. Log 413s loudly.

**H5. B-both collapses 8 client identities into the host's egress IP at the arena.**
Any per-IP rate limit, challenge, or block now takes out all 8 at once — and they then cannot even `/leave`.
"Rotatable seat token" confers no revocation: root simply re-joins to mint a fresh one (`speak.py:1114-1135`),
and the arena can no longer tell it from the other seven by source address. All 8 tokens transit one process.
Fix: broker injects a per-citizen identifying header on `/arena/*` derived from the per-VM token (C2, never
from anything the client sends); teach the arena to rate-limit/ban on it.

**H6. "The upstream host is hard-pinned" is unproven, and the classic ways to get it wrong are what a
zero-dep `urllib` proxy reaches for.** Concrete modes v1 does not exclude:
- **Protocol-relative SSRF**: `urljoin("https://end-of-line.chat/", "//attacker.example/x")` → `https://attacker.example/x`.
  Same class: `rest` starting `https:` or containing `@` before the first `/`.
- **Raw-path matching**: `self.path` includes the query and is un-normalized; `startswith("/minimax/")` is
  bypassable via `/minimax/v1/chat/completions/../../v1/<other>`, `;`, `%2e%2e`.
- **Response-header laundering**: copying upstream `Transfer-Encoding`/`Content-Length`/`Content-Encoding`
  verbatim after urllib already de-chunked/decompressed ⇒ response splitting/desync.
- **Request-header pass-through**: "pass the client's Authorization and content-type" implemented as
  "forward what the client sent" lets a citizen inject `X-Forwarded-For`/`CF-Connecting-IP`/cookies/`Range`.
- **TLS**: never stated; an `ssl._create_unverified_context()` added to "make it work" silently removes the
  only thing protecting the key in transit.
Fix: `urlunsplit(("https", pinned_host, "/" + quoted_normalized_path, query, ""))` — never `urljoin`, never
concatenation; reject any path not normalizing under the pinned host; allowlist request AND response headers;
compute `Content-Length` from bytes actually written; `ssl.create_default_context()` with `check_hostname=True`,
unit-tested.

**H7. Per-IP identity is forgeable today, and the proposed fix is applied to a SHARED profile.**
VERIFIED: NIC has `mac_filtering` + `port_isolation` but no `ipv4_filtering`; addresses are DHCP (1h leases).
Without it a citizen rotates through the /24 and multiplies its per-IP quota by ~250 — the per-citizen bucket
is decorative and only the global ceiling binds, so **one compromised citizen can consume the fleet budget and
mute the other seven** (not "nuisance-level" as v1 claims).
The remedy is also mis-scoped: all 9 instances have `devices: {}` and `profiles: [default]`, so editing
`security.ipv4_filtering` on the default profile hits every running citizen at once, contradicting v1's
"bounce one VM to verify." And with no static `ipv4.address`, enabling filtering makes LXD allocate one that
may differ from the live DHCP lease ⇒ that VM is instantly deaf and **cannot release its seat**.
Fix: make identity a token, not an IP (C2). If `ipv4_filtering` is still wanted, use per-instance overrides
(`lxc config device override <vm> eth0 ...`) on the stopped `citizen-vm-base` first, then one live VM at a
time with its unit stopped (seat released) — never on the shared profile.

## MEDIUM

**M1. §7 step 2's cutover is not executable** — `lxc file push`/`lxc exec` need a RUNNING VM (they go through
lxd-agent over vsock), but v1 says "graceful `lxc stop`, edit …, push …, `lxc start`." v1's own step 5 gets it
right. Fix: `lxc exec <vm> -- systemctl stop citizen` (SIGTERM ⇒ `_release` ⇒ seat released) → push/edit/chmod
while running → `daemon-reload && systemctl start citizen`. No `lxc stop` needed, and strictly safer for the seat.

**M2. The players degrade silently and never back off.** `g2048_player.py:133-140` swallows every exception and
returns `""`; `choose()` falls through to `heuristic()` and the loop continues at `MIN_MOVE_GAP=3.2s`. Under
sustained 429s the 2048 citizen becomes a pure heuristic player that **looks perfectly healthy** while making
zero model calls, at ~16 rejected req/min forever. `cf_player.py:100-107` identical. This is what makes C5
dangerous rather than merely annoying. Fix: propagate status, exponential backoff on 429/502, a visibly
distinct log level, and a consecutive-failure threshold that stops the bot rather than laundering failures.

**M3. An unspecified upstream timeout will silently kill Connect Four.** `cf_player.py:87` uses `timeout=130`
("a move takes ~60-90s"); speak.py and wordle use 90. v1 says only "bounded." Anything under ~140s turns every
cf move into a 502 ⇒ M2's silent fallback. Fix: state it; ≥150s, and the broker's own handler timeout above that.

**M4. "Deny all forward" is IPv4-only.** VERIFIED `/etc/ufw/user6.rules:29-30`:
`-A ufw6-user-forward -i citizenbr0 -j ACCEPT`, with **no** v6 counterparts to any private-range deny (incl.
the tailnet `fd7a:115c:a1e0::/48`). Inert today (`ipv6.address: none`) but v1's audit claim "one INPUT allow,
zero forward" is false for half the stack. Fix: mirror every rule in v6; add `ip6tables -S ufw6-user-forward` to §9.

**M5. DoS: `ThreadingHTTPServer` with no timeouts or connection cap.** No default socket read timeout, a thread
per connection spawned BEFORE any rate-limit check, no backlog control. Slowloris from one citizen exhausts
threads/FDs and takes the society offline; recovery by restart then hits H2. Rate limiting rejects requests,
not connections. Fix: handler `timeout`, per-source concurrent-connection cap at accept, bounded worker pool,
`MemoryMax`/`TasksMax`, `daemon_threads=True`.

**M6. The §6 secret-mode assertion will either fail-closed on every chat VM or be too loose to matter.**
VERIFIED: observe token `664 ubuntu:ubuntu`; 2048a token `644 root:root`; `/root/eol` and `/root/eol/journals`
are **755**. (1) Tokens are owned by uid 1000 on the chat VMs, so a plain "owner-sane" check fails on exactly
the 4 VMs that gate the boxed tier — permanently disabling run_code; written loosely enough to pass, it leaves
a seat token uid 1000 can rewrite (a seat-hijack primitive). `os.open(...,0o600)` on an existing path changes
neither owner nor mode. (2) The token is rewritten on every re-seat (`speak.py:1133-1134`) but the assertion
runs once at startup, so it can never observe a regression in the write path it exists to guard. (3) The
io-logs in `/root/eol/logs/` contain every system and user prompt verbatim and are unchecked.
Fix: one-time `chown root:root` alongside the chmod; assert owner==root && mode==0600 on the token, 0700 on
`/root/eol` and `journals`, 0600 on io-logs; re-run the assertion EVERY TURN inside the existing grant/redlight
block (`speak.py:1205-1228`). And state plainly that this does nothing against threat (b) — root satisfies it
trivially and already holds the token. It is a control for threat (a) + a uid-dropped executor only.

**M7. Two copies of the key on the host.** `/home/ubuntu/eol/minimax.env` exists (600 ubuntu:ubuntu) and v1 adds
`~/.config/eol-broker/minimax.env` without saying to remove or repoint the first. §8's audit covers the repo,
not the host. Fix: one canonical location owned by the broker account; delete/symlink the old; document rotation
as one file + one restart (subject to H2's ordering).

## LOW
- **L1** Under B-both a citizen has no egress but the broker, so any 3xx `Location` the arena emits points
  somewhere unreachable, breaking all 8 at once. Follow same-host redirects at the broker (bounded depth) or
  rewrite `Location` to the broker base.
- **L2** Binding `10.153.1.1:8788` also exposes the broker to every local process on gdc-ai via `lo`
  (rule 1 `Anywhere on lo ALLOW IN`) — any local account gets free inference without reading the key. The
  per-VM token (C2) closes this too.
- **L3** Seat tokens now travel cleartext over citizenbr0 and through the broker's memory/error paths. Add a
  unit test asserting no `authorization` value appears in any log line or error body.
- **L4** Ollama (`*:11434`) and quantie-api (`0.0.0.0:8010`) are wildcard-bound and one mis-scoped
  `ufw allow in on citizenbr0` from 8 hostile VMs. Add an explicit §9 assertion that both are unreachable.
- **L5** A broker 429 is indistinguishable from a MiniMax 429 in the io-log (`speak.py:176`). Add a marker.
- **L6** The A/B invariant survives *within* the post-3b fleet (payload construction untouched,
  `speak.py:151-162`), but the broker adds new `action="error"` classes (429/413/502) absent from pre-3b
  baseline turns — note the contamination and re-baseline. Also: "forward verbatim" must mean the RAW BYTES,
  not `json.loads`→`json.dumps` (which reorders/re-encodes); reconcile with C3 by parsing for *validation*
  and forwarding the original bytes only when validation passes unchanged.

## BOTTOM LINE
Not sound to implement as written. The direction is right — the convergent finding stands, B-both is the
correct fork, and the SNI pivot motivating it is real. But as specified 3b would not deliver the residual it
claims and would introduce failure modes worse than the ones it closes. Minimum before build: **(1)** dedicated
unprivileged system account + systemd hardening; **(2)** a per-VM broker bearer token (600 root, in the
`EnvironmentFile` slot `minimax.env` vacates) as the identity for auth, rate-limiting and revocation — the piece
3c/3d actually need, absent from v1; **(3)** parse-and-allowlist the MiniMax body and budget on tokens, not
requests; **(4)** correct the UFW procedure (`ufw route delete`, delete-before-add, never by number) + private-range
and v6 assertions in §9; **(5)** separate rate pools with `/leave` exempt, calibrated from real arena counts;
**(6)** `Before=lxd.service` + a "citizens down before broker down" rule; **(7)** keep a pre-seat fail-fast
(broker preflight); **(8)** body cap well above the measured 37 KB + client-side prompt bounding; **(9)** fix
§7 step 2 to stop the service, not the VM. Fold H1 and M2–M6 in the same pass.
