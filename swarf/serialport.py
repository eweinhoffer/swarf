# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Swarf contributors
"""USB serial ports with only Python's standard library (macOS and Linux)."""

import errno
import fcntl
import glob
import os
import re
import subprocess
import sys
import termios
import tty
from pathlib import Path

# Known USB IDs (vendor:product) for Othermill control boards.
KNOWN_IDS = {
    "1d50:606d": "TinyG v2 (older Othermill firmware)",
    "04d8:ec70": "Bantam Control Board (g2core)",
}

# Native USB ignores the baud rate, but 1200 baud reboots the board into its
# bootloader. Never use it.
BAUD = termios.B115200


def list_ports():
    """Return [{"path", "usb_id", "name"}] for likely CNC serial ports. Sends nothing."""
    ports = []
    if sys.platform == "darwin":
        paths = sorted(glob.glob("/dev/cu.usbmodem*") + glob.glob("/dev/cu.usbserial*"))
        try:
            usb = subprocess.run(["ioreg", "-p", "IOUSB", "-l", "-w", "0"],
                                 capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            usb = ""
        ids = {f"{int(v):04x}:{int(p):04x}" for v, p in
               zip(re.findall(r'"idVendor" = (\d+)', usb), re.findall(r'"idProduct" = (\d+)', usb))}
        known = [i for i in ids if i in KNOWN_IDS]
        for p in paths:
            usb_id = known[0] if len(known) == 1 else ""
            ports.append({"path": p, "usb_id": usb_id, "name": KNOWN_IDS.get(usb_id, "")})
    else:
        for p in sorted(glob.glob("/dev/ttyACM*") + glob.glob("/dev/ttyUSB*")):
            dev = Path("/sys/class/tty") / Path(p).name / "device" / ".."
            try:
                usb_id = f"{(dev / 'idVendor').read_text().strip()}:{(dev / 'idProduct').read_text().strip()}"
            except OSError:
                usb_id = ""
            ports.append({"path": p, "usb_id": usb_id, "name": KNOWN_IDS.get(usb_id, "")})
    return ports


def open_port(path):
    """Open a serial port raw and non-blocking, for this program only. Returns the fd.

    Raises PortError with a plain explanation if the port is missing, busy or not allowed.
    """
    try:
        fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError as e:
        raise PortError(_explain(path, e)) from e
    try:
        # Exclusive use: no second program can send commands to the machine meanwhile.
        fcntl.ioctl(fd, termios.TIOCEXCL)
    except OSError:
        pass
    try:
        tty.setraw(fd)
        attrs = termios.tcgetattr(fd)
        attrs[4] = attrs[5] = BAUD
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        termios.tcflush(fd, termios.TCIOFLUSH)
    except termios.error:
        pass  # a pseudo-terminal (the simulator) may not support every setting
    return fd


class PortError(OSError):
    """A serial port problem, explained for the person at the screen."""


def _explain(path, e):
    if e.errno == errno.EBUSY:
        return (f"{path} is in use by another program. Close other machine software (such as the "
                f"Bantam Tools app) and try again.")
    if e.errno in (errno.EACCES, errno.EPERM):
        hint = (" On Linux, add yourself to the 'dialout' group (sudo usermod -aG dialout $USER), "
                "then log out and back in.") if sys.platform.startswith("linux") else ""
        return f"Not allowed to open {path}.{hint}"
    if e.errno in (errno.ENOENT, errno.ENXIO, errno.ENODEV):
        return f"{path} isn't there. Check the USB cable and that the machine is on, then refresh."
    return f"Couldn't open {path}: {e.strerror or e}"
