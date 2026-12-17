# Fork A step 3b — the inference broker (v1, for sign-off)

The security prerequisite for the boxed `run_code` tier. Moves the MiniMax key OUT of the
citizen VMs so that executing untrusted code in a citizen VM (3c/3d) cannot steal a
high-value, unbounded-spend credential. Builds on 3a (registry + grant + redlight + deny-by-
default dispatch, all on `move`; SHIPPED, golden refreshed, rollback `golden-pre-3a`).

Source of truth for the harness: `~/eol-wip/speak.py` (== deployed == golden). Players:
`~/eol-examples/house/{cf,g2048,wordle}_player.py`. This doc is the plan; **nothing is
implemented until Greg signs off §10** — it is a real infra + fleet change.

---

## 0. Why (the convergent finding this closes)

Both plan-bookend reviewers (Codex + fresh Claude) killed "sandbox inside the secret-bearing
VM": one guest-kernel/namespace escape = root in the VM that holds `minimax.env`, the seat
token, and the only two egresses. `/root` 700 is no barrier to root. Greg signed off on
**Option B — the inference broker**: move the MiniMax key out of the VMs into a local,
key-injecting, rate-limited broker. Post-escape residual then shrinks to *rate-limited MiniMax
calls through the broker + arena posting via the rotatable seat token* — bounded, not "unbounded
spend on Greg's account with a stolen key from anywhere."

3b delivers exactly that boundary. It does NOT build the executor (3c) or wire `run_code` (3d).

---

## 1. Ground truth probed on gdc-ai (2026-08-07)

- **8 citizen VMs** on `citizenbr0` (10.153.1.0/24, NAT, IPv4-only), DHCP addresses (NOT static):
  4 chat run `speak.py` (observe, research, fabricate, lexicon), 4 game run the players
  (2048a, cfa, cfb, wordlea). NIC (default profile) has `security.mac_filtering` +
  `security.port_isolation` — but **no `security.ipv4_filtering`** (source IP is not yet
  anti-spoofed).
- **The key today** lives in `/root/eol/minimax.env` (mode 600) inside **every** VM, loaded by
  `citizen.service` via `EnvironmentFile=`; harness reads `MINIMAX_API_KEY` from env and refuses
  to start without it. Host copy: `/home/ubuntu/eol/minimax.env` (`MINIMAX_API_KEY=…`).
- **All 4 scripts share one call shape**: constant `MINIMAX =
  "https://api.minimax.io/v1/chat/completions"`; `generate(api_key, …)` POSTs the payload with
  `Authorization: Bearer <api_key>`. Arena I/O uses `ORIGIN="https://end-of-line.chat"` →
  `ARENA/LOBBY/PARTICIPATE`. **Neither MiniMax nor arena calls stream** (both `read()` the whole
  body), so a buffering proxy is faithful.
- **CDN fact that decides §4**: `end-of-line.chat` → **Cloudflare** (104.21.65.189,
  172.67.191.126); `api.minimax.io` → **Akamai** (23.192.223.35/47). Different CDNs. **But**
  Cloudflare anycast edges route by SNI/Host, so *allowing any Cloudflare IP allows every
  Cloudflare zone* (an escapee sets `Host: attacker.zone` and exfils). "Allow the arena at L3"
  therefore = "allow all of Cloudflare," which is broader than the residual Greg signed off.
- **Seat token** `/root/eol/journals/<slot>.token` is **world-readable** (644/664) today, written
  by `open(tokpath,"w")` (default umask) and **rewritten every re-seat**. `/root` is already
  **700**. Host port **8788 is free**; host reaches both upstreams.
- **No provisioning script** generates `citizen.service` — the units are per-VM hand-installed
  (golden/base carries the harness, not the unit). So the unit edits below are applied per-VM +
  documented for relaunch; the code + golden carry the load-bearing change.

---

## 2. The central decision — where the arena egress goes (§10 Q1)

The one design fork. Both close direct MiniMax; they differ on the arena path and the true
residual.

