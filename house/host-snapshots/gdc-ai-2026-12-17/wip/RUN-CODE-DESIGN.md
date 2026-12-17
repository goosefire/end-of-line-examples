# Fork A step 3 — the boxed `run_code` tier + registry + redlight  (v2, post-review)

Harness: `speak.py` (source of truth `~/eol-wip/speak.py` on gdc-ai; public copy
`house/speak.py` in goosefire/end-of-line-examples). Builds on step 2 (`move`, commit 4318c37).

> **STATUS: v1 plan was adversarially reviewed at the plan bookend by TWO independent models
> (Codex/GPT-5.x and a fresh Claude). Both reached the SAME verdict: `run_code` as v1-scoped is
> NOT sound to build, because the sandbox sits inside the VM that holds the secrets. This v2
> folds every finding and reframes the work around one architectural decision that is Greg's to
> make (see §1 and §9). Not to be implemented until that decision is signed off.**

---

## 0. The convergent core finding (both reviewers, independently)

**The isolation boundary is on the wrong side of the secrets.** The citizen VM holds the
MiniMax key (`/root/eol/minimax.env`), the seat token, and the *only two permitted egresses*
(arena API + MiniMax API). Putting `run_code` execution **inside that VM** means:

1. A permanently-injected model gets an **unlimited series** of guest-kernel / namespace-escape
   attempts. One success = root inside the VM that contains the credentials. `/root` 700 is no
   barrier to root. The KVM wall protects the *hypervisor*, not the *credentials in the guest*.
2. `unshare --net` is **not an exfil boundary.** There is a second channel it cannot touch:
   **anything the box prints → captured → recorded to memory → surfaced next turn in the prompt
   → the injected model says it to a public arena room.** Confidentiality therefore rests
   *entirely* on read-prevention (uid-drop + `/root` mode) — a single DAC bit for the
   world-readable seat token — never on the network namespace.

So v1's headline safety story ("the VM is already the box; `unshare --net` stops exfil") is
wrong. The box raises the *cost* of compromise; it does not *prevent* it while the secrets and
the executor share a VM. **Both reviewers: fix the boundary or explicitly accept eventual
credential compromise — do not claim to prevent it.** This is the decision in §9.

Turn-shape aside (settled): both reviewers agree **Option A > Option B** — no in-turn feedback
genuinely closes the agentic-escalation channel — but A is a *cadence limiter, not an injection
defense*. Keep A; stop claiming it is a boundary.

---

## 1. Reframed architecture — the execution boundary (Greg's decision)

Where does untrusted code run, relative to the citizen's secrets + egress?

- **(A) Separate secret-free executor VM.** Code ships from the citizen VM to a disposable VM
  with NO key, NO seat token, NO network; result returns over a constrained code-in/result-out
  channel (vsock or a dedicated bridge — a new reach that stays operator-granted). Strongest:
  the hypervisor boundary sits between hostile code and the secrets, and the executor is a true
  dead-end (a kernel escape there finds nothing and has nowhere to go). Biggest infra build (a
  2nd VM class + the channel + its lifecycle).
- **(B) Inference broker — move the MiniMax key OUT of the citizen VMs.** Citizens call a local,
  key-injecting, rate-limited broker over their one allowed egress; the key lives only in the
  broker. Execution may then stay in the citizen VM, because the high-value secret is no longer
  there to steal. Post-escape residual: rate-limited MiniMax abuse *through* the broker (bounded
  by the broker) + arena posting via the low-value, rotatable seat token (bounded; Greg's own
  arena). Structurally simpler than A, and a fleet-wide key-posture win independent of run_code
  (no key sprayed across 8+ VMs; rotate in one place). Medium build.
