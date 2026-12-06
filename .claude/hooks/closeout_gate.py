#!/usr/bin/env python3
"""Closeout gate: a session that changed code may not finish without a closeout.

The closeout has three steps (project rule):
  docs   - update the related repo docs with the docs-master skill
  drive  - add a note in Google Drive Halloa/claude/shared (see 00-HOW-TO-USE.md there)
  linear - update every related Linear ticket (status, comment, PR links)

Modes (first argument), wired in .claude/settings.json:
  session-start  SessionStart: record a baseline of every git repo in scope and
                 tell Claude where its closeout file lives.
  stop           Stop: if this session committed or edited files in a repo and the
                 closeout is missing or older than the change, block once. A
                 closeout with status "in_progress" + "waiting_on" lets a turn end.
  resolve        PreToolUse on mcp__hearthbot__set_thread_resolved: refuse to
                 resolve a thread unless the closeout has status "done".

Closeout file: ~/.claude/closeout/<session_id>.json (CLOSEOUT_DIR overrides).
Disable for one session with CLOSEOUT_GATE=0. Any internal error fails open.
Stdlib only.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time

MAX_REPOS = 40
STEPS = ("docs", "drive", "linear")
COMMIT_REFLOG = re.compile(r"^(commit|cherry-pick|rebase|merge|revert)", re.I)
TICKET = re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b")
DRIVE = re.compile(r"drive\.google\.com|\d{4}-\d{2}-\d{2}-\d{4}_")


def closeout_dir():
    return os.environ.get("CLOSEOUT_DIR") or os.path.join(os.path.expanduser("~"), ".claude", "closeout")


def git(repo, *args):
    # Same safety flags as the platform stop hook: no fsmonitor, hooks or external programs.
    cmd = ["git", "-c", "core.fsmonitor=", "-c", "core.hooksPath=/dev/null",
           "-c", "safe.bareRepository=explicit", "-C", repo, *args]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout if r.returncode == 0 else ""


def repos_in_scope(project_dir):
    """The project dir plus its sibling git repos (cloud sessions clone extra repos next to it)."""
    found = []
    candidates = [project_dir]
    parent = os.path.dirname(os.path.abspath(project_dir))
    try:
        for name in sorted(os.listdir(parent)):
            candidates.append(os.path.join(parent, name))
    except OSError:
        pass
    for path in candidates:
        path = os.path.abspath(path)
        if path in found or not os.path.isdir(os.path.join(path, ".git")):
            continue
        found.append(path)
        if len(found) >= MAX_REPOS:
            break
    return found


def dirty_hash(repo):
    status = git(repo, "status", "--porcelain=v1", "--untracked-files=normal")
    return hashlib.sha1(status.encode()).hexdigest() if status.strip() else ""


def last_commit_time(repo, since):
    """Time of the newest commit-type reflog entry at or after `since`, else 0."""
    out = git(repo, "reflog", "--date=unix", "--format=%gd %gs")
    for line in out.splitlines():  # newest first
        m = re.match(r"\S+@\{(\d+)\}\s+(.*)", line)
        if not m or int(m.group(1)) < since:
            break
        if COMMIT_REFLOG.match(m.group(2)):
            return int(m.group(1))
    return 0


def dirty_time(repo):
    """Newest mtime among files git reports as changed (deleted files count as now)."""
    newest = 0.0
    skip = False
    for line in git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=normal").split("\0"):
        if skip or len(line) < 4:
            skip = False  # the entry after a rename/copy is its old path
            continue
        skip = line[0] in "RC"
        path = os.path.join(repo, line[3:])
        try:
            newest = max(newest, os.path.getmtime(path))
        except OSError:
            newest = max(newest, time.time())
    return newest


def state_path(sid):
    return os.path.join(closeout_dir(), sid + ".state.json")


def load_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def save_state(sid, state):
    os.makedirs(closeout_dir(), mode=0o700, exist_ok=True)
    tmp = state_path(sid) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, state_path(sid))


def new_state(project_dir):
    return {
        "started": int(time.time()),
        "baseline": {r: {"dirty": dirty_hash(r)} for r in repos_in_scope(project_dir)},
    }


def changed_repos(state, project_dir):
    """{repo: time of its latest change in this session} for repos this session changed."""
    changed = {}
    for repo in repos_in_scope(project_dir):
        base = state["baseline"].get(repo)
        dirty = dirty_hash(repo)
        commit_t = last_commit_time(repo, state["started"])
        edited = bool(dirty) and (base is None or dirty != base["dirty"])
        if commit_t or edited:
            changed[repo] = max(commit_t, dirty_time(repo) if edited else 0)
    return changed


def closeout_fresh(sid, changed):
    try:
        mtime = os.path.getmtime(closeout_path(sid))
    except OSError:
        return False
    return mtime + 1 >= max(changed.values() or [0])


def closeout_path(sid):
    return os.path.join(closeout_dir(), sid + ".json")


def check_closeout(data, need_done):
    """Return a list of problems; empty means the closeout is acceptable."""
    if not isinstance(data, dict):
        return ["the closeout file is missing or is not valid JSON"]
    problems = []
    status = data.get("status")
    if status not in ("done", "in_progress"):
        problems.append('"status" must be "done" or "in_progress"')
    if need_done and status != "done":
        problems.append('"status" must be "done" before the thread is resolved')
    if status == "in_progress":
        if len(str(data.get("waiting_on", "")).strip()) < 5:
            problems.append('"waiting_on" must say what the work is waiting for')
        return problems
    for step in STEPS:
        val = str(data.get(step, "")).strip()
        if val.lower().startswith("none:"):
            if len(val[5:].strip()) < 10:
                problems.append('"%s": "none:" needs a real reason' % step)
            continue
        if len(val) < 10:
            problems.append('"%s" is empty: give evidence or "none: <reason>"' % step)
        elif step == "drive" and not DRIVE.search(val):
            problems.append('"drive" must name the note (YYYY-MM-DD-HHMM_<from>_<topic>.md) or its Drive link')
        elif step == "linear" and not TICKET.search(val):
            problems.append('"linear" must list the ticket ids (e.g. HAL2-123) that were updated')
    return problems


def instructions(sid, repos, problems):
    lines = [
        "Closeout required before this work can finish (project rule).",
        ("Code changed in: " + ", ".join(os.path.basename(r) for r in repos) + ".") if repos else
        "No code changed in this session; still record the closeout (\"none: <reason>\" is fine per step).",
        "Do the three steps, then write %s as JSON:" % closeout_path(sid),
        '  {"status": "done",',
        '   "docs":   "<what docs-master updated + commit/PR link>" or "none: <reason>",',
        '   "drive":  "<note name YYYY-MM-DD-HHMM_<from>_<topic>.md or Drive link>" or "none: <reason>",',
        '   "linear": "<HAL2-123 status + comment + PR link, ...>" or "none: <reason>"}',
        "1. docs: run the docs-master skill on the repos you changed and commit the doc updates.",
        "2. drive: create a new note in Google Drive Halloa/claude/shared per 00-HOW-TO-USE.md;"
        " move notes it supersedes to Halloa/claude/todelete.",
        "3. linear: update every related ticket: status, a comment saying what changed, PR links.",
        'If the work is not finished yet (waiting on CI, staging, Rhea or the user), write instead:',
        '  {"status": "in_progress", "waiting_on": "<what>"}',
        "A thread can only be resolved with status \"done\".",
    ]
    if problems:
        lines.insert(1, "Problems with the current closeout: " + "; ".join(problems) + ".")
    return "\n".join(lines)


def main():
    if os.environ.get("CLOSEOUT_GATE", "1") == "0":
        return 0
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    raw = sys.stdin.read()
    try:
        event = json.loads(raw) if raw.strip() else {}
    except ValueError:
        event = {}
    sid = re.sub(r"[^A-Za-z0-9_.-]", "_", str(event.get("session_id") or "unknown"))
    project_dir = os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or os.getcwd()

    state = load_json(state_path(sid))
    if state is None:
        state = new_state(project_dir)
        save_state(sid, state)

    if mode == "session-start":
        print("Closeout rule: before you report work as finished or resolve this thread, update docs "
              "(docs-master skill), add a Google Drive note in Halloa/claude/shared, and update the related "
              "Linear tickets, then record it in %s (a hook checks it)." % closeout_path(sid))
        return 0

    if mode == "stop":
        if event.get("stop_hook_active"):
            return 0  # already blocked once this turn: never loop
        changed = changed_repos(state, project_dir)
        if not changed:
            return 0
        problems = check_closeout(load_json(closeout_path(sid)), need_done=False)
        if not problems and not closeout_fresh(sid, changed):
            problems = ["code changed after the closeout was written; refresh it"]
        if problems:
            print(json.dumps({"decision": "block", "reason": instructions(sid, list(changed), problems)}))
        return 0

    if mode == "resolve":
        tool_input = event.get("tool_input") or {}
        if tool_input.get("resolved") is False:
            return 0  # reopening is always allowed
        changed = changed_repos(state, project_dir)
        problems = check_closeout(load_json(closeout_path(sid)), need_done=True)
        if not problems and changed and not closeout_fresh(sid, changed):
            problems = ["code changed after the closeout was written; refresh it"]
        if problems:
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": instructions(sid, list(changed), problems),
            }}))
        return 0
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # fail open: a broken gate must never trap a session
        print("closeout_gate: internal error, allowing: %s" % exc, file=sys.stderr)
        sys.exit(0)
