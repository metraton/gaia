#!/bin/sh
# sh codex_launch.sh <Event> <entry>. PreToolUse and PermissionRequest run under a 55 s deadline (Codex waits
# 60 s) and codex_floor.py turns every outcome but a pass into a JSON deny; without Python or timeout, a fixed deny.
event=$1
entry=$2
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
deadline=55
export GAIA_HOST=codex
export PYTHONUTF8=1
export GAIA_STORE_ENTRY_POINT=hooks

fixed_deny() {
  if [ "$event" = PermissionRequest ]; then
    printf '{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"deny","message":"GAIA_FLOOR %s"}}}\n' "$1"
  else
    printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"GAIA_FLOOR %s"}}\n' "$1"
  fi
  exit 0
}

python=
version=
for candidate in python3 python; do
  if command -v "$candidate" >/dev/null 2>&1 &&
     "$candidate" -c 'import sys; sys.exit(sys.version_info[0] != 3)' >/dev/null 2>&1; then
    python=$candidate
    break
  fi
done
if [ -z "$python" ] && command -v py >/dev/null 2>&1; then
  python=py
  version=-3
fi

if [ "$event" != PreToolUse ] && [ "$event" != PermissionRequest ]; then
  if [ -z "$python" ]; then
    echo "gaia: no Python 3 found on PATH (tried python3, python, py -3)" >&2
    exit 1
  fi
  exec "$python" $version "$root/$entry"
fi

[ -n "$python" ] || fixed_deny "no Python 3 found on PATH (tried python3, python, py -3)"
command -v timeout >/dev/null 2>&1 || fixed_deny "no timeout command on PATH, so the hook deadline cannot be enforced"
dir=$(mktemp -d) || fixed_deny "no temporary folder for the hook output"
cat > "$dir/in"
timeout -k 1 "$deadline" "$python" $version "$root/$entry" < "$dir/in" > "$dir/out" 2> "$dir/err"
rc=$?
"$python" $version "$root/hooks/codex_floor.py" "$dir" "$rc" "$deadline" "$event" > "$dir/verdict" 2>/dev/null
floor=$?
if [ "$floor" -eq 0 ]; then
  cat "$dir/verdict"
  rm -rf "$dir"
  exit 0
fi
rm -rf "$dir"
fixed_deny "the floor check exited $floor after the hook exited $rc"
