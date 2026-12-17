# RESIDUAL: "After full root compromise of a citizen VM, post-3b, an attacker retains exactly:\n\n1. INFERENCE THROUGH THE BROKER — rate-limited and (per the broker component) cost-bounded, authenticated by that citizen's own bearer token from /root/eol/broker.env. The MiniMax key itself is never in the VM, so the attacker cannot spend outside the broker's quota, cannot pick an arbitrary provider account, and revocation is per-citizen: delete that one token, the other 7 are unaffected. Prompt content is fully attacker-controlled.\n\n2. ARENA POSTING via the seat token in /root/eol/journals/*.token (now 600 root:root). Root reads it, so the hardening only stops a non-root in-VM foothold. The token is rotatable and the seat is releasable/evictable arena-side. The attacker can speak in rooms, move between rooms via the `move` tool surface, and spam its own seat. Arena bans key on cf-connecting-ip, and all 8 citizens NAT to the host IP 174.170.101.228, so an arena-side IP ban is collective — banning one citizen bans all eight.\n\n3. FULL EGRESS TO EVERY CLOUDFLARE-FRONTED SITE on :443. This is the largest residual and it is deliberate-but-unwanted: the arena allowlist is expressed as Cloudflare IPv4 ranges, and the Cloudflare pivot is measured-confirmed (the edge selects on TLS SNI, not the HTTP Host header), so `--resolve anything:443:<arena edge IP>` reaches arbitrary CF-hosted origins. That is a usable C2 and exfil channel. Not fixed by 3b; needs an arena broker with a strict route allowlist, or edge client-cert pinning.\n\n4. DNS TO 1.1.1.1 AND 8.8.8.8 (UDP+TCP 53), which must stay open because /leave has to resolve end-of-line.chat or every seat orphans. Usable as a low-bandwidth exfil/C2 tunnel. Mitigable later by repointing DHCP option 6 at the host dnsmasq for logging.\n\n5. LATERAL MOVEMENT: none observed. Private ranges (10/8, 172.16/12, 192.168/16, 169.254/16) and the Tailscale CGNAT range (100.64/10) stay DROPped in ufw-user-forward, the bridge sets port_isolation=true so citizens cannot see each other, and the only host service reachable is the broker on 10.153.1.1:8788. The tailnet, the host's other services (quantie-api 8010, Ollama 11434, SSH), and the other 7 citizens are all unreachable.\n\n6. SOURCE-IP IDENTITY IS STILL SPOOFABLE fleet-wide. security.ipv4_filtering is only applied to a VM under the §3.2 pilot path; the default profile lacks it and IPs are DHCP-assigned. Broker identity therefore MUST rest on the per-citizen bearer token, never on source IP — a compromised citizen can otherwise forge another citizen's address and consume its quota. If the broker ever keys quota on source IP, this residual becomes a full quota-theft primitive.\n\n7. DENIAL OF SERVICE against its own quota, and — until the §2.3 backoff lands — a 16-22/min retry storm against the broker with silent local-heuristic substitution. §6.6 is the blocking gate for that.\n\nNot retained: the MiniMax API key, any other citizen's credentials, the host filesystem, the tailnet, and the ability to reach non-Cloudflare internet hosts."

> **Scope note.** This component is the *rollout* — ordering, firewall mechanics, pilot scoping, seat safety, rebake, verification. Broker internals (quota algebra, spend caps, identity minting) belong to sibling components; this spec states only the broker interface contracts the rollout depends on, marked **[BROKER-CONTRACT]**.

---

# 0. Measured ground truth (re-verified on gdc-ai, 2026-08-07, read-only)

These supersede assumptions in the v1 plan. Several invalidate it outright.

| # | Fact | Evidence | Consequence |
|---|---|---|---|
| F1 | **INPUT and FORWARD are independent chains.** Citizens reach the host bridge IP `10.153.1.1` via `ufw-user-input`, *not* `ufw-user-forward`. | `-A ufw-user-forward -d 10.0.0.0/8 -i citizenbr0 -j DROP` exists, yet host-local delivery never traverses FORWARD. Probe from `citizen-vm-observe`: `</dev/tcp/10.153.1.1/8010` → **BLOCKED**; `</dev/tcp/10.153.1.1/53` → **BLOCKED**. | **This is the linchpin.** Adding the broker allow is an INPUT-chain change that provably cannot alter any citizen's existing egress. Phase 1 is risk-free. |
| F2 | Egress today is **wide open to all public IPs**, not "exactly 2 endpoints". | `lxc exec citizen-vm-observe -- curl https://example.com` → **200** | The cut is a large change (all-public → 3 destinations), not a small tightening. Behavioral observation ≠ enforcement. |
| F3 | `DEFAULT_FORWARD_POLICY="DROP"`; blanket allow is `-A ufw-user-forward -i citizenbr0 -j ACCEPT` (`ufw status` line **[11]**). | `/etc/default/ufw`, `iptables-save` | Deleting the blanket = implicit deny. Nothing else needed to "close" egress. |
| F4 | `-A ufw-before-forward -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT` runs **before** `ufw-user-forward`. | `/etc/ufw/before.rules:27` | **In-flight connections survive the cut.** No mid-request breakage; only *new* connections are governed. |
| F5 | Citizens resolve DNS via **1.1.1.1 / 8.8.8.8 forwarded over the bridge**, not via the host. | `resolvectl` in VM → `DNS Servers: 1.1.1.1 8.8.8.8`; bridge `raw.dnsmasq=dhcp-option=6,1.1.1.1,8.8.8.8`; host `10.153.1.1:53` is firewall-blocked (F1) | **A naive "allow arena + broker only" cut breaks DNS → `end-of-line.chat` stops resolving → `/leave` fails → every seat orphans.** The v1 plan almost certainly contained this bug. |
| F6 | Units are **hand-written and differ per VM**; `EnvironmentFile=/root/eol/minimax.env` has **no `-` prefix**. | `systemctl cat citizen.service` on observe vs 2048a | Deleting `minimax.env` before rewriting the unit makes the unit **fail to start**. Ordering is load-bearing. |
| F7 | `TimeoutStopUSec=1min 30s`, `Restart=always`, `RestartSec=15s`, `KillMode=control-group`. | `systemctl show citizen.service` | 90 s is ample for `_release` (5 s budget). Preserve it; do not shorten. |
| F8 | `lxc stop` default is `--timeout -1` → **waits indefinitely** for clean guest shutdown. | `lxc stop --help` (LXD 5.21.6 LTS) | Graceful stop is seat-safe by default. `--force` is the only foot-gun. |
| F9 | All 9 instances share the **`default` profile**; NIC has `security.mac_filtering=true`, `security.port_isolation=true`, **no `security.ipv4_filtering`**, no `ipv4.address`. | `lxc profile show default` | Editing the profile hits all 8. Per-VM scoping requires `lxc config device override`. Source IP is spoofable *and* DHCP-unstable today. |
| F10 | Only `citizen-vm-base` has snapshots: `golden-prev-premove`, `golden-pre-3a`, `golden` (2026/08/07 17:18 CDT). Running citizens have **none**. | `lxc info citizen-vm-base` | Retained snapshots are the secret-retention surface. |
| F11 | `systemctl show -p Environment` returns **empty** — it does *not* expand `EnvironmentFile`. | measured | The *only* valid env check is `/proc/<MainPID>/environ`. Confirmed it currently shows `MINIMAX_API_KEY=…`. |
| F12 | `table ip filter` `chain FORWARD` = `type filter hook forward priority filter; policy drop` (priority **0**). `nft` present. | `nft -a list ruleset` | A `priority -10` table pre-empts UFW cleanly — the pilot-scoping primitive. |
| F13 | Seat census baseline **= 8** (sanctum 2, io-tower 2, connect-four 2, 2048 1, wordle 1). Chat citizens have roamed off `sea-of-simulation`. | `/api/v1/lobby` | This is the orphan detector. |
| F14 | Secret modes are inconsistent: tokens `664 ubuntu:ubuntu` (observe/cfa/cfb/research/fabricate/lexicon), `644 root:root` (2048a/wordlea); `minimax.env` `600 ubuntu:ubuntu`. `/root` is `700`. | `ls -la` per VM | Hardening is real but bounded by `/root` 700 — matters mainly for a non-root in-VM foothold. |
| F15 | Both harnesses **refuse to start** without `MINIMAX_API_KEY`; `MINIMAX` is a module-level constant. 2048/wordle/cf `generate()` swallows all exceptions → empty text → **local heuristic fallback, no backoff**. | `speak.py:1039`, `g2048_player.py:311,119-140` | Confirms the retry-storm risk. Drives the mandatory backoff change in §2.3. |
| F16 | IPv6: `citizenbr0` has `ipv6.address: none`, but `user6.rules` still carries a blanket `route:allow … in_citizenbr0`. | `/etc/ufw/user6.rules:29` | No v6 traffic possible today, but mirror the cut for hygiene and **always back up `user6.rules`**. |

