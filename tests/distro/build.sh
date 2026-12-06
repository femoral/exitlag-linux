#!/usr/bin/env bash
# In a distro container (tests/distro/run.sh build): build the shim with the host's MinGW-w64 and
# check that the outputs import only DLLs Wine provides (a MinGW runtime DLL would not load).
set -euo pipefail
cp -r /src /w && cd /w
EXITLAG_DEPS=host shim/build.sh >/dev/null
rc=0
for f in shim/build/*; do
  imports=$(x86_64-w64-mingw32-objdump -p "$f" | sed -n 's/.*DLL Name: //p' | tr '\n' ' ')
  echo "$f: $(stat -c %s "$f") bytes, imports: $imports"
  if grep -qiE 'libwinpthread|libgcc|libstdc|mcfgthread' <<<"$imports"; then echo "  FAIL: MinGW runtime import"; rc=1; fi
done
exit $rc
