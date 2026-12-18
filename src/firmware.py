"""Raspberry Pi firmware queries through the VideoCore mailbox (/dev/vcio).

Venus OS does not ship vcgencmd. These are the requests vcgencmd and vcmailbox
(github.com/raspberrypi/utils) send, through the same ioctl:

  - GET_THROTTLED (tag 0x00030046), sent with a clear mask of 0, so it clears nothing.
    The kernel driver rpi_volt (drivers/hwmon/raspberrypi-hwmon.c) polls the same tag every
    2 s with the mask 0xffff: it clears the sticky bits (16-19) and turns bit 16 into its
    in0_lcrit_alarm and its "Undervoltage detected!" messages. Clearing bits here would
    hide under-voltages from it.
  - GET_GENCMD_RESULT (tag 0x00030080): runs a vcgencmd command (pmic_read_adc, version,
    measure_temp pmic...). The commands this firmware accepts are listed by `commands`.
"""

import array
import re
import struct

DEVICE = '/dev/vcio'
TAG_GET_THROTTLED = 0x00030046
TAG_GENCMD = 0x00030080
GENCMD_MAX = 1024            # response buffer of vcgencmd (MAX_STRING)
RESPONSE_OK = 0x80000000


class FirmwareError(Exception):
    pass


def ioctl_property():
    """_IOWR(100, 0, char *): the size field is the size of a pointer (8 on Venus OS aarch64)."""
    return (3 << 30) | (struct.calcsize('P') << 16) | (100 << 8)


# ---------------------------------------------------------------- output parsers ----

# the unit is missing on a zero reading ("BATT_V volt(25)=0.0")
_ADC_LINE = re.compile(r'^\s*(\S+)\s+(?:volt|current)\(\d+\)=(-?[0-9.]+)[VA]?\s*$', re.M)


def parse_pmic_adc(text):
    """Output of `pmic_read_adc [NAME]` -> {'EXT5V_V': 5.35, 'VDD_CORE_A': 0.66, ...}."""
    out = {}
    for name, value in _ADC_LINE.findall(text or ''):
        try:
            out[name] = float(value)
        except ValueError:
            continue
    return out


_NUMBER = re.compile(r'=\s*(-?[0-9]+(?:\.[0-9]+)?)')


def parse_number(text):
    """"temp=40.5'C", "volt=0.7500V", "frequency(0)=1500022656" -> float, None if absent."""
    match = _NUMBER.search(text or '')
    return float(match.group(1)) if match else None


def parse_version(text):
    """Output of `version`:
        2026/05/11 12:20:02
        Copyright (c) 2012 Broadcom
        version 66f33f7e (release) (embedded)
    -> {'date': '2026/05/11 12:20:02', 'version': '66f33f7e'} (None for what is missing)."""
    lines = [line.strip() for line in (text or '').splitlines() if line.strip()]
    date = lines[0] if lines and re.match(r'^\d{4}/\d{2}/\d{2}', lines[0]) else None
    version = None
    for line in lines:
        match = re.match(r'^version\s+([0-9a-fA-F]+)', line)
        if match:
            version = match.group(1)
            break
    return {'date': date, 'version': version}


# ---------------------------------------------------------------------- mailbox ----

class Mailbox(object):
    """One open file descriptor on /dev/vcio, reopened after an error."""

    def __init__(self, path=DEVICE, opener=None, ioctl=None):
        self.path = path
        self.fd = None
        # injected by the tests
        self._open = opener
        self._ioctl = ioctl

    def close(self):
        if self.fd is not None:
            import os
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None

    def _call(self, words):
        buf = array.array('I', words)
        if self.fd is None:
            if self._open is not None:
                self.fd = self._open(self.path)
            else:
                import os
                self.fd = os.open(self.path, os.O_RDWR)
        ioctl = self._ioctl
        if ioctl is None:
            import fcntl
            ioctl = fcntl.ioctl
        try:
            ioctl(self.fd, ioctl_property(), buf, True)
        except OSError:
            self.close()
            raise
        if buf[1] != RESPONSE_OK:
            raise FirmwareError('mailbox request refused (0x%08x)' % buf[1])
        return buf

    def get_throttled(self):
        # buffer size, request, tag, value buffer size, request size, value = clear mask 0, end tag
        return self._call([7 * 4, 0, TAG_GET_THROTTLED, 4, 0, 0, 0])[5]

    def gencmd(self, command):
        """Runs a vcgencmd command; returns its text output."""
        raw = command.encode('ascii') + b'\0'
        if len(raw) > GENCMD_MAX:
            raise ValueError('command too long')
        words = 6 + GENCMD_MAX // 4 + 1
        header = struct.pack('=6I', words * 4, 0, TAG_GENCMD, GENCMD_MAX, 0, 0)
        payload = raw + b'\0' * (GENCMD_MAX - len(raw)) + struct.pack('=I', 0)
        init = array.array('I')
        init.frombytes(header + payload)
        buf = self._call(init)
        if buf[5] != 0:
            raise FirmwareError('%r: gencmd error %d' % (command, buf[5]))
        text = buf.tobytes()[24:24 + GENCMD_MAX].split(b'\0', 1)[0]
        return text.decode('ascii', 'replace')
