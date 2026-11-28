#!/bin/sh
# Extracts /etc/rbd-clean-shutdown.sh from the NodeOp and runs it against a
# fake mountinfo and a fake sysfs, with `umount` replaced by a PATH shim.
# Run: sh .github/scripts/rbd_clean_shutdown_test.sh
set -u

here=$(cd "$(dirname "$0")" && pwd)
manifest="$here/../../clusters/k8s-prod/node-ops/rbd-clean-shutdown.yaml"
work=$(mktemp -d "${TMPDIR:-/tmp}/rbd-test.XXXXXX")
trap 'rm -rf "$work"' EXIT

fails=0
ok() { echo "ok   - $1"; }
bad() { echo "FAIL - $1"; fails=$((fails + 1)); }
check() { # description, command...
  d=$1; shift
  if "$@"; then ok "$d"; else bad "$d"; fi
}

# The block scalar after `path: <file>` / `content: |`, de-indented by the
# indent of its first line.
extract() {
  awk -v want="$1" '
    state == 0 && $0 ~ ("path: " want "$") { state = 1; next }
    state == 1 && /content: \|/ { state = 2; next }
    state == 2 {
      if ($0 ~ /^[ ]*$/) { if (started) print ""; next }
      match($0, /^ */)
      if (!started) { indent = RLENGTH; started = 1 }
      if (RLENGTH < indent) exit
      print substr($0, indent + 1)
    }' "$manifest"
}

extract /etc/rbd-clean-shutdown.sh > "$work/script.sh"
extract /etc/systemd/system/rbd-clean-shutdown.service > "$work/unit"
check "script extracted" test -s "$work/script.sh"
check "unit extracted" test -s "$work/unit"

# Unit ordering.
check "unit: Before k3s.service" grep -q '^Before=.*k3s\.service' "$work/unit"
check "unit: Before k3s-agent.service" grep -q '^Before=.*k3s-agent\.service' "$work/unit"
check "unit: Before kubepods.slice" grep -q '^Before=.*kubepods\.slice' "$work/unit"
check "unit: After network-online" grep -q '^After=.*network-online\.target' "$work/unit"
check "unit: After network.target" grep -q '^After=.* network\.target' "$work/unit"
check "unit: Wants network-online" grep -q '^Wants=network-online.target' "$work/unit"
check "unit: TimeoutStopSec=90" grep -qx 'TimeoutStopSec=90' "$work/unit"
check "unit: oneshot + RemainAfterExit" sh -c "grep -qx 'Type=oneshot' '$work/unit' && grep -qx 'RemainAfterExit=yes' '$work/unit'"

# umount shim: records every call; fails a plain umount of $FAIL_UMOUNT.
mkdir "$work/bin"
cat > "$work/bin/umount" << 'EOF'
#!/bin/sh
echo "$*" >> "$UMOUNT_LOG"
if [ "$1" != "-l" ] && [ "$1" = "${FAIL_UMOUNT:-}" ]; then exit 1; fi
exit 0
EOF
chmod +x "$work/bin/umount"

# Fake mountinfo: three rbd mounts (one nested, one with a space), plus
# non-rbd mounts, one of which lies below an rbd mount point.
cat > "$work/mountinfo" << 'EOF'
22 1 8:1 / / rw - ext4 /dev/sda1 rw
30 22 0:25 / /var/lib/kubelet/pods/a/volumes/x rw - tmpfs tmpfs rw
41 22 252:0 / /var/lib/kubelet/plugins/kubernetes.io/csi/rbd.csi.ceph.com/h1/globalmount/0001 rw,relatime shared:9 - ext4 /dev/rbd0 rw
42 22 252:0 / /var/lib/kubelet/pods/a/volumes/kubernetes.io~csi/pvc-1/mount rw,relatime shared:9 - ext4 /dev/rbd0 rw
43 22 252:16 / /mnt/with\040space rw - ext4 /dev/rbd1 rw
44 22 0:30 / /mnt/with\040space/inner rw - tmpfs tmpfs rw
45 22 8:2 / /data rw shared:1 master:2 - xfs /dev/sdb1 rw
EOF

mkdir -p "$work/sys/devices/0" "$work/sys/devices/1"
: > "$work/sys/remove_single_major"
: > "$work/sys/remove"
: > "$work/umount.log"

run() {
  env PATH="$work/bin:$PATH" MOUNTINFO="$work/mountinfo" RBD_SYSFS="$work/sys" \
    UMOUNT_LOG="$work/umount.log" FAIL_UMOUNT="${1:-}" sh "$work/script.sh" > "$work/out" 2>&1
}

# Case 1: everything succeeds.
run ""
rc=$?
check "exit status 0" test "$rc" -eq 0
cat > "$work/want" << 'EOF'
/var/lib/kubelet/plugins/kubernetes.io/csi/rbd.csi.ceph.com/h1/globalmount/0001
/var/lib/kubelet/pods/a/volumes/kubernetes.io~csi/pvc-1/mount
/mnt/with space
EOF
check "umount order: deepest first, rbd only" cmp -s "$work/umount.log" "$work/want"
check "non-rbd mounts untouched" sh -c "! grep -qE '^/( |$)|/data|volumes/x$|inner' '$work/umount.log'"
# The fake is a plain file, so each write truncates: the last device (1) remains.
check "unmap goes to remove_single_major" grep -qx 1 "$work/sys/remove_single_major"
check "legacy remove untouched" test ! -s "$work/sys/remove"
check "log has timings" grep -q 'umount .* ok in [0-9]*s' "$work/out"

# Case 2: a failing plain umount falls back to umount -l.
: > "$work/umount.log"
run "/mnt/with space"
cat > "$work/want" << 'EOF'
/var/lib/kubelet/plugins/kubernetes.io/csi/rbd.csi.ceph.com/h1/globalmount/0001
/var/lib/kubelet/pods/a/volumes/kubernetes.io~csi/pvc-1/mount
/mnt/with space
-l /mnt/with space
EOF
check "umount failure retried with -l" cmp -s "$work/umount.log" "$work/want"
check "umount failure logged" grep -q 'failed, lazy umount ok' "$work/out"

# Case 3: no remove_single_major, so the legacy remove file is used.
rm "$work/sys/remove_single_major"
: > "$work/sys/remove"
run ""
check "falls back to legacy remove" test -s "$work/sys/remove"

# Case 4: a failing unmap is retried with "<id> force". A directory makes the
# redirect fail on every platform, so both attempts fail and both are logged.
rm "$work/sys/remove"
mkdir "$work/sys/remove"
run ""
check "unmap failure logged with force retry" grep -q 'rbd0 and forced unmap both failed' "$work/out"
rm -r "$work/sys/remove"

# Case 5: the force retry writes "<id> force" when the first write fails. A
# writable file that rejects the bare id cannot be faked in plain sh, so the
# script text is checked for the retry instead.
check "script retries with 'id force'" grep -q 'echo "\$id force"' "$work/script.sh"

# Case 6: no rbd anything is a clean no-op.
rm -r "$work/sys/devices"; mkdir "$work/sys/devices"
: > "$work/umount.log"
echo '22 1 8:1 / / rw - ext4 /dev/sda1 rw' > "$work/mountinfo"
: > "$work/sys/remove"
run ""
rc=$?
check "no rbd: exit 0, no umount, no write" sh -c "[ $rc -eq 0 ] && [ ! -s '$work/umount.log' ] && [ ! -s '$work/sys/remove' ]"

echo
if [ "$fails" -eq 0 ]; then echo "all passed"; else echo "$fails failed"; cat "$work/out"; exit 1; fi