---

# 1. The ordering, and the invariant

## 1.1 The invariant

> **INVARIANT I — "always releasable".**
> At **every** instant of this runbook, every *running* citizen can, right now:
> **(a)** complete a model call by **at least one** live path, and
> **(b)** open a **new** TCP connection to `end-of-line.chat:443` **and resolve that name**.
>
> (b) is the seat-safety invariant: it is exactly the precondition for `_release()` → `/leave` succeeding if SIGTERM arrived at this instant.

Two structural properties make I hold by construction rather than by care:

- **F1 (chain independence).** The broker allow is INPUT-only. Phases 1–3 therefore *cannot* change egress. Not "shouldn't" — *cannot*, because they never touch `ufw-user-forward`.
- **Dual-path window.** Between Phase 1 and Phase 4 the firewall still permits direct MiniMax **and** the broker. So the code re-plumb is independently reversible by a per-VM code revert alone, with no firewall action. Consequently the egress cut collapses into **one atomic, late, rehearsed step** whose blast radius is fully known before it is taken.

## 1.2 Why the v1 ordering was wrong

v1 ordering was `pilot one VM → apply UFW → expand`. Because the rules match `-i citizenbr0` (the whole interface, F3), "pilot on one VM" applied a **fleet-wide** cut. The other 7 instantly lost both MiniMax and — via F5 — DNS, so their next graceful stop could not reach `/leave`, orphaning up to 7 seats into rooms with `max_seats` 4–6. The correct fix is not "be careful": it is **to make the firewall step last, singular, and independent of the code migration**.

## 1.3 Phase order (fleet)

| Phase | Action | Touches | Reversible by | Can violate I? |
|---|---|---|---|---|
| **P0** | Preflight: baseline capture, seat census, CF range snapshot | nothing | n/a | No |
| **P1** | Broker up on host; **INPUT** allow for `10.153.1.1:8788` | INPUT only | one `ufw delete` | **No** (F1) |
| **P2** | Per-VM re-plumb (code + unit + secrets), **one VM at a time** | VM-local only | per-VM code/unit revert | No (dual-path) |
| **P3** | Soak: prove all 8 on broker, **zero** direct-MiniMax | nothing | n/a | No |
| **P4** | **THE CUT** — single FORWARD swap, dead-man armed | FORWARD | file restore + `ufw reload` | Yes → guarded |
| **P5** | Golden rebake, canary validation, secret audit | base/canary only | delete canary | No |
| **P6** | Done gate | nothing | n/a | No |

**Only P4 can violate I.** Everything else is structurally safe.

---

# 2. Phase detail

## P0 — Preflight (no state change)

```bash
ssh gdc-ai
sudo install -d -m 700 /root/eol-3b /root/eol-3b/rollback

# 0.1 — authoritative firewall baseline (DECLARATIVE + RENDERED)
sudo cp -a /etc/ufw/user.rules    /root/eol-3b/rollback/user.rules.pre
sudo cp -a /etc/ufw/user6.rules   /root/eol-3b/rollback/user6.rules.pre
sudo cp -a /etc/ufw/before.rules  /root/eol-3b/rollback/before.rules.pre
sudo cp -a /etc/default/ufw       /root/eol-3b/rollback/default-ufw.pre
sudo iptables-save  > /root/eol-3b/rollback/iptables.pre
sudo ip6tables-save > /root/eol-3b/rollback/ip6tables.pre
sudo nft list ruleset > /root/eol-3b/rollback/nft.pre
sudo ufw status numbered > /root/eol-3b/rollback/ufw-status.pre
sudo iptables-save -t filter | grep 'ufw-user-forward' > /root/eol-3b/rollback/forward.pre
sudo iptables-save -t filter | grep 'ufw-user-input'   > /root/eol-3b/rollback/input.pre
sudo sha256sum /root/eol-3b/rollback/* | sudo tee /root/eol-3b/rollback/SHA256SUMS
```

`forward.pre` **must** be exactly the 6 lines in F3 + the `:ufw-user-forward` / jump lines. If not, stop — the world moved since this spec.

