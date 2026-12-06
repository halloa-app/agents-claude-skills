# Closeout gate hook

Halloa project rule: before a session reports work as finished or resolves its
thread, it must

1. update the related repo docs with the **docs-master** skill,
2. add a note in Google Drive `Halloa/claude/shared` (convention in `00-HOW-TO-USE.md`
   there: one new file per note, `YYYY-MM-DD-HHMM_<from>_<topic>.md`, superseded notes
   moved to `Halloa/claude/todelete`),
3. update every related Linear ticket (status, a comment with what changed, PR links).

`closeout_gate.py` turns that rule into a hard gate. It is wired in
`.claude/settings.json` on three events. Claude Code has no "thread closed" event, so:

| Event | What it does |
|-------|--------------|
| `SessionStart` | Records a baseline of every git repo in scope (this repo and its sibling clones) and tells Claude where its closeout file lives. |
| `PreToolUse` on `mcp__hearthbot__set_thread_resolved` | **The real end of a task.** Refuses to resolve a thread unless the closeout has `status: "done"`, all three steps filled, and was written after the last code change. Reopening is always allowed. |
| `Stop` | When the session committed or edited files since the baseline and the closeout is missing or older than the change, blocks the turn end once and asks for the closeout, or for `status: "in_progress"` with what the work is waiting on. Never blocks twice in a row (`stop_hook_active`). Q&A sessions that change nothing are never blocked. |

## Closeout file

`~/.claude/closeout/<session_id>.json` (the SessionStart message prints the exact path):

```json
{"status": "done",
 "docs":   "docs-master updated README + docs/api.md, PR #12",
 "drive":  "2026-12-06-1530_rnd_closeout-hook.md",
 "linear": "HAL2-970 -> Done, comment + PR #12"}
```

Each step may instead be `"none: <reason of 10+ chars>"`. `drive` must name the note
(file-name convention or a `drive.google.com` link); `linear` must contain ticket ids.
While work is still open: `{"status": "in_progress", "waiting_on": "Rhea verdict on PR #12"}`.

## Cost and safety

- Stdlib Python, no network, no model calls: about 60 ms per run, zero tokens when silent.
  A block adds one ~300-token message.
- Any internal error fails open (allows), so a broken gate can't trap a session.
- `CLOSEOUT_GATE=0` disables it for a session; `CLOSEOUT_DIR` moves the closeout folder.
- It checks that the three steps were recorded, not that the work is good.

## Test by hand

```bash
T=$(mktemp -d); mkdir $T/ws; cd $T/ws; git init -q a; git -C a commit -q --allow-empty -m init; sleep 2
export CLOSEOUT_DIR=$T/co CLAUDE_PROJECT_DIR=$T/ws/a G=/path/to/closeout_gate.py
echo '{"session_id":"s1"}' | python3 $G session-start
echo '{"session_id":"s1"}' | python3 $G stop            # silent: nothing changed
echo x > a/f; echo '{"session_id":"s1"}' | python3 $G stop   # block JSON
echo '{"session_id":"s1","tool_input":{"resolved":true}}' | python3 $G resolve   # deny JSON
```
