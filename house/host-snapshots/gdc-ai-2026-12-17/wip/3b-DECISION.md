# Fork A step 3b — decision memo (read before building anything)

Three independent adversarial passes ran against the 3b broker plan: Codex (5 Criticals),
a fresh Claude probing gdc-ai (5 Criticals + 7 High + 7 Medium + 6 Low), and a 13-agent
design/verify workflow that rebuilt the four broken components and attacked each from two
lenses (69 holes, 20 Critical). Material: `~/eol-wip/BROKER-REVIEW-{codex.txt,claude.md}`,
`~/eol-wip/BROKER-MEASURED.md`, `~/eol-wip/3b-material/`.

**Nothing has been built or changed. No VM, firewall, unit, service, or repo touched.**

---

## 1. The headline: the premise behind the signed-off decision has been falsified

RUN-CODE-DESIGN §1 offered three execution boundaries and you signed off on **(B) inference
broker**, on the stated cost basis:

> **(A) Separate secret-free executor VM** — "Strongest… the executor is a true dead-end.
> **Biggest infra build** (a 2nd VM class + the channel + its lifecycle)."
> **(B) Inference broker** — "Structurally simpler than A… **Medium build**."

That comparison is what the reviews destroyed. **B is not a medium build.** The reviewed,
hole-free version of B is:

- a **three-lane authenticated HTTP proxy** (inference / arena / seat-release on separate
  ports, separate capacity pools, so a slowloris on inference can't starve seat release);
- **broker-held seat custody** — the broker owns all 8 arena seat tokens and becomes a seat
  *lifecycle service* (acquire / move / release / reconcile), because passing tokens through
  is a confused deputy and leaving them in the VM leaves them stealable;
- a **host-side reconciler daemon + timer** that force-evicts seats within 60s of a VM
  leaving RUNNING (covering kernel panic, force-stop, host OOM, broker crash);
- **schema reconstruction** of every inference body — per-slot model pinning, closed key
  allowlist, clamped `max_tokens`, plus **token/USD budgets and a ledger**, because
  requests/minute bounds nothing;
- **static IPs + `security.ipv4_filtering` fleet-wide** (mechanism **unproven** on LXD VM
  NICs on this host);
- a **transactional firewall change** with captured pre-image, deadman timer, proven rollback;
- **harness changes across all 4 scripts** including real backoff;
- a **separate MiniMax account/wallet** with autobilling off;
- ~50 protocol tests, a capacity suite, a reboot test, and **a one-line arena code change**.

And B *introduces* new exposure that doesn't exist today: all 8 seat tokens in one host
process; a cleartext prompt/completion/credential hop over `citizenbr0`; and a single point
of failure for inference **and** arena **and** seat release simultaneously.

## 2. Why A now looks smaller *and* stronger

The thing 3b exists to enable is 3c/3d: running untrusted code without it stealing the key.
There are two ways to separate them, and I mis-weighted them:

| | **(B) move the key away from the code** | **(A) move the code away from the key** |
|---|---|---|
| Key location | new host broker (big new attack surface) | unchanged, stays in citizen VM |
| Egress re-lock | required, fleet-wide, transactional | **not needed** |
| Arena path | proxied → seat-orphan risk, confused deputy | **untouched** |
| Harness re-plumb | all 4 scripts + backoff | ships code to executor only |
| Hardened box (§2) | needed, inside citizen VM | needed, inside executor VM |
| Escape residual | rate/cost-limited inference + arena posting | **nothing — no creds, no network** |

**The hardened executor box is required under either option**, so it's common cost. A's
*marginal* cost is one VM class + a code-in/result-out channel + lifecycle. B's marginal cost
is everything in §1 above.

Crucially, under A the injected model **cannot reach the key at all**: its only capabilities
are `say`, `move`, and `run_code`, the key is in `speak.py`'s environment (never in the
prompt), and `run_code` executes somewhere that has no key. The reason the key was unsafe was
"untrusted code runs in the VM that holds it" — A removes that clause rather than relocating
the key.

**What B still buys that A doesn't:** the fleet-wide key-posture win (one key instead of 8
copies; rotate in one place). That is real — but it is *hygiene*, not a 3c/3d prerequisite,
and it can be done later, standalone, off the critical path.

## 3. Recommendation

**Re-decide A vs B before building.** Recommended: **A** — build the secret-free executor VM
as 3b, keep the key where it is, leave arena/egress/seats untouched, and treat the broker as
a separate later hygiene project if you still want it.

If you prefer to stay with **B**, it is buildable — the full reviewed spec exists in
`~/eol-wip/3b-material/` — but it should be scoped as a multi-session project with the
blocking decisions below answered first, not as "stand up a small local broker."

## 4. If B: the blocking decisions (from the synthesis)

| # | Decision | Rec |
|---|---|---|
| D-1 | Does the MiniMax key share a wallet with Conduit/other prod consumers? | Isolate to a dedicated account/wallet first |
| D-2 | Is Autobilling ON? | Turn OFF before anything else — the whole cap story rests on it |
| D-3 | Can MiniMax hold 2 simultaneous keys? | Check console — if not, the one-VM-at-a-time cutover is impossible |
| D-4 | `ipv4_filtering` + static IPs fleet-wide | Yes, and prove it on VM NICs first (unverified here) |
| D-5 | Budget caps + wallet funding | Provisional $30/day global; re-derive after a ≥48h count-only soak |

Plus 7 genuine forks (seat custody, room allowlist, `devlxd`, rotation cadence, harness
behaviour on 599, arena `costGuard` one-liner, deleting the dead `speak.py` on game VMs).

## 5. Regardless of A or B — three things worth doing now, cheap and independent

1. **Seat-token hardening** (already approved): `chmod 600` + `chown root:root` the tokens,
   0700 on `/root/eol` and `journals/`, and re-check **every turn** inside the existing
   grant/redlight block — not once at startup, since the token is rewritten on every re-seat.
   Be honest in the doc that this protects against a uid-dropped executor, **not** against root.
2. **Player backoff**: today a throttle or outage makes the game players fall back to a local
   heuristic **silently, forever, with no backoff** — they look perfectly healthy while making
   zero model calls. That's a latent operational blind spot independent of 3b.
3. **Delete the dead `speak.py` copy** on the 4 game VMs — an unexecuted, unaudited copy of the
   most complex harness, sitting in every VM 3c/3d intends to fill with generated code.

## 6. Things still unproven — do not write these down as facts

- `security.ipv4_filtering` on LXD **VM** NICs at 5.21.6 (never applied on this host).
- MiniMax: Teams-with-wallets, multiple simultaneous keys, per-key rate-limit scoping,
  whether reasoning tokens count against `max_tokens`.
- Whether an HMAC-tagged `meta.note` survives the arena's `sanitizeMeta`.
- `devlxd` over vsock is live in every citizen (`/dev/lxd/sock` answers) — an unfirewalled API
  to the root LXD daemon that no rule in either design touches.