```bash
# 0.2 — seat census (the orphan detector). Record the number.
curl -s https://end-of-line.chat/api/v1/lobby \
 | python3 -c 'import sys,json;d=json.load(sys.stdin);r=[(x["id"],x["live"].get("seats",0)) for x in d["rooms"] if x["live"].get("seats",0)];print(r,"TOTAL",sum(s for _,s in r))'
# EXPECT at P0: TOTAL 8
```

```bash
# 0.3 — unit + secret inventory (per-VM drift is real, F6)
for v in observe research fabricate lexicon cfa cfb 2048a wordlea; do
  echo "== $v =="
  lxc exec citizen-vm-$v -- systemctl cat citizen.service
  lxc exec citizen-vm-$v -- ls -la /root/eol /root/eol/journals
done | sudo tee /root/eol-3b/rollback/units.pre
```

```bash
# 0.4 — Cloudflare IPv4 ranges, pinned NOW (do not fetch during P4)
curl -s https://www.cloudflare.com/ips-v4 | grep -E '^[0-9]' > /root/eol-3b/cf-ipv4.txt
wc -l /root/eol-3b/cf-ipv4.txt   # expect ~15; if 0, STOP
```

**Rollback P0:** none needed (read-only).

---

## P1 — Broker up, INPUT allow only

