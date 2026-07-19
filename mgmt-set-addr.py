#!/usr/bin/env python3
"""Set a Bluetooth controller's public address via the BlueZ management socket.

Unlike btmgmt this needs no TTY, so it is safe to run from a systemd unit.
No-ops if the controller already has the requested address; powers the
controller down first if needed (Set Public Address only works powered off)
and back on afterwards.

The hci0 udev event fires while the kernel is still setting the controller up
(firmware download), and until setup finishes every mgmt command returns
Invalid Index — so we poll. A controller with no burned-in address lands in
the *unconfigured* index space, which plain Read Controller Info cannot see;
Read Config Info covers that case (its reply has no address, so that branch
always sets).

Usage: mgmt-set-addr.py <hci-index> <aa:bb:cc:dd:ee:ff>
"""
import ctypes
import os
import socket
import struct
import sys
import time

AF_BLUETOOTH = 31
BTPROTO_HCI = 1
HCI_DEV_NONE = 0xFFFF
HCI_CHANNEL_CONTROL = 3

# Opcodes per include/net/bluetooth/mgmt.h — note Set Public Address is
# 0x0039 (0x0009 is Set Bondable!), and an unconfigured controller answers
# only Read Config Info (0x0037), whose reply carries options, no address.
OP_READ_INFO = 0x0004
OP_SET_POWERED = 0x0005
OP_READ_CONFIG_INFO = 0x0037
OP_SET_PUBLIC_ADDRESS = 0x0039
EV_CMD_COMPLETE = 0x0001
EV_CMD_STATUS = 0x0002
STATUS_INVALID_INDEX = 0x11
OPTION_PUBLIC_ADDRESS = 0x00000002

WAIT_SECONDS = 20.0
POLL_INTERVAL = 0.5


def open_mgmt():
    s = socket.socket(AF_BLUETOOTH, socket.SOCK_RAW, BTPROTO_HCI)
    # Python's socket module can't bind an HCI socket to the control channel,
    # so build sockaddr_hci {family, dev, channel} by hand.
    sa = struct.pack("<HHH", AF_BLUETOOTH, HCI_DEV_NONE, HCI_CHANNEL_CONTROL)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.bind(s.fileno(), sa, len(sa)) != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))
    s.settimeout(5.0)
    return s


def command(s, opcode, index, params=b""):
    """Send one mgmt command, return (status, reply_params)."""
    s.send(struct.pack("<HHH", opcode, index, len(params)) + params)
    try:
        while True:
            pkt = s.recv(1024)
            ev, _idx, plen = struct.unpack_from("<HHH", pkt)
            payload = pkt[6 : 6 + plen]
            if ev in (EV_CMD_COMPLETE, EV_CMD_STATUS) and len(payload) >= 3:
                (reply_op,) = struct.unpack_from("<H", payload)
                if reply_op == opcode:
                    return payload[2], payload[3:]
            # anything else is an unsolicited mgmt event; keep waiting
    except socket.timeout:
        sys.exit(f"hci{index}: no reply to mgmt command {opcode:#06x} "
                 f"(kernel unresponsive?)")


def set_powered(s, index, on):
    status, _ = command(s, OP_SET_POWERED, index, b"\x01" if on else b"\x00")
    if status != 0:
        verb = "powering on" if on else "powering off"
        sys.exit(f"hci{index}: {verb} failed (status {status:#04x})")


def parse_addr(text):
    parts = text.split(":")
    try:
        if len(parts) != 6:
            raise ValueError
        addr = bytes(int(p, 16) for p in reversed(parts))
    except ValueError:
        sys.exit(f"malformed address: {text}")
    return addr  # bdaddr_t is little-endian on the wire


def fmt_addr(le):
    return ":".join(f"{b:02x}" for b in reversed(le))


def probe(s, index):
    """Find the controller. Returns (state, info) where state is
    'configured' or 'unconfigured', or (None, None) if the index is not
    registered with mgmt yet."""
    status, info = command(s, OP_READ_INFO, index)
    if status == 0:
        return "configured", info
    if status != STATUS_INVALID_INDEX:
        sys.exit(f"hci{index}: Read Controller Info failed (status {status:#04x})")
    status, info = command(s, OP_READ_CONFIG_INFO, index)
    if status == 0:
        return "unconfigured", info
    if status != STATUS_INVALID_INDEX:
        sys.exit(f"hci{index}: Read Config Info failed (status {status:#04x})")
    return None, None


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__.strip())
    try:
        index = int(sys.argv[1])
    except ValueError:
        sys.exit(f"malformed hci index: {sys.argv[1]}")
    target = parse_addr(sys.argv[2].lower())

    s = open_mgmt()

    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        state, info = probe(s, index)
        if state is not None:
            break
        if time.monotonic() >= deadline:
            sys.exit(f"hci{index}: controller did not register with mgmt "
                     f"within {WAIT_SECONDS:.0f}s")
        time.sleep(POLL_INTERVAL)

    powered_down = False
    if state == "configured":
        current = info[0:6]
        if current == target:
            print(f"hci{index}: address already {fmt_addr(target)}, nothing to do")
            return
        print(f"hci{index}: configured, current address {fmt_addr(current)}")
        (settings,) = struct.unpack_from("<I", info, 13)
        if settings & 1:  # powered — Set Public Address needs it off
            set_powered(s, index, False)
            powered_down = True
    else:
        # Read Config Info reply: manufacturer(2), supported(4), missing(4).
        (missing,) = struct.unpack_from("<I", info, 6)
        note = "" if missing & OPTION_PUBLIC_ADDRESS else \
            " (public address not listed as missing — setting anyway)"
        print(f"hci{index}: unconfigured, needs address{note}")

    status, _ = command(s, OP_SET_PUBLIC_ADDRESS, index, target)
    if status != 0:
        sys.exit(f"hci{index}: Set Public Address failed (status {status:#04x})")
    print(f"hci{index}: public address set to {fmt_addr(target)}")

    # Only undo a power-down we did ourselves (manual-recovery path); at
    # boot the controller is unconfigured and bluetoothd handles power-on.
    if powered_down:
        set_powered(s, index, True)
        print(f"hci{index}: powered back on")


if __name__ == "__main__":
    main()
