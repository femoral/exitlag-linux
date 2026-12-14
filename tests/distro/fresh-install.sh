#!/usr/bin/env bash
# In the Arch container (tests/distro/run.sh fresh-install), as `tester`: install ExitLag with Arch's
# Wine and MinGW-w64 on a virtual display, then start it once. /src = the working tree,
# /installer.exe = ExitLag's installer. No account is needed: the check ends where ExitLag has
# loaded the shim, before sign-in.
set -u
export DISPLAY=:99 EXITLAG_DEPS=host
fail() {
  echo "FAIL: $*"
  echo "--- Windows processes still running:"; pgrep -ail '[.]exe' | cut -c1-150
  echo "--- end of the last console log:"; find state/logs -name '*.log' -newer /src -exec tail -n 15 {} + 2>/dev/null
  import -display "$DISPLAY" -window root /out/screen.png 2>/dev/null
  exit 1
}
ok() { echo "ok: $*"; }
# no MIT-SHM: the sandbox has its own IPC namespace (docs/internals.md, Running under Wine)
Xvfb :99 -screen 0 1600x1000x24 -nolisten tcp -extension MIT-SHM >/dev/null 2>&1 &
sleep 2
cp -r /src ~/exitlag-linux && cd ~/exitlag-linux || exit 1
echo "$(wine --version), $(x86_64-w64-mingw32-gcc --version | head -n1)"

# Stand in for the user at the GUI: confirm small dialogs ("NDIS driver" error with Return, the WMI
# question with n).
babysit() {
  local key=$1 w geo name k
  while sleep 3; do
    for w in $(xdotool search --onlyvisible --name . 2>/dev/null); do
      geo=$(xdotool getwindowgeometry "$w" 2>/dev/null | awk '/Geometry/{print $2}')
      [[ $geo =~ ^([0-9]+)x([0-9]+)$ ]] || continue
      if ((BASH_REMATCH[1] > 100 && BASH_REMATCH[1] < 700 && BASH_REMATCH[2] < 400)); then
        name=$(xdotool getwindowname "$w") k=$key
        [[ $name == ExitLag ]] && k=n  # "WMI is not accessible … repair?" -> No, as README says
        echo "  (dialog '$name' $geo: $k)"
        xdotool windowfocus --sync "$w" key "$k" 2>/dev/null  # no window manager: focus, not activate
      fi
    done
  done
}

babysit Return & B=$!
timeout 600 ./install.sh /installer.exe >install.out 2>&1; rc=$?
kill $B
((rc == 0)) || { tail -n 30 install.out; fail "install.sh exited $rc"; }
grep -q 'shims installed' install.out || fail "shim not applied"
ok "installed; shim built with MinGW-w64 and applied ($(grep -c 'backed up' install.out) originals backed up)"

babysit n & B=$!
timeout 150 ./launch.sh --no-redirect >launch.out 2>&1 &
main_window() {  # ExitLag's main window (the sign-in screen when signed out) is 1280x720
  local w
  for w in $(xdotool search --onlyvisible --name '^ExitLag$' 2>/dev/null); do
    [[ $(xdotool getwindowgeometry "$w" | awk '/Geometry/{print $2}') == 1280x720 ]] && return 0
  done
  return 1
}
for _ in $(seq 1 40); do main_window && break; sleep 3; done
sleep 5
main_window; shown=$?
import -display "$DISPLAY" -window root /out/first-start.png 2>/dev/null
./launch.sh --kill >/dev/null; sleep 3; kill $B 2>/dev/null
# Signed out, ExitLag stops at its sign-in screen; it only starts the driver API ("Nfsdk started")
# after sign-in, but checks for it at startup.
grep -q 'nfapi-shim\] loaded' launch.out || { tail -n 30 launch.out; fail "the shim did not load"; }
ok "ExitLag loaded the shim"
grep -q 'Nfsdk available? yes' state/home/client.log || { grep -i nfsdk state/home/client.log; fail "ExitLag sees no driver"; }
ok "ExitLag accepts it as its driver (Nfsdk available)"
((shown == 0)) || {
  grep -E '\[(Error|Warn)' state/home/client.log | grep -viE 'e-?mail' | tail -n 15
  fail "ExitLag's main window did not appear (screen: first-start.png)"
}
ok "ExitLag shows its main window (sign-in screen)"
python3 -I - <<'PY' || fail "storage.db"
import glob, sqlite3
db = sqlite3.connect(glob.glob("state/home/pfx/drive_c/users/*/AppData/Local/ExitLag/storage.db")[0])
tables = len(db.execute("SELECT name FROM sqlite_master").fetchall())
state = db.execute("SELECT value FROM state__integer WHERE name = 'general_onboarding_state'").fetchall()
print(f"ok: ExitLag kept the pre-seeded onboarding flag {state} and created its own tables ({tables})")
assert state and tables > 1
PY
echo ALL-PASSED