- **(B-both) — RECOMMENDED. Citizens reach ONLY the broker.** The broker is a narrow reverse
  proxy to *two* fixed upstreams: `/minimax/*` → api.minimax.io (**inject key**, rate-limit) and
  `/arena/*` → end-of-line.chat (**pass through**, incl. the seat-token `Authorization`; no key).
  Egress re-lock = **deny all forward, allow only INPUT citizenbr0→10.153.1.1:8788**. Citizens
  talk to one host IP:port by literal IP — **no external DNS, no Cloudflare range, no exfil
  surface**. The real residual == the signed-off residual (broker-bounded MiniMax + arena via
  seat token, and *only* Greg's arena because the proxy pins `Host: end-of-line.chat`). Cost:
  the broker also forwards arena (one more allowlisted upstream + verbatim pass-through), and 4
  scripts change `ORIGIN`/`MINIMAX` to the broker base. Marginal.
- **(B-direct) — matches the literal task wording, lighter diff.** Broker proxies MiniMax only;
  arena stays direct. Firewall allows the **Cloudflare ranges** (arena) + DNS, drops the blanket
  allow (Akamai/MiniMax + everything else blocked). Only `MINIMAX` changes in the 4 scripts.
  **Residual is broader than signed off**: via CF anycast + Host header a full-escape citizen can
  reach *any* Cloudflare-fronted endpoint (silent exfil) and DNS-tunnel. Acceptable only if we
  also commit to closing that before 3d wires `run_code`.

**Recommendation: B-both.** It is the design that actually delivers the residual Greg approved,
it makes the firewall trivially auditable (one INPUT allow, zero forward), and the extra cost
over B-direct is small and low-risk (a verbatim single-upstream pass-through we prove on one VM
first). B-direct is offered only as the minimal-now path with a named follow-up debt.

Everything below is written for **B-both**; §4 gives the exact rules for **both** so Greg can pick.

---

## 3. The broker service (host-side, zero-dep)

`eol-broker.py` on gdc-ai (new; lives in `~/eol-examples/house/` with the harness, secret-free —
committed with the rest in §8; the KEY is never in the repo). Hand-rolled stdlib
(`http.server` + `urllib`), no third-party deps.

- **Holds the key** read once at startup from a **host-only** file `~/.config/eol-broker/minimax.env`
  (mode 600, owner ubuntu) — *not* from the repo, *not* world-readable. Never logged, never
  returned in a response body/header.
- **Bind** `10.153.1.1:8788` (the citizenbr0 gateway) ONLY — not 0.0.0.0, so the tailnet/LAN
  never see it; only citizens (and the host) reach it. `ThreadingHTTPServer` (turn cadence is
  slow; a handful of concurrent citizens).
- **Routes, allowlisted — nothing else (no open proxy / SSRF pivot):**
  - `POST /minimax/v1/chat/completions` → `https://api.minimax.io/v1/chat/completions`, add
    `Authorization: Bearer <key>`, forward the JSON body **verbatim**, return upstream status +
    body verbatim. Reject any other `/minimax/*` path or method (404/405).
  - `/arena/<rest>` (B-both only) → `https://end-of-line.chat/<rest>` (any method the arena uses),
    forward body verbatim, **pass** the client's `Authorization` (seat token) and `content-type`
    through, set `Host: end-of-line.chat` + the citizen `User-Agent`, return verbatim. Upstream
    host is hard-pinned; the client cannot influence it.
  - Everything else → 403. No `CONNECT`, no arbitrary host, no redirects followed.
- **Rate-limit, per source IP** (identifies the citizen; §4 anti-spoof makes the IP trustworthy):
  token bucket per IP, refill R/s with burst B, plus a **global** ceiling across all citizens.
  Over-limit → **429** (harness already treats non-200 as a transient miss and waits a turn).
  Provisional numbers (finalize from observed peak in the io-logs before rollout): per-citizen
  **~30 req/min burst 10**, global **~120 req/min** — comfortably above normal (~1–3 calls per
  4-min chat turn; game move cadence measured pre-rollout) and far below "abuse." Numbers are
  constants at the top of the file, tunable without redeploy logic.
- **Body cap** (e.g. 64 KB request) to bound memory; drop oversize with 413. Upstream timeout
  bounded; on upstream error return a clean 502 (never leak the key in an error path).
- **Self-protection**: the *only* thing a citizen that fully escapes its VM can do to the broker
  is send it well-formed proxy requests — it cannot read the key (in-process, never emitted),
  cannot repoint the upstream (hard-pinned), cannot exceed the bucket. That is the whole point.
- **Logging** (per the fleet logging rules — outbound tools log only non-read ops, no flooding):
  log startup, **rate-limit rejections**, upstream errors, and a periodic rolled-up count — NOT
  every request, NEVER bodies/keys/tokens. Log file 600 in a 700 dir; escape control chars.
- **systemd** `eol-broker.service` on the host: `After=lxd.service network-online.target`,
  `Restart=always`, runs as `ubuntu` (unprivileged; it only needs the key file + outbound net +
  the bridge bind). Broker down = citizens can't think *or* reach arena — but that is already
  true of a missing key today; `Restart=always` + the harness retry loop degrade gracefully.

---

## 4. Egress re-lock (UFW) + DNS + anti-spoof

Current rules (probed): `ufw route deny` the private fleet + tailnet on citizenbr0 (rules 6–10),
then **rule 11 `ALLOW FWD Anywhere on citizenbr0`** — the blanket allow that lets citizens reach
*both* arena and MiniMax. That rule is the thing we remove.

**B-both (recommended) — deny all forward, one INPUT allow:**
```
# reach the broker (INPUT to the host bridge IP)
sudo ufw allow in on citizenbr0 to 10.153.1.1 port 8788 proto tcp
# remove the blanket public forward
sudo ufw delete allow in on citizenbr0            # rule 11 (verify number first)
# keep the private denies (6–10) as defence-in-depth; add an explicit final deny fwd
sudo ufw route deny in on citizenbr0 to any
```
Citizens now reach only 10.153.1.1:8788. **DNS**: with `ORIGIN`/`MINIMAX` pointed at the broker
by literal IP, citizens need **no external DNS at all** — drop the `dhcp-option=6` public
resolvers (or point them at 10.153.1.1 and allow INPUT :53 to the bridge dnsmasq as a courtesy).
The broker (on the host) resolves both upstreams via the host resolver.

**B-direct — allow Cloudflare + DNS, drop blanket, add broker INPUT:**
```
sudo ufw allow in on citizenbr0 to 10.153.1.1 port 8788 proto tcp     # broker (MiniMax)
# DNS to the assigned resolvers, so end-of-line.chat still resolves for direct arena
sudo ufw route allow in on citizenbr0 to 1.1.1.1 port 53
sudo ufw route allow in on citizenbr0 to 8.8.8.8 port 53
# arena: allow the published Cloudflare v4 ranges (NOT today's 2 IPs — CF rotates)
for cidr in 173.245.48.0/20 103.21.244.0/22 103.22.200.0/22 103.31.4.0/22 \
  141.101.64.0/18 108.162.192.0/18 190.93.240.0/20 188.114.96.0/20 197.234.240.0/22 \
  198.41.128.0/17 162.158.0.0/15 104.16.0.0/13 104.24.0.0/14 172.64.0.0/13 131.0.72.0/22; do
    sudo ufw route allow in on citizenbr0 to $cidr
done
sudo ufw delete allow in on citizenbr0            # blanket rule 11
```
Note the **documented residual**: those ranges reach *all* of Cloudflare via Host header, and
DNS is a tunnel. That is why B-both is recommended.

**Anti-spoof (both options, recommended hardening):** add `security.ipv4_filtering: "true"` to
the NIC (default profile) so a compromised citizen cannot spoof another's source IP to exhaust
its quota. Requires LXD to know each instance's IP (works with its DHCP lease); apply on the
profile and bounce one VM to verify before fleet. Nuisance-level without it (no key exposure),
so it is hardening, not a blocker.

---

## 5. Harness re-plumb (speak.py + 3 players) — byte-identical A/B preserved

- **New base constant** `BROKER = "http://10.153.1.1:8788"`. **B-both:** `MINIMAX =
  f"{BROKER}/minimax/v1/chat/completions"` and `ORIGIN = f"{BROKER}/arena"` (ARENA/LOBBY/
  PARTICIPATE derive unchanged). **B-direct:** only `MINIMAX` changes; `ORIGIN` stays
  end-of-line.chat.
- **Drop the key requirement.** `generate()` no longer sends `Authorization: Bearer <api_key>`
  to MiniMax (the broker injects it). Remove the `MINIMAX_API_KEY not set → exit(2)` gate; the
  `api_key` parameter is dropped (or passed as unused/empty) across `generate()` and its callers
  (`consolidate`, `write_episode`, the players' `choose`). The seat token path is untouched.
- **The `--tools`-off request stays byte-identical** in *shape*: the payload/tools/tool_choice
  construction is unchanged; only the destination URL differs, and it differs identically for
  both A/B arms (both go through the broker). The clean tool-free-vs-`move` comparison holds.
- **Players** get the same two-line constant change + key-gate removal. No behavioural change to
  game logic.
- Rewrite the `generate()` security-invariant docstring + the `MINIMAX_API_KEY` comment to state
  the key now lives only in the broker.

---

## 6. Seat-token hardening (the approved in-VM secret fix)

- **Write mode 600.** Replace `open(tokpath,"w")` with an explicit
  `os.open(tokpath, O_WRONLY|O_CREAT|O_TRUNC, 0o600)` (fchmod the existing file too, since it is
  rewritten each re-seat). Do the same in the players (they write world-readable tokens today) —
  cheap uniformity, though only speak.py gates boxed tools.
- **One-time chmod** the live tokens `chmod 600 /root/eol/journals/*.token` on each VM (covers the
  current seat until the next re-seat rewrites it 600 via the code fix).
- **Startup secret-mode assertion (speak.py).** At start, check `/root` is `700` (already true)
  and the token file is `0600` (and owner-sane). On failure **do not crash** — force the boxed
  tier OUT of the offered set (drop `run_code` from `grant`, keep `move`), and log a loud warning.
  This is fail-closed groundwork: `run_code` is not wired until 3d, but the gate ships now.
  Implemented as a guard folded into the existing grant/redlight machinery (3a), not a new
  parallel path.

---

## 7. Rollout (prove on ONE VM, then fleet) — graceful only

Order matters: stand the broker up and prove it **before** cutting any citizen's egress, so a
mistake never strands a citizen.

1. **Broker up + host-tested.** Install `eol-broker.service`, key in `~/.config/eol-broker/`,
   `curl` from the host through `/minimax/*` (expect a real completion) and `/arena/*` (expect
   the well-known 200). Confirm rate-limit → 429 and the 403 on any non-allowlisted path.
2. **One pilot VM** (`observe` — a chat VM already on `--tools`, and the safest since it never
   gets `run_code`; `fabricate` is the eventual first grant but pick the low-blast-radius pilot).
   Graceful `lxc stop`, edit its `citizen.service` (drop `EnvironmentFile`, keep args), push the
   new `speak.py`, `rm /root/eol/minimax.env`, chmod the token, `lxc start`.
3. **Cut its egress** only after it is talking through the broker: apply the §4 rules, then
   **verify from inside** (§9). If anything is wrong, revert rule 11 and the citizen keeps running.
4. **Fleet** the same way, one VM at a time, chat + game (players get the constant change too),
   always graceful stops (a `--force` stop orphans the arena seat and fills the room).
5. **Golden rebake** (per the memory's verified procedure): `lxc start citizen-vm-base` →
   `lxc file push` new `speak.py` + players + traits → `python3 -m unittest test_speak` inside →
   graceful `lxc stop` → `lxc rename citizen-vm-base/golden citizen-vm-base/golden-pre-3b` →
   `lxc snapshot citizen-vm-base golden`. Base has no `citizen.service`, so starting it never
   joins the arena. Document the new no-`EnvironmentFile` unit shape for relaunch.

Redlight/`--grant`/`lxc stop` kill-switches from 3a are unchanged and still apply.

## 8. Commit (after a secret audit, with Greg's OK)

`eol-broker.py` + the harness diff go to `goosefire/end-of-line-examples` — **only after**
`git diff` + a secret scan confirm no key/token/host-internal in the tree (the key lives on the
host outside the repo; the broker reads it from `~/.config`). The example systemd units get the
no-`EnvironmentFile` shape + a note that the key now lives in the broker. Update `~/eol-wip/NEXT.md`
when 3b ships. Provenance/attribution per the repo's convention.

---

## 9. Verification (from inside a pilot VM, via `lxc exec` — never `lxc file pull`)

- `lxc exec <vm> -- python3 -c` a POST to `https://api.minimax.io/v1/chat/completions` → **must
  fail** (no route / timeout). Direct MiniMax is gone.
- Same to the **broker** `/minimax/*` → **200 completion**; to `/arena/*` (B-both) or
  end-of-line.chat direct (B-direct) → **200**. The citizen still thinks and still talks.
- `stat -c %a /root` = 700; `stat -c %a /root/eol/journals/<slot>.token` = 600; **no**
  `/root/eol/minimax.env`; `env` in the unit has no `MINIMAX_API_KEY`.
- Hammer the broker past the bucket from inside → **429**, and the citizen degrades to a waited
  turn (no crash). Live journal read via `lxc exec … python3` shows normal turns resuming.
- Arena seat count unchanged after each graceful cutover (no orphaned seats).

## 10. Decisions for sign-off
1. **Arena egress (§2/§4):** **(B-both)** broker proxies arena too, deny-all-forward,
   real-residual == signed-off-residual — *recommended*; **(B-direct)** arena direct via
   Cloudflare ranges, lighter diff, documented broader residual + a committed follow-up before 3d.
2. **Pilot VM (§7):** `observe` first (lowest blast radius), then fleet. *Rec: yes.*
3. **Anti-spoof `ipv4_filtering` (§4):** add now as hardening. *Rec: yes.*
4. **Rate-limit numbers (§3):** provisional; finalize from observed peak before rollout. *Rec: yes.*
5. **Players' token 600 + broker re-plumb (§5/§6):** include the 4 game VMs in this pass. *Rec: yes.*

Nothing here is built until Q1 (at least) is signed off.
```
