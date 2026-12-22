#!/bin/sh
# sh codex_launch.sh <Event> <entry> <python> <timeout>, the last two the absolute files gaia install recorded:
# Codex runs hooks outside its sandbox, so nothing here is found on PATH, which may name a folder the sandbox writes.
# PreToolUse and PermissionRequest run under a 55 s deadline (Codex waits 60 s) and codex_floor.py turns every
# outcome but a pass into a JSON deny; a recorded program that cannot run is a fixed deny naming the repair.
event=$1
entry=$2
python=$3
timeout_program=$4
system=/usr/bin:/bin
missing=
root=$(CDPATH='' cd -- "$(PATH=$system dirname -- "$0")/.." && pwd)
deadline=55
export GAIA_HOST=codex
export PYTHONUTF8=1
export GAIA_STORE_ENTRY_POINT=hooks
export GAIA_PYTHON="$python"
repair="re-run gaia install --channel codex in this folder to record it"

fixed_deny() {
  if [ "$event" = PermissionRequest ]; then
    printf '{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"deny","message":"GAIA_FLOOR %s"}}}\n' "$1"
  else
    printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"GAIA_FLOOR %s"}}\n' "$1"
  fi
  exit 0
}

runs() {
  case $1 in /*) [ -f "$1" ] && [ -x "$1" ] ;; *) false ;; esac
}

runs "$python" || missing="the Python this folder's .codex/hooks.json records (${python:-none}) cannot run; $repair"

if [ "$event" != PreToolUse ] && [ "$event" != PermissionRequest ]; then
  if [ -n "$missing" ]; then
    echo "gaia: $missing" >&2
    exit 1
  fi
  exec "$python" "$root/$entry"
fi

[ -z "$missing" ] || fixed_deny "$missing"
runs "$timeout_program" ||
  fixed_deny "the timeout this folder's .codex/hooks.json records (${timeout_program:-none}) cannot run, so the hook deadline cannot be enforced; $repair"
dir=$(PATH=$system mktemp -d) || fixed_deny "no temporary folder for the hook output"
PATH=$system cat > "$dir/in"
"$timeout_program" -k 1 "$deadline" "$python" "$root/$entry" < "$dir/in" > "$dir/out" 2> "$dir/err"
rc=$?
"$python" "$root/hooks/codex_floor.py" "$dir" "$rc" "$deadline" "$event" > "$dir/verdict" 2>/dev/null
floor=$?
if [ "$floor" -eq 0 ]; then
  PATH=$system cat "$dir/verdict"
  PATH=$system rm -rf "$dir"
  exit 0
fi
PATH=$system rm -rf "$dir"
fixed_deny "the floor check exited $floor after the hook exited $rc"
