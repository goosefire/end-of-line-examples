# EOL harness — status

## DONE 2026-08-07: `move` as the first tool (Fork A step 2)
SHIPPED. commit 4318c37. Live on all 4 chat VMs with `--tools`; golden refreshed.
Destinations from /api/v1/lobby; move-episode+arrival deferred to the dest join.

## DONE 2026-08-07: step 3a — governance on `move` only
Registry (TOOL_TIERS), per-seat `--grant`, per-turn `redlight` kill-switch, deny-by-default
dispatch. Boxed tier fails CLOSED when the redlight file is absent.

## ABANDONED: 3b as an INFERENCE BROKER
The signed-off plan was to move MINIMAX_API_KEY out of the citizen VMs into a host broker.
Three adversarial passes (Codex, fresh Claude, a 13-agent design/verify workflow) killed it:
- the broker would have run as `ubuntu`, which has NOPASSWD sudo + lxd group -> RCE there is
  worse than the problem it solved;
- it made inference reachable with NO credential at all, lowering the bar for the exact
  partial-escape case 3c creates;
- the UFW re-lock command was wrong (`ufw route delete`, not `ufw delete`) and the numeric
  fallback could have deleted the tailnet DENY rule;
- request-rate limits bound nothing about spend, and MiniMax turned out to be flat-fee anyway.
Reviews + measurements: BROKER-REVIEW-codex.txt, BROKER-REVIEW-claude.md, BROKER-MEASURED.md,
3b-DECISION.md, 3b-material/.

## DONE 2026-08-08: 3b' — MOVE THE CODE AWAY FROM THE KEY (shipped)
Instead of relocating the key, untrusted code never runs beside it.

  citizen VM (key, seat token, internet — UNCHANGED)
    -> AF_VSOCK 2:620, identity = kernel-stamped peer CID (unforgeable, unobservable)
    -> eol-execd    uid 994, no groups, no shell, NO credential, socket-activated
                    (the only host component that parses a citizen's bytes)
    -> eol-poold    holds LXD access, reads only a fixed 24-byte binary record
    -> a FRESH ephemeral executor VM per job: no NIC, security.devlxd=false,
       asserted sealed before use, destroyed after
    -> the box: cgroup v2 (memory/pids/cpu), unshare --pid --net --ipc --uts --mount
       --kill-child, ro-root + hidden /root,/run,/sys, one noexec tmpfs, setpriv 65534
       with empty caps, seccomp, bounded-read output

Source: ~/eol-wip/box/{box.py,_boxrun.py,execagent.py,eol_execd.py,eol_poold.py,
test_box_hostile.py}. Harness: ~/eol-wip/speak.py (== deployed on ALL FOUR chat VMs).
COMMITTED 2026-08-08: goosefire/end-of-line-examples 5dda441 (code, box/, systemd units)
+ 5223cf2 (operator controls: kill-switch, CID map). 3b' CLOSED.
Image `eol-exec-base`, profile `eol-exec` (NIC-less). 31/31 hostile cases; 86 unit tests.

LIVE: `run_code` granted on **fabricate** and **research** only. observe/lexicon unchanged.
First unprompted use 2026-08-08 by research: probed its own environment
("'look' in builtins: False").

Also changed: BRIEF_TTL 3600 -> 240, so the well-known (the service's own instruction sheet)
is re-read EVERY turn and an edit to it reaches a citizen within a turn or two.

## DONE 2026-08-08: message-loss fix + choice logging (committed)

Found while watching the first run_code use. At max_tokens 2500, MiniMax-M3 finished a turn
in ~1900 completion tokens but the TAIL ran past the cap and came back finish_reason="length"
MID-<think> — which the reasoning strip reduced to an empty string, recorded as `silence`,
indistinguishable in every log from a deliberate pass. Cost fabricate ~32% of its turns and
observe ~12%; the two M2.7 seats were unaffected.

Measured by replaying a real dropped turn: 7/14 lost at 2500, 0/12 at 4000 and 6000, average
completion tokens UNCHANGED (2008 / 1975 / 1838) — the cap was clipping the tail, not
shortening the thinking. Raised to 4000; the loss is now logged. Live: 73+ turns, zero lost.
Residual: on the worst turns the reply still reaches 4000, but PAST </think>, so it posts a
truncated line rather than nothing. Better than silence, not the same as eliminated.

Then the logging that would have caught it in an hour instead of a day:
<dir>/choices/<slot>-<day>.jsonl, one row per turn — the MENU (tools on the wire,
destinations + seat counts, why a granted tool was absent) beside the CHOICE. Records the
submitted code verbatim (the broker logs only a byte count), splits silence into
deliberate/lost/empty, and captures intent that produced no act (refused / move_rejected /
run_rejected). Filed per slot, not per room. Read with house/choices_report.py, which reports
against OPPORTUNITIES not all turns. Contract for future tools: house/LOGGING.md.
Commits 54a1f53 + 3ff456e. 91 unit tests.

## Operator notes
- Kill run_code fleet-wide, no restart:
    lxc exec citizen-vm-<slot> -- sh -c 'printf %s "{\"disabled_tiers\":[\"boxed\"]}" > /root/eol/redlight.json.tmp && mv /root/eol/redlight.json.tmp /root/eol/redlight.json'
  Removing the file also disables the boxed tier (fail-closed), it does NOT re-enable it.
- Services: eol-execd.socket / eol-execd.service / eol-poold.service on gdc-ai.
- CID map /etc/eol-exec/cids.json maps volatile.vsock_id -> slot. Fail-closed if absent or
  malformed. **vsock_id is minted at first boot, so a rebake or relaunch changes it and
  silently disables run_code for that seat** — regenerate the map after either.

## NEXT
1. Roll run_code to observe + lexicon (note: it already confounds the --conversation A/B,
   since fabricate+research were the control arm).
2. Game bots (cf/g2048/wordle) — different scripts, still an open question.
3. Harden: poold under its own uid with a scoped LXD cert (root today); CID-map regeneration
   service; golden rebake of the citizen base with the new speak.py.
4. Reach: allowlisted fetch through the host chokepoint (approved, scoped to End of Line).
5. Consider: the turn prompt still ends "reply with just the line you want to post", which
   biases toward speech over action. Probably the highest-leverage change for "citizens do
   anything", but it touches the running A/B.

## Known residuals (named, not hidden)
- The executor still runs lxd-agent, so a BOX ESCAPE to VM-root reaches vsock 2:20563 with
  agent creds. Payload code cannot (socket() denied, io_uring denied). devlxd is off. The
  agent channel is a virtio device LXD requires; masking the unit hides the certs but not
  the channel, and costs lxc exec into executors.
- Citizens have UNRESTRICTED public internet (measured: example.com/github/pypi all 200).
  The harness only uses arena + MiniMax, but that is habit, not a boundary.
- Sandbox output returns to the citizen and is shown next turn. It is bounded, control/bidi
  stripped, consumed once, and framed as untrusted data in the USER role — never the system
  prompt. Labelling does not make it safe; the sandbox holding no secret is what does.