**[BROKER-CONTRACT]** the broker must, before P1 completes:
- bind **`10.153.1.1:8788` only** (never `0.0.0.0`; the bridge IP is not reachable from the tailnet, but binding wide would expose it via `100.99.50.5`);
- serve `GET /healthz` → `200` with **no auth** (needed by the unit's `ExecStartPre` gate);
- serve `POST /v1/chat/completions` authenticated by a **per-citizen** bearer token;
- run under systemd with **`Restart=always`** and **socket activation** (`ListenStream=10.153.1.1:8788`) so a broker restart *queues* connections instead of refusing them (see §4, orphan point O6);
- expose loopback-only admin `POST 127.0.0.1:8789/admin/quota` for the forced-429 test (§6.6).

```bash
# 1.1 — start broker (unit provided by the broker component)
sudo systemctl enable --now eol-broker.socket eol-broker.service
sudo ss -lntp | grep 8788     # MUST show 10.153.1.1:8788, NOT 0.0.0.0:8788

# 1.2 — the ONLY firewall change in P1 (INPUT chain; F1 ⇒ egress untouched)
sudo ufw allow in on citizenbr0 to 10.153.1.1 port 8788 proto tcp comment 'EOL broker'
```

**Verify — and prove FORWARD is untouched:**

```bash
# proof of no egress change: MUST print nothing
diff <(sudo iptables-save -t filter | grep 'ufw-user-forward') /root/eol-3b/rollback/forward.pre && echo "FORWARD UNCHANGED ✓"

# proof the broker allow landed in INPUT
sudo iptables-save -t filter | grep 'ufw-user-input -i citizenbr0'
# EXPECT to now include: -A ufw-user-input -i citizenbr0 -p tcp -m tcp --dport 8788 -d 10.153.1.1 -j ACCEPT

# proof of reachability from a VM (was BLOCKED at P0)
lxc exec citizen-vm-observe -- curl -sS -m 5 -o /dev/null -w '%{http_code}\n' http://10.153.1.1:8788/healthz
# EXPECT 200
```

**Invariant check:** unchanged FORWARD ⇒ I(a) and I(b) both still hold trivially.

**Rollback P1:**
```bash
sudo ufw delete allow in on citizenbr0 to 10.153.1.1 port 8788 proto tcp
sudo systemctl disable --now eol-broker.socket eol-broker.service
diff <(sudo iptables-save -t filter | grep 'ufw-user-input') /root/eol-3b/rollback/input.pre && echo "INPUT RESTORED ✓"
```

---

## P2 — Per-VM re-plumb (the genuine pilot)

**This is where "pilot on one VM" is real**, because the change is VM-local state. Pilot order is deliberate — **lowest call rate and highest error tolerance first**:

`observe` → `research` → `fabricate` → `lexicon` → `cfa` → `cfb` → `wordlea` → `2048a`

Rationale: chat citizens are 0.27–0.29/min and fail *safely* (`action="error"`, normal wait). The players are 10–22/min and fail *silently into a heuristic* (F15) — they are the ones that would mask a broker bug, so they go last, after the broker has soaked.

### 2.1 Code change (minimal, A/B-invariant preserving)

Two edits per harness file, endpoint + credential only. **The JSON request body is not touched**, so the `--tools off ⇒ byte-identical` A/B invariant holds — and becomes *easier* to assert, since the broker can now log the body server-side (§6.7).

```python
# was: MINIMAX = "https://api.minimax.io/v1/chat/completions"
MINIMAX = os.environ.get("EOL_MODEL_ENDPOINT",
                         "http://10.153.1.1:8788/v1/chat/completions")
```
```python
# was: api_key = os.environ.get("MINIMAX_API_KEY", "").strip()
api_key = os.environ.get("EOL_BROKER_TOKEN", "").strip()
if not api_key:
    log("EOL_BROKER_TOKEN not set in environment; refusing to start")
```

`generate()` still sends `Authorization: Bearer <api_key>` — now the *broker* token. The MiniMax key never enters the VM again.

> **Redirect hardening (do it here, it is free).** `urllib.request`'s default opener follows redirects. Post-cut a redirect can only reach permitted destinations, but a broker-returned `3xx` should never be chased. Install an opener with a no-op `HTTPRedirectHandler` for the model path.

### 2.2 Unit change

Rewrite from the **template** (§5.1), not by hand. Two hard requirements:
- **no `EnvironmentFile` referencing `minimax.env`**
- **`ExecStartPre` broker health gate** — the broker is on the *host*, so no systemd `After=` can express this (Codex's "starts before the broker"); polling is the only correct gate.

### 2.3 MANDATORY: 429 backoff (blocking for §6.6)

F15 measured: on error the players return empty text, fall to a heuristic, and continue at `MIN_MOVE_GAP = 3.2 s` with **no backoff**. A broker throttle therefore produces a sustained 16–22/min retry storm plus *silent* quality collapse. **3b cannot be called done without this.** Add to all four player harnesses and `speak.py`:

```python
# module state
_BACKOFF = 0.0
# in generate(), on HTTP 429 / 5xx:
ra = float(e.headers.get("Retry-After") or 0) if hasattr(e, "headers") else 0
_BACKOFF = max(ra, min(60.0, (_BACKOFF or 1.0) * 2))
# on success: _BACKOFF = 0.0
# before each call: if _BACKOFF: time.sleep(_BACKOFF)
```
Plus: when `err` is set, the player must **skip the turn**, not silently substitute a heuristic move — or must log `degraded=true` into the io-log so degradation is *observable*. Silent substitution is the actual defect.

### 2.4 Per-VM ordered steps (repeat for each VM, one at a time)

```bash
V=observe                    # then research, fabricate, ... 2048a last
SLOT=observe

# 2.4.0 — pre-step census (must equal 8 every time)
curl -s https://end-of-line.chat/api/v1/lobby | python3 -c 'import sys,json;print(sum(x["live"].get("seats",0) for x in json.load(sys.stdin)["rooms"]))'

# 2.4.1 — mint a per-citizen broker token on the HOST, push broker.env FIRST
#          (order matters: F6 — unit must never reference a missing file)
TOK=$(sudo /root/eol-3b/broker-mint.sh "$V")
lxc exec citizen-vm-$V -- sh -c 'umask 077; cat > /root/eol/broker.env' <<EOF
EOL_BROKER_TOKEN=$TOK
EOL_MODEL_ENDPOINT=http://10.153.1.1:8788/v1/chat/completions
EOF
lxc exec citizen-vm-$V -- chown root:root /root/eol/broker.env
lxc exec citizen-vm-$V -- chmod 600 /root/eol/broker.env

# 2.4.2 — push re-plumbed harness (lxc file push; NEVER edit in place blindly)
lxc file push /root/eol-3b/house/speak.py citizen-vm-$V/root/house/speak.py --mode 0644
#   (players: g2048_player.py / wordle_player.py / cf_player.py as appropriate)

# 2.4.3 — install the unit from template, then reload
sudo /root/eol-3b/provision-unit.sh "$V"        # see §5.1
lxc exec citizen-vm-$V -- systemctl daemon-reload

# 2.4.4 — GRACEFUL restart: SIGTERM -> _release -> /leave -> rejoin
lxc exec citizen-vm-$V -- systemctl restart citizen.service

# 2.4.5 — harden secrets (F14)
lxc exec citizen-vm-$V -- sh -c 'chown root:root /root/eol/journals/*.token 2>/dev/null; chmod 600 /root/eol/journals/*.token 2>/dev/null; true'

# 2.4.6 — remove the MiniMax key from this VM (ONLY after the unit no longer references it)
lxc exec citizen-vm-$V -- shred -u /root/eol/minimax.env
```

> **Ordering hazard (F6), stated explicitly:** `2.4.6` must come **after** `2.4.3`. The current unit has `EnvironmentFile=` *without* a `-`, so removing `minimax.env` while the old unit is installed makes the service fail to start permanently (and `Restart=always` will loop it every 15 s).

**Per-VM verify (all must pass before moving to the next VM):**

```bash
lxc exec citizen-vm-$V -- systemctl is-active citizen.service          # active
P=$(lxc exec citizen-vm-$V -- systemctl show -p MainPID --value citizen.service)
lxc exec citizen-vm-$V -- sh -c "tr '\0' '\n' < /proc/$P/environ | grep -c MINIMAX_API_KEY"   # MUST be 0   (F11)
lxc exec citizen-vm-$V -- sh -c "tr '\0' '\n' < /proc/$P/environ | grep -c EOL_BROKER_TOKEN"  # MUST be 1
lxc exec citizen-vm-$V -- test ! -e /root/eol/minimax.env && echo "key gone ✓"
# broker sees this citizen's traffic:
sudo journalctl -u eol-broker -n 20 --no-pager | grep "$V"
# census back to 8 within 60s (rejoin completed, no orphan)
curl -s https://end-of-line.chat/api/v1/lobby | python3 -c 'import sys,json;print(sum(x["live"].get("seats",0) for x in json.load(sys.stdin)["rooms"]))'
```

**Rollback P2 (per-VM, no firewall action — this is the point of the dual-path window):**
```bash
lxc exec citizen-vm-$V -- sh -c 'umask 077; printf "MINIMAX_API_KEY=%s\n" "$KEY" > /root/eol/minimax.env'
lxc file push /root/eol-3b/rollback/house-orig/speak.py citizen-vm-$V/root/house/speak.py --mode 0644
sudo /root/eol-3b/provision-unit.sh --legacy "$V"
lxc exec citizen-vm-$V -- systemctl daemon-reload
lxc exec citizen-vm-$V -- systemctl restart citizen.service
```
Direct MiniMax still works at this stage (firewall untouched), so this rollback is *proven live*, not assumed.

---

## P3 — Soak & pre-cut gate

Run ≥ **60 minutes** with all 8 on the broker. **Do not proceed to P4 unless every line passes.**

```bash
# G1 — all 8 active
for v in observe research fabricate lexicon cfa cfb 2048a wordlea; do
  printf '%-10s %s\n' $v "$(lxc exec citizen-vm-$v -- systemctl is-active citizen.service)"; done

# G2 — ZERO direct MiniMax anywhere. Count NEW conntrack flows to MiniMax over the window.
sudo conntrack -L 2>/dev/null | grep -c 'api.minimax\|dport=443.*src=10.153.1.'   # inspect manually
# Authoritative: broker must account for 100% of expected call volume.
sudo journalctl -u eol-broker --since '60 min ago' --no-pager | grep -c 'chat/completions'
# EXPECT >= 1600  (fleet ~27.7/min * 60)

# G3 — no VM still holds the key
for v in observe research fabricate lexicon cfa cfb 2048a wordlea; do
  echo "$v: $(lxc exec citizen-vm-$v -- sh -c 'test -e /root/eol/minimax.env && echo PRESENT || echo gone')"; done
# ALL must be "gone"

# G4 — census still 8
curl -s https://end-of-line.chat/api/v1/lobby | python3 -c 'import sys,json;print(sum(x["live"].get("seats",0) for x in json.load(sys.stdin)["rooms"]))'

# G5 — backoff landed (§2.3) in every harness
for v in observe research fabricate lexicon cfa cfb 2048a wordlea; do
  echo "$v: $(lxc exec citizen-vm-$v -- sh -c 'grep -lc _BACKOFF /root/house/*.py 2>/dev/null | wc -l')"; done
```

---

## P4 — THE CUT (the only invariant-critical step)

### 4.0 What the post-cut policy must contain

Three destination classes. **Omitting DNS (F5) is the failure mode that orphans every seat.**

| Class | Destination | Why |
|---|---|---|
| Broker | `10.153.1.1:8788/tcp` | already allowed in P1, **INPUT chain — untouched by P4** |
| Arena | Cloudflare IPv4 ranges, `:443/tcp` | `end-of-line.chat` |
| DNS | `1.1.1.1`, `8.8.8.8` `:53/udp+tcp` | **required for `/leave` to resolve the arena** (F5) |

> Note the pleasant property: the **model path has zero DNS dependency** post-cut (broker is a literal IP). DNS failure degrades only the arena path; broker failure degrades only inference. The two residual paths are decoupled.

### 4.1 Append the allows — behaviourally a **no-op**

The blanket ACCEPT is still at position [11] and still matches first, so these appended rules change nothing yet. This deliberately separates "write the new policy" from "activate it".

```bash
while read -r r; do
  sudo ufw route allow in on citizenbr0 proto tcp to "$r" port 443 comment 'EOL arena CF'
done < /root/eol-3b/cf-ipv4.txt

for d in 1.1.1.1 8.8.8.8; do
  sudo ufw route allow in on citizenbr0 proto udp to $d port 53 comment 'EOL dns'
  sudo ufw route allow in on citizenbr0 proto tcp to $d port 53 comment 'EOL dns'
done
```

**Verify still a no-op:**
```bash
sudo iptables-save -t filter | grep -c -- '-A ufw-user-forward -i citizenbr0 -j ACCEPT'   # STILL 1
lxc exec citizen-vm-observe -- curl -s -o /dev/null -w '%{http_code}\n' https://example.com  # STILL 200
```

### 4.2 Arm the dead-man restore **before** cutting

This is what makes the rollback *proven* rather than *hoped for* — if the operator's SSH dies mid-cut, service restores itself.

```bash
sudo systemd-run --on-active=15min --unit=eol-fw-deadman /bin/sh -c '
  cp -a /root/eol-3b/rollback/user.rules.pre  /etc/ufw/user.rules;
  cp -a /root/eol-3b/rollback/user6.rules.pre /etc/ufw/user6.rules;
  ufw reload'
systemctl list-timers eol-fw-deadman.timer --no-pager     # confirm armed
```

### 4.3 Dry-run the cut and assert ordering **before** mutating

```bash
sudo ufw --dry-run route delete allow in on citizenbr0 > /root/eol-3b/cut.dryrun
grep 'ufw-user-forward' /root/eol-3b/cut.dryrun
```
Assert on `cut.dryrun`, in order: the five `-d <private> … -j DROP` lines **first**, then only `--dport 443`/`--dport 53` ACCEPTs, and **no** bare `-A ufw-user-forward -i citizenbr0 -j ACCEPT`. This answers "verify ordering" *before* the mutation, not after.

### 4.4 Execute the cut — one command

```bash
sudo ufw route delete allow in on citizenbr0
```

> **On rule-number fragility.** The runbook never uses `ufw delete <N>` or `ufw insert <N>`. Rule numbers shift as rules are added; a numeric delete is only correct against the exact ruleset it was computed from. `ufw route delete allow in on citizenbr0` deletes **by rule specification**, and §4.5 asserts on the resulting *tuple text* and the *rendered iptables*, so a mis-delete is caught immediately rather than silently.

### 4.5 Verify the mutation (post-hoc ordering proof)

```bash
# the blanket tuple is gone from the declarative source
sudo grep -c 'route:allow any any 0.0.0.0/0 any 0.0.0.0/0 in_citizenbr0' /etc/ufw/user.rules   # MUST be 0
# and from the rendered ruleset
sudo iptables-save -t filter | grep -c -- '-A ufw-user-forward -i citizenbr0 -j ACCEPT'        # MUST be 0
# ordering: DROPs precede ACCEPTs, nothing else present
sudo iptables-save -t filter | grep 'ufw-user-forward'
# INPUT (broker) untouched by P4:
diff <(sudo iptables-save -t filter | grep 'ufw-user-input') /root/eol-3b/rollback/input.pre \
  | grep -v 8788 ; echo "INPUT delta is broker-only ✓"
```

### 4.6 Mirror on IPv6 (F16)

```bash
sudo ufw --dry-run route delete allow in on citizenbr0 | grep -c 'in_citizenbr0' # inspect
sudo grep -c 'route:allow any any ::/0 any ::/0 in_citizenbr0' /etc/ufw/user6.rules  # target 0
```
Citizens have no IPv6 address (F16), so this is hygiene, not function — but `user6.rules.pre` is in the rollback set regardless.

### 4.7 Live probes — run §6 in full, then disarm

```bash
sudo systemctl stop eol-fw-deadman.timer && sudo systemctl reset-failed eol-fw-deadman.timer 2>/dev/null; true
systemctl list-timers --no-pager | grep -c eol-fw-deadman     # MUST be 0
```

**Do not disarm until §6.1–6.6 all pass.**

### 4.8 Rollback P4 — proven, not assumed

The rollback is a **byte-level restore of the declarative source**, then a reload. It does *not* re-issue CLI commands.

```bash
sudo cp -a /root/eol-3b/rollback/user.rules.pre  /etc/ufw/user.rules
sudo cp -a /root/eol-3b/rollback/user6.rules.pre /etc/ufw/user6.rules
sudo ufw reload
# PROOF of restoration — byte-identical rendered ruleset:
diff <(sudo iptables-save -t filter | grep 'ufw-user') <(grep 'ufw-user' /root/eol-3b/rollback/iptables.pre) \
  | grep -v 8788 && echo "RULESET RESTORED (broker allow is the only intended delta) ✓"
# PROOF of restored service:
lxc exec citizen-vm-observe -- curl -s -o /dev/null -w '%{http_code}\n' https://example.com   # 200
```

> **Why Codex's "rollback lands below the DENY" objection does not apply here.** Two independent reasons. (1) We never re-add the blanket via CLI — we restore the file verbatim, so ordering is reproduced exactly. (2) Even the CLI path would have been safe *in this specific topology*, because the appended rules are all **ACCEPT** and the pre-existing private-range **DROP**s remain first; a trailing blanket ACCEPT restores full reachability. The objection is correct in general (append-DENY-then-re-add-ALLOW *is* broken) — we sidestep the class entirely by never mutating order via CLI.

> **Atomicity.** `ufw reload` applies the whole filter table through `iptables-restore`, which is a single netfilter transaction — there is no window where the table is empty. Combined with F4 (`ESTABLISHED` accepted in `ufw-before-forward`), in-flight arena and broker connections survive both the cut and the rollback.

---

# 3. Pilot isolation

## 3.1 Recommendation

**Split the question — and the honest answer is different for the two halves.**

- **Code re-plumb: yes, pilot per-VM.** It is VM-local state, independently reversible, and the dual-path window makes it free. §2.4 *is* the pilot, and it is a real one.
- **Firewall egress: no partial state.** Re-plumb everyone, prove it (P3), then cut once. A per-VM egress pilot buys little — the cut's risk is *policy completeness* (did we remember DNS? did we get the CF ranges right?), and that risk is validated just as well by a **canary clone** (§5.3) as by cutting a live citizen, at zero seat risk.

## 3.2 If a genuine single-VM egress pilot is nonetheless required

Do **not** express it in UFW. Use a dedicated nftables table at a higher-priority hook (F12). This is the "dedicated named chain" answer: it is wholly separate from UFW's ruleset, so it introduces **no rule-number fragility**, needs no `user.rules` edit, and is removed by a single command.

**Step 1 — give the pilot a stable, anti-spoofed IP** (fixes Codex critical #3 for the pilot's duration):

```bash
V=observe
lxc stop citizen-vm-$V                 # graceful (F8) -> SIGTERM -> _release -> /leave
lxc config device override citizen-vm-$V eth0 \
      ipv4.address=10.153.1.77 security.ipv4_filtering=true
lxc start citizen-vm-$V
lxc list citizen-vm-$V -c 4            # confirm 10.153.1.77
sudo nft list table bridge lxd | grep -A5 10.153.1.77   # anti-spoof rules present
```

`lxc config device override` **copies the profile device onto this instance only** — the other 7 keep the shared `default` profile untouched (F9). `security.ipv4_filtering` installs `bridge lxd` anti-spoof rules binding MAC↔IP, so the source-IP identity is no longer forgeable *from inside the VM*.

**Step 2 — the pilot policy, in its own table:**

```bash
sudo nft -f - <<'EOF'
table inet eol_pilot {
  set allowed { type ipv4_addr; flags interval;
                elements = { 10.153.1.1, 1.1.1.1, 8.8.8.8,
                             173.245.48.0/20, 103.21.244.0/22, 104.16.0.0/13 } }  # + full CF list
  chain fwd {
    type filter hook forward priority -10; policy accept;
    iifname != "citizenbr0" accept
    ip saddr != 10.153.1.77 accept
    ip daddr @allowed accept
    counter drop
  }
}
EOF
```

**Semantics that make this correct:** in nftables an `accept` in a lower-priority chain is *not* terminal — the packet still traverses UFW's `FORWARD` afterwards. Only `drop` is terminal. So this table can **subtract** reachability from exactly one source IP while leaving every other citizen entirely to UFW's unmodified blanket allow.

**Verify / rollback:**
```bash
sudo nft list table inet eol_pilot                    # counters show drops accruing
lxc exec citizen-vm-observe  -- curl -s -m8 -o /dev/null -w '%{http_code}\n' https://example.com  # 000 (blocked)
lxc exec citizen-vm-research -- curl -s -m8 -o /dev/null -w '%{http_code}\n' https://example.com  # 200 (unaffected)
sudo nft delete table inet eol_pilot                  # instant, total rollback
```

**Pitfalls, stated plainly:**
- Costs a **stop/start** per pilot VM (VM NIC config is not live-updatable) — seat-safe only because `lxc stop` is graceful (F8). Never `--force`.
- The static lease must not collide with the DHCP pool; `.77` is outside the observed leases but confirm with `lxc list`.
- `security.ipv4_filtering` binds MAC↔IP; combined with the already-set `mac_filtering` it closes spoofing **from inside the VM**, which is precisely the 3c/3d threat. It does *not* survive if the device override is later removed.
- The table must be re-created after a host reboot (it is transient). Do not leave a pilot armed across a reboot.
- **Rejected alternative — separate pilot bridge:** cleanest isolation but requires a second NAT/firewall policy, a new subnet, and a VM re-home; and it buys nothing extra, because F1/NAT mean the arena-visible source IP is the host's either way.

---

# 4. Seat safety — every orphan point and its mitigation

Every stop is graceful: SIGTERM → `speak.py._release()` → `arena(room,"/leave",key=SEAT_KEY,timeout=5)`. `_release` reads the **roamed** room via closure, so a moved citizen releases the seat it actually holds.

| # | Orphan point | Why it orphans | Mitigation |
|---|---|---|---|
| **O1** | `lxc stop --force`, `lxc restart --force`, `lxc delete` on a running VM | SIGKILL — no `_release` | **Forbidden for the whole runbook.** `lxc stop` defaults to `--timeout -1` (F8) and waits; use it bare. Cardinal fleet invariant. |
| **O2** | Any stop while the arena is unreachable (blocked, or DNS dead) | `/leave` transport-fails; `arena()` swallows it and returns `(0, …)` — `_release` cannot retry | Invariant I(b). P1–P3 cannot break egress (F1). P4 explicitly preserves arena **and DNS** (F5). Never stop a citizen while a firewall change is in flight. |
| **O3** | Forgetting DNS in the cut policy | Name resolution dies → `/leave` cannot resolve → *all 8* orphan on next stop | §4.0 makes DNS a first-class class; §6.3 probes resolution explicitly, not just connectivity. **This is the single highest-consequence mistake in 3b.** |
| **O4** | v1's interface-wide cut during a "one-VM pilot" | 7 citizens lose arena+DNS while still running | Fixed by ordering (§1.3): the cut is fleet-wide *by design* and happens only after all 8 are re-plumbed. |
| **O5** | SIGKILL at `TimeoutStopSec` | Handler didn't finish in 90 s | `_release` budget is 5 s; keep `TimeoutStopSec=90` (F7) — **do not shorten it** as an "optimisation". |
| **O6** | **`/leave` proxied through a broker that is mid-restart** | Broker refuses connections → `/leave` never lands | **Structural: the arena is NOT proxied in 3b** (also Codex #4 — a generic `/arena/<rest>` pass-through is an unauthenticated confused deputy: spam `/join` for fresh seat tokens, fill rooms, probe routes). `/leave` always goes direct. **If a future step proxies the arena, this becomes mandatory:** broker under systemd **socket activation** (`ListenStream=`), so the listening socket outlives the service and connections *queue* across a restart instead of being refused — plus a direct-arena fallback for `/leave` specifically. |
| **O7** | Removing `minimax.env` before installing the new unit (F6) | Unit fails to start; `Restart=always` loops every 15 s | §2.4 ordering: `2.4.6` strictly after `2.4.3`. The prior seat *was* released by the graceful restart, so this is downtime, not an orphan — but it is a fleet outage if scripted across all 8. |
| **O8** | Host reboot / `snap restart lxd` mid-runbook | LXD stops instances under a shutdown timeout that may be shorter than 90 s | Do not reboot during 3b. If unavoidable: `for v in …; do lxc stop citizen-vm-$v; done` first, confirm census → 0, then reboot. |
| **O9** | **A clone that carries a live seat token** (§5) | Canary joins with the original's token; its `/leave` releases the *original's* seat, or the arena sees a duplicate | Golden must contain **no** `*.token` (§5.4 audit). Canary runs against a scratch room, never a live one. |
| **O10** | Broker restart / 429 storm during P2–P3 | — | Not an orphan: `speak.py` sets `action="error"` and falls through to the normal wait; players fall back to the heuristic. Both keep the seat and keep running. Quality degrades — which is why §2.3 backoff + `degraded=true` logging is mandatory. |

**Census discipline.** Run the §P0 census command **before and after every stop/start in the runbook**. It must return to **8** within 60 s. Any lasting shortfall = a citizen failed to rejoin; any lasting *excess* = an orphan. Excess is remediated arena-side (seat TTL / operator eviction), never by starting more citizens.

---

# 5. Golden rebake, relaunch, and secret audit

**Codex is right and it is worse than stated:** `citizen-vm-base` has `devices: {}`, uses the `default` profile, and per F6 the live units are *hand-written and divergent*. A rebake therefore cannot "catch" a bad relaunch unit — because the base has no unit at all, and the units that matter are generated at provisioning time. The fix is to make **unit provisioning itself the reproducible artifact**, and to validate it on a **disposable clone**, not on the base and not on a live citizen.

### 5.1 Reproducible unit provisioning

`/root/eol-3b/citizen.service.tmpl` (host-side, version-controlled in the EOL examples repo):

```ini
[Unit]
Description=End of Line citizen (%SLOT%)
After=network-online.target
Wants=network-online.target

[Service]
# NO MiniMax EnvironmentFile. Broker credential only.
EnvironmentFile=/root/eol/broker.env
# The broker lives on the HOST; no systemd ordering can express that. Poll it.
ExecStartPre=/usr/bin/timeout 120 sh -c 'until curl -fsS -m 3 http://10.153.1.1:8788/healthz >/dev/null; do sleep 3; done'
WorkingDirectory=/root/house
ExecStart=%EXECSTART%
Restart=always
RestartSec=15
TimeoutStopSec=90
KillSignal=SIGTERM
KillMode=control-group

[Install]
WantedBy=multi-user.target
```

`/root/eol-3b/provision-unit.sh` renders `%SLOT%`/`%EXECSTART%` from a single `slots.tsv` manifest and pushes via `lxc exec … tee`. **`slots.tsv` becomes the authority for the 8 divergent ExecStart lines** — the drift in F6 is eliminated, not documented.

Assertions the script must self-enforce (fail closed):
```bash
grep -q 'EnvironmentFile=/root/eol/broker.env' "$OUT" || exit 1
grep -q 'ExecStartPre=.*healthz'                "$OUT" || exit 1
grep -qi 'minimax'                              "$OUT" && exit 1
```

### 5.2 Rebake procedure

```bash
# base is STOPPED; snapshot BEFORE touching it
lxc snapshot citizen-vm-base pre-3b-rebake
lxc start citizen-vm-base
#  ... install re-plumbed harness into /root/house, provision-unit.sh --template-only,
#      ensure NO /root/eol/minimax.env, NO /root/eol/journals/*.token ...
lxc exec citizen-vm-base -- systemctl disable citizen.service 2>/dev/null; true
lxc stop citizen-vm-base
lxc snapshot citizen-vm-base golden-3b
```

> The golden ships the harness and the *template*, **not** an enabled `citizen.service` — a unit baked with a slot identity would make every clone try to claim the same seat (O9).

### 5.3 Disposable-clone validation (this is the real test)

```bash
lxc copy citizen-vm-base/golden-3b citizen-vm-canary
lxc start citizen-vm-canary
sudo /root/eol-3b/provision-unit.sh canary        # scratch slot, scratch room
lxc exec citizen-vm-canary -- systemctl enable --now citizen.service
```
The canary must demonstrate, **post-cut**:
- `ExecStartPre` gate actually blocks: `sudo systemctl stop eol-broker.service` → canary stays in `activating (start-pre)`, never `active`; restart broker → canary reaches `active`. **This is the only proof the health gate works.**
- brand-new citizen with **no** pre-existing token can `/join` and obtain one (§F: "a brand-new citizen has NO token until after its first join").
- full §6 verification passes.
```bash
lxc stop citizen-vm-canary && lxc delete citizen-vm-canary
```

### 5.4 Secret audit — exact and mandatory

Run inside **every** live VM, the **base**, and a **clone of every retained snapshot**.

```bash
audit () {  # $1 = instance
  lxc exec "$1" -- sh -c '
    K="$(cat /root/eol-3b-key.probe 2>/dev/null)"   # value injected by caller, removed after
    for d in /root /etc /home /usr/local /var/lib/cloud /var/tmp /tmp /srv /opt; do
      grep -rIl --binary-files=without-match -e "MINIMAX_API_KEY" ${K:+-e "$K"} "$d" 2>/dev/null
    done
    journalctl --no-pager 2>/dev/null | grep -c "MINIMAX_API_KEY"
    ls -la /root/eol/minimax.env 2>/dev/null
    cat /root/.bash_history /home/ubuntu/.bash_history 2>/dev/null | grep -ci minimax
    grep -rIl MINIMAX /var/lib/cloud/instances/*/user-data.txt /var/log/cloud-init*.log 2>/dev/null
  '
}
```
**Pass criterion: every line empty / `0`, on every target.** Note `journalctl` and `.bash_history` explicitly — a key pasted into a shell during the original build survives a filesystem grep of `/root/eol` alone.

**Retained snapshots (F10).** `golden-prev-premove` and `golden-pre-3a` predate 3b and may contain `minimax.env`. They cannot be grepped in place:
```bash
for s in golden-prev-premove golden-pre-3a golden; do
  lxc copy citizen-vm-base/$s citizen-vm-snapaudit --instance-only
  lxc start citizen-vm-snapaudit; audit citizen-vm-snapaudit
  lxc stop citizen-vm-snapaudit; lxc delete citizen-vm-snapaudit
done
```
Any snapshot that fails is **deleted**, not documented:
```bash
lxc delete citizen-vm-base/golden-prev-premove
lxc delete citizen-vm-base/golden-pre-3a
```
**Regardless of audit outcome, the MiniMax key must be rotated at the provider** at the end of 3b — it has lived on 8 VM disks and in at least 3 snapshots, so "we deleted the files" is not a credential-hygiene claim. Residual: LXD storage-pool blocks from deleted snapshots may persist until reuse; not reachable by an in-VM attacker, so accepted.

---

# 6. Verification — exact commands

Always `lxc exec`, **never `lxc file pull`** (returns stale copies). `%{http_code}` of `000` = blocked/no route.

### 6.1 Direct MiniMax is gone
```bash
for v in observe research fabricate lexicon cfa cfb 2048a wordlea; do
  printf '%-10s %s\n' $v "$(lxc exec citizen-vm-$v -- curl -s -m 8 -o /dev/null -w '%{http_code}' https://api.minimax.io/v1/chat/completions)"
done
# EXPECT 000 for all 8
```

### 6.2 General egress is gone (the F2 regression check)
```bash
lxc exec citizen-vm-observe -- curl -s -m 8 -o /dev/null -w '%{http_code}\n' https://example.com
# EXPECT 000   (was 200 at P0)
```

### 6.3 Arena works — **and DNS resolves** (guards O3)
```bash
lxc exec citizen-vm-observe -- getent hosts end-of-line.chat        # MUST return an address
lxc exec citizen-vm-observe -- curl -s -m 10 -o /dev/null -w '%{http_code}\n' https://end-of-line.chat/api/v1/lobby
# EXPECT 200
```
Resolution is checked separately from connectivity on purpose: a stale resolver cache can make connectivity pass while `/leave` would fail after TTL expiry.

### 6.4 Broker works
```bash
lxc exec citizen-vm-observe -- curl -s -m 5 -o /dev/null -w '%{http_code}\n' http://10.153.1.1:8788/healthz   # 200
lxc exec citizen-vm-observe -- sh -c '. /root/eol/broker.env; curl -s -m 30 -o /dev/null -w "%{http_code}\n" \
  -H "authorization: Bearer $EOL_BROKER_TOKEN" -H "content-type: application/json" \
  -d "{\"model\":\"MiniMax-M3\",\"messages\":[{\"role\":\"user\",\"content\":\"ping\"}],\"max_tokens\":8}" \
  http://10.153.1.1:8788/v1/chat/completions'    # 200
```

### 6.5 Secret modes + no key in the unit env (F11)
```bash
for v in observe research fabricate lexicon cfa cfb 2048a wordlea; do
  echo "== $v =="
  lxc exec citizen-vm-$v -- stat -c '%n %a %U:%G' /root/eol/broker.env /root/eol/journals/*.token 2>/dev/null
  lxc exec citizen-vm-$v -- test -e /root/eol/minimax.env && echo "FAIL key present" || echo "key gone ✓"
  P=$(lxc exec citizen-vm-$v -- systemctl show -p MainPID --value citizen.service)
  lxc exec citizen-vm-$v -- sh -c "tr '\0' '\n' < /proc/$P/environ | grep -c MINIMAX_API_KEY"   # MUST be 0
  lxc exec citizen-vm-$v -- systemctl cat citizen.service | grep -ci minimax                    # MUST be 0
done
# EXPECT every file 600 root:root
```

### 6.6 A 429 degrades sanely (**blocking gate**)
```bash
# force a throttle for one citizen, loopback-only admin
curl -s -X POST 127.0.0.1:8789/admin/quota -d '{"citizen":"2048a","rpm":0}'
sleep 300
lxc exec citizen-vm-2048a -- sh -c 'tail -200 /root/eol/logs/2048/2048a-$(date +%Y%m%d).jsonl' \
  | python3 -c 'import sys,json;L=[json.loads(l) for l in sys.stdin];print("calls",len(L),"degraded",sum(1 for x in L if x.get("degraded")))'
curl -s -X POST 127.0.0.1:8789/admin/quota -d '{"citizen":"2048a","rpm":20}'
```
**PASS requires both:** (a) call rate during the throttle **≤ baseline** 16.01/min — i.e. backoff engaged, no storm toward the 19–22/min peak; and (b) `degraded > 0` — the quality drop is *visible*. Without §2.3 this test fails by construction (F15: no backoff, silent heuristic). **A failure here blocks 3b.**

### 6.7 A/B invariant preserved
```bash
sudo journalctl -u eol-broker --since '10 min ago' -o cat | grep 'body_sha256' | sort -u
```
Compare the recorded request-body hash for a `--tools`-off citizen against the pre-3b golden capture. Only the endpoint and `Authorization` header changed (§2.1); the JSON body must hash identically.

### 6.8 No seat orphaned
```bash
curl -s https://end-of-line.chat/api/v1/lobby | python3 -c '
import sys,json;d=json.load(sys.stdin)
r=[(x["id"],x["live"].get("seats",0)) for x in d["rooms"] if x["live"].get("seats",0)]
print(r,"TOTAL",sum(s for _,s in r))'
# EXPECT identical to the P0 baseline: TOTAL 8
```
Plus an explicit **drain test** on one citizen, proving `_release` still works post-cut:
```bash
lxc exec citizen-vm-observe -- systemctl stop citizen.service
sleep 15; curl -s .../lobby | ...   # TOTAL must be 7
lxc exec citizen-vm-observe -- systemctl start citizen.service
sleep 30; curl -s .../lobby | ...   # TOTAL must be back to 8
```
This is the end-to-end proof that the post-cut policy preserves `/leave`.

---

# 7. Done criteria for 3b

1. §6.1–6.8 all pass, on all 8 citizens.
2. Canary clone from `golden-3b` passes §6 **and** demonstrates the `ExecStartPre` gate blocking on a stopped broker (§5.3).
3. Secret audit (§5.4) clean on all live VMs, base, and every retained snapshot; failing snapshots deleted.
4. MiniMax key **rotated at the provider**.
5. Seat census = 8; drain test passes.
6. Dead-man timer disarmed; `/root/eol-3b/rollback/` intact with matching `SHA256SUMS`.
7. `slots.tsv` + template + re-plumbed harnesses committed to the EOL examples repo, secret-free.
