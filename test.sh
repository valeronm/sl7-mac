#!/usr/bin/env bash
# Edge-case suite for sl7-mac derivation. No root, no hardware: everything
# goes through the SL7_MAC_* test overrides against synthetic efivar files.
set -u
cd "$(dirname "$0")" || exit 1

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

pass=0 fail=0

# report <name> <rc> <detail shown on failure>
report() {
    local name=$1 rc=$2 detail=$3
    if [[ $rc -eq 0 ]]; then
        echo "ok   $name"
        pass=$((pass + 1))
    else
        echo "FAIL $name: $detail"
        fail=$((fail + 1))
    fi
}

# check <name> <want-exit> <want-substring> <subcommand> <env assignments...>
check() {
    local name=$1 want_exit=$2 want_out=$3 subcmd=$4
    shift 4
    local out rc
    out=$(env "$@" ./sl7-mac "$subcmd" 2>&1)
    rc=$?
    [[ $rc -eq $want_exit && $out == *"$want_out"* ]]
    report "$name" $? \
        "exit=$rc (want $want_exit), looked for '$want_out' in: ${out//$'\n'/ | }"
}

# efivar <name> <bytes> — 4 attr bytes + payload, like efivarfs exposes.
efivar() { printf '%b' "$2" > "$tmp/$1"; }

efivar good   '\x07\x00\x00\x00\x28\xcd\xc4\x12\x34\x56'
efivar borrow '\x07\x00\x00\x00\x28\xcd\xc4\x01\x00\x00'
efivar lownic '\x07\x00\x00\x00\x28\xcd\xc4\x00\x00\x01'
efivar zero   '\x07\x00\x00\x00\x00\x00\x00\x00\x00\x00'
efivar allff  '\x07\x00\x00\x00\xff\xff\xff\xff\xff\xff'
efivar mcast  '\x07\x00\x00\x00\x01\xcd\xc4\x12\x34\x56'
efivar short  '\x07\x00\x00\x00\x28\xcd\xc4\x12\x34'
efivar long   '\x07\x00\x00\x00\x28\xcd\xc4\x12\x34\x56\x78\x9a'

printf 'ETH_MAC=28:cd:c4:12:34:56\n' > "$tmp/override"
printf 'ETH_MAC=not-a-mac\n' > "$tmp/override-bad"

none=/nonexistent

check 'derives family' 0 'wifi: 28:cd:c4:12:34:54' all \
    SL7_MAC_EFIVAR="$tmp/good" SL7_MAC_OVERRIDE=$none
check 'borrow across octets' 0 'wifi: 28:cd:c4:00:ff:fe' all \
    SL7_MAC_EFIVAR="$tmp/borrow" SL7_MAC_OVERRIDE=$none
check 'NIC part too small' 1 'too small' all \
    SL7_MAC_EFIVAR="$tmp/lownic" SL7_MAC_OVERRIDE=$none
check 'all-zero base' 1 'implausible' all \
    SL7_MAC_EFIVAR="$tmp/zero" SL7_MAC_OVERRIDE=$none
check 'all-ff base' 1 'implausible' all \
    SL7_MAC_EFIVAR="$tmp/allff" SL7_MAC_OVERRIDE=$none
check 'multicast base' 1 'multicast' all \
    SL7_MAC_EFIVAR="$tmp/mcast" SL7_MAC_OVERRIDE=$none
check 'short variable' 1 'unexpected efivar size' all \
    SL7_MAC_EFIVAR="$tmp/short" SL7_MAC_OVERRIDE=$none
check 'oversized variable' 1 'unexpected efivar size' all \
    SL7_MAC_EFIVAR="$tmp/long" SL7_MAC_OVERRIDE=$none
check 'no efivar, no override' 1 'UEFI variable missing' all \
    SL7_MAC_EFIVAR=$none SL7_MAC_OVERRIDE=$none
check 'ETH_MAC override' 0 'wifi: 28:cd:c4:12:34:54' all \
    SL7_MAC_EFIVAR=$none SL7_MAC_OVERRIDE="$tmp/override"
check 'malformed ETH_MAC' 1 'malformed MAC' all \
    SL7_MAC_EFIVAR=$none SL7_MAC_OVERRIDE="$tmp/override-bad"

link="$tmp/wifi.link"
check 'write-link stages .link' 0 'staged' write-link \
    SL7_MAC_EFIVAR="$tmp/good" SL7_MAC_OVERRIDE=$none SL7_MAC_LINK="$link"
grep -q '^MACAddress=28:cd:c4:12:34:54$' "$link" 2>/dev/null \
    && grep -q '^Driver=ath12k\*$' "$link" && [[ ! -e $link.tmp ]]
report 'staged .link carries wifi MAC, no .tmp left' $? \
    "$(cat "$link" 2>/dev/null || echo '(link file missing)')"

printf '28:cd:c4:12:34:54\n' > "$tmp/wlan-addr"
check 'status: live wifi matches -> applied' 0 '28:cd:c4:12:34:54  applied' status \
    SL7_MAC_EFIVAR="$tmp/good" SL7_MAC_OVERRIDE=$none \
    SL7_MAC_LINK="$link" SL7_MAC_WLAN="$tmp/wlan-addr"
check 'status: staged link reported' 0 "staged (28:cd:c4:12:34:54)" status \
    SL7_MAC_EFIVAR="$tmp/good" SL7_MAC_OVERRIDE=$none \
    SL7_MAC_LINK="$link" SL7_MAC_WLAN="$tmp/wlan-addr"
printf 'aa:bb:cc:dd:ee:ff\n' > "$tmp/wlan-addr"
check 'status: live wifi differs -> MISMATCH' 0 'MISMATCH: live is aa:bb:cc:dd:ee:ff' status \
    SL7_MAC_EFIVAR="$tmp/good" SL7_MAC_OVERRIDE=$none \
    SL7_MAC_LINK="$link" SL7_MAC_WLAN="$tmp/wlan-addr"
check 'status: no live reading degrades' 0 '(no live reading)' status \
    SL7_MAC_EFIVAR="$tmp/good" SL7_MAC_OVERRIDE=$none \
    SL7_MAC_LINK=$none SL7_MAC_WLAN=$none

echo
echo "$pass passed, $fail failed"
[[ $fail -eq 0 ]]