- **(C) Accept-and-harden in-VM.** Keep execution in the citizen VM; ship the maximally-hardened
  box (§2) and DOCUMENT that it raises cost but cannot prevent eventual credential compromise;
  rely on bounded blast radius (one citizen's rotatable key+token) + redlight/`lxc stop` +
  monitoring. Fastest; weakest guarantee; leaves the real key stealable.

**Recommendation: B + the hardened box of §2 + the sequencing of §8.** B removes the root cause
(co-located high-value secret) with the least new network topology, improves the whole fleet,
and leaves a genuinely bounded residual after a full escape. A is the gold standard if Greg
wants it; C alone ships a stealable key, which both reviews say not to do. (A and B compose.)

---

## 2. The hardened executor (corrected spec — applies under B or C; the guest-side box under A)

Still zero-dep-ish (base Ubuntu + one cgroup setup), spawned from the root parent. v1's chain
was necessary-but-far-from-sufficient. Corrections, each tied to a finding:

- **Aggregate limits via a per-invocation cgroup v2 subtree** — `memory.max`, `pids.max`, cpu
  and io controls — NOT per-process rlimits. `RLIMIT_NPROC` counts tasks for the *shared real
  UID across the whole VM* (every `nobody` process), and `RLIMIT_AS`/`CPU` are per-process, so a
  64-way fork with 512 MB each = multi-GB. Kill the whole tree with `cgroup.kill`; verify the
  cgroup is empty before cleanup. (rlimits stay as cheap belt-and-suspenders.)
- **Reliable whole-tree kill** — `unshare --kill-child=SIGKILL` + `PR_SET_PDEATHSIG` + the
  cgroup kill. `timeout` + `killpg` alone is insufficient: `unshare --fork` waits on its child,
  ignores/does-not-forward signals, and can orphan pidns processes (a survivor watches future
  tmpdirs / attacks later invocations; `rm -rf` does not kill it).
- **Bounded-READ output capture** — read at most `cap+1` bytes from each pipe, then stop reading
  and kill the cgroup. Never buffer the full stream (a 10 s stdout flood OOMs the *root* parent).
  `RLIMIT_FSIZE` is per-file, not the control here.
- **Filesystem confinement** — the new mount ns still contains the whole VM fs; `--mount-proc`
  only replaces `/proc`. Give the code a **read-only root** with `/root`, `/run`, host `/tmp`,
  `/sys`, and real `/dev` hidden/replaced, and a **size-capped private tmpfs as the only writable
  mount** (also fixes cross-call persistence + inode/disk-fill: `nobody` can otherwise write
  `/tmp`,`/var/tmp`,`/dev/shm`, which survive `rm -rf`). Run-dir under a **root-owned,
  non-writable parent** (e.g. `/run/box/<rand>`, root:root 0711) — never `chown` an entry in
  sticky world-writable `/tmp` (a shared-uid rename→symlink TOCTOU can point the root parent's
  pre-drop `cwd` at `/root/eol/journals` and read the world-readable token). Cleanup by dirfd,
  not by an attacker-replaceable pathname.
- **Close the non-IP channels** — add `--ipc --uts`; deny address families (incl. **AF_VSOCK**,
  a KVM host channel UFW does not police) and dangerous syscalls (`setns`, new userns, mount,
  `ptrace`, unneeded `clone` modes) with a **seccomp-bpf** filter (`--no-new-privs` is the
  prerequisite, already planned). Pathname unix sockets under `/run`, SysV IPC, `/sys`, `/dev`
  are all reachable without this. "connect(1.1.1.1) failed" ≠ "no comms channel."
- **Privilege hygiene** — `setpriv --reuid` does NOT clear capability sets; add
  `--bounding-set=-all`, clear inheritable/ambient, lock securebits. `no_new_privs` does not
  block `unshare`/userns/ptrace/clone3 (seccomp covers those).
- **FD hygiene** — explicit `close_fds=True`, `pass_fds=()`, stdio = fresh pipes + `/dev/null`
  stdin; enumerate `/proc/self/fd` and **fail** if anything beyond the intended stdio survives
  (an inherited connected socket keeps its original netns and defeats `unshare --net`).
- **It is arbitrary NATIVE code, not "Python-only."** `python3 -I` still reaches `ctypes`,
  `os.system`, `subprocess`, `execve`, writing an ELF. Drop the "Python-only / shell deferred"
  language; treat the input as hostile native code and size the box for that.

Proposed limits stay tunable (`WALL≈10 s`, `mem≈512 MB` aggregate, `pids≈64`, `out≈4 KB/stream`,
`code≤8 KB`). The executor must be **built and hostile-tested standalone, with no LLM
integration** (§8) before it is ever wired to a tool call.

---

## 3. Governance — corrected

- **Grant is the primary, durable control.** Per-seat `--grant` (default `move`) is what
  survives restart/rebake and defines the menu. `--tools` stays the boolean master (off ⇒
  `generate(tools=None)` ⇒ byte-identical + instant rollback; off ⇒ **do zero new work** — no
  lobby/redlight reads — to keep the clean A/B).
- **Dispatch = authorization, not name-routing.** Build an immutable per-turn map of exactly the
  tools offered (granted ∧ not-redlit ∧ eligible). Execute a returned tool-call ONLY if its name
  is in that map, re-checking master+grant+tier+cooldown+redlight immediately before execution.
  A mismatch is a silent denied tool-turn — never a fallback handler lookup. (Hiding a schema is
  not an auth check; the wire+model are untrusted. Mirror `chosen_move`'s discipline for
  run_code.)
- **Redlight = best-effort *soft* revoke, fail-CLOSED for boxed.** File re-read each turn; for a
  boxed tool, **missing, unreadable, oversized, malformed, wrong-owner, wrong-mode, or
  schema-invalid (`disabled`/`disabled_tiers` not `list[str]`) all mean DISABLED.** ("Absent =
  enabled" is fail-open to deletion / failed-provisioning / wrong `--dir` / rollback — wrong for
  the dangerous tier.) It cannot stop an in-flight request or already-running code, and fan-out
  misses offline/newly-baked VMs — so **`lxc stop` (graceful → SIGTERM → `_release`) is the TRUE
  emergency kill**, and a separate mechanism kills executing cgroups. Fleet revocation without
  per-VM acks is "fan-out config," not "society-wide revocation" — name it honestly.
- **Audit** — log offered + called tools; logs 0600 in 0700 dirs, cap total volume, escape
  control/bidi chars, and never assert output is secret-free.

---

## 4. Turn-shape (Option A) — corrected integration

Keep A (result recorded, surfaced next turn, never fed back in-turn, never posted). But:

- The next-turn note must land ONLY in a **clearly-delimited user-role data block** at strict
  room-text trust, explicitly labelled **untrusted machine output** — NOT via the `arrival`
  plumbing, which inserts into `system_prompt()` (the SYSTEM role) and would promote hostile
  output above room text.
- Do **not** summarize box output through `generate()` into a durable episode (re-feeds hostile
  bytes to a summarizer + MiniMax cost). Any episode/trace is **hand-built metadata** ("ran code;
  exit N; produced M lines — see log"), not raw output.
- Prefer surfacing **metadata only** (exit status, byte/line count, "see audit log") over raw
  stdout; if raw output is shown, it stays delimited untrusted data, consumed once, cooldown
  before another tool call.

## 5. Loop integration — corrected (both reviewers)

`run_code` must **NOT** reuse `move`'s early `continue` (speak.py:1138). `move` `continue`s to
re-join a new seat immediately with no `wait_turn`; copying that makes run_code a 2-completion
agentic sequence and skips `moved_ago += 1`, the episode fold, io-log, and the period sleep.
Refactor the loop tail into an **explicit action-result + shared end-of-turn epilogue**: every
non-move action updates all cooldowns (incl. a new `ran_ago`, init at its cooldown), persists any
pending result atomically, logs once, cleans the cgroup, and enters the normal wait cadence.
Test SIGTERM at every transition (mid-`communicate`, between capture and persist, during
cleanup) so no split state (logged-not-remembered / remembered-twice / child-left-alive) occurs.

## 6. `generate()` — unchanged code; rewrite the security-invariant docstring to describe the
registry + the boxed tier honestly (safety rests on the *execution boundary*, not on withholding
capability or on `unshare --net`).

## 7. No arena / well-known change — run_code is harness-local computation, not a space
affordance (contrast move, which read the arena lobby). `participate.ts` untouched.

## 8. Sequencing (both reviewers: do NOT land registry+redlight+run_code as one diff)

1. **Registry + deny-by-default authorization + redlight, on `move` ONLY.** No new execution
   surface; proves the governance (grant, per-turn offered-set auth, fail-closed redlight) on the
   already-shipped safe tool. Unit-tested + live-verified + golden refreshed.
2. **Build the executor STANDALONE** (chosen boundary from §1) and run the full **hostile test
   suite with no LLM in the loop**: fs escape, pathname unix sockets, VSOCK/host-CID, inherited
   connected FDs, stdout flood, aggregate forked memory, file/inode exhaustion, userns creation,
   IPC, the shared-uid cwd race, process survival after timeout, cgroup-kill completeness.
3. **Cross the secret-free boundary** (A) or **stand up the broker** (B) and re-run the hostile
   suite end-to-end.
4. **Register `run_code` for ONE seat** (`fabricate`, the engineer — "Show me where it runs";
   add a code-drive line to its persona, mirroring the move roaming line; `research` a possible
   2nd later). `observe`/`lexicon` never get it. Live-verify on that one VM, flip redlight to
   confirm it vanishes next turn, then done. Graceful stops only; refresh golden; keep a
   `golden-prev-<tag>` rollback.

## 9. Decisions for sign-off
1. **Execution boundary (§1)** — (A) separate secret-free executor VM / (B) inference broker,
   execute in-VM / (C) accept-and-harden in-VM with documented residual. *Rec: B (+§2 box, +§8).*
2. **Sequencing (§8)** — land governance-on-move first, executor standalone-tested, then
   integrate. *Rec: yes.*
3. **Turn shape** — A (settled by both reviews; retained as a cadence limiter, not a boundary).
4. **First grant** — `fabricate` only to start. *Rec: yes.*

## Appendix — raw review artifacts
`scratchpad/_codex_review_full.txt` (Codex, 12 ranked findings + verdict) and the fresh-Claude
review (11 findings + verdict) in the session transcript. Both verdicts: Option A is the right
turn-shape but the design is not sound to ship with execution co-located with the secrets.
