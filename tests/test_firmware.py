import struct
import unittest

import _path  # noqa: F401
import firmware

# pmic_read_adc as returned by the firmware of the van's Raspberry Pi 5 (2026-11-20)
PMIC_ALL = """\
3V7_WL_SW_A current(0)=0.05855580A
   3V3_SYS_A current(1)=0.20299340A
   1V8_SYS_A current(2)=0.16883590A
  VDD_CORE_A current(7)=0.66082000A
      HDMI_A current(22)=0.01782660A
 3V7_WL_SW_V volt(8)=3.72668700V
  VDD_CORE_V volt(15)=0.75052430V
      HDMI_V volt(23)=5.33990000V
     EXT5V_V volt(24)=5.35329900V
      BATT_V volt(25)=0.0
"""


class FakeVcio(object):
    """Records the mailbox requests and answers like the firmware."""

    def __init__(self, throttled=0x50000, gencmd_out='', gencmd_err=0, refuse=False):
        self.requests = []
        self.throttled = throttled
        self.gencmd_out = gencmd_out
        self.gencmd_err = gencmd_err
        self.refuse = refuse
        self.opened = 0

    def open(self, path):
        self.opened += 1
        return 42

    def ioctl(self, fd, request, buf, mutate):
        assert request == firmware.ioctl_property()
        self.requests.append(list(buf))
        buf[1] = 0x80000001 if self.refuse else firmware.RESPONSE_OK
        if buf[2] == firmware.TAG_GET_THROTTLED:
            buf[5] = self.throttled
        elif buf[2] == firmware.TAG_GENCMD:
            buf[5] = self.gencmd_err
            raw = bytearray(buf.tobytes())
            out = self.gencmd_out.encode() + b'\0'
            raw[24:24 + len(out)] = out
            buf[:] = type(buf)('I', bytes(raw))

    def mailbox(self):
        return firmware.Mailbox(opener=self.open, ioctl=self.ioctl)


class ParseTests(unittest.TestCase):
    def test_pmic_all_channels(self):
        adc = firmware.parse_pmic_adc(PMIC_ALL)
        self.assertAlmostEqual(adc['EXT5V_V'], 5.353299)
        self.assertAlmostEqual(adc['VDD_CORE_A'], 0.66082)
        self.assertEqual(adc['BATT_V'], 0.0)
        self.assertEqual(len(adc), 10)

    def test_pmic_single_channel_and_garbage(self):
        self.assertEqual(firmware.parse_pmic_adc('EXT5V_V volt(24)=5.35464000V'), {'EXT5V_V': 5.35464})
        self.assertEqual(firmware.parse_pmic_adc('error=2 error_msg="Invalid arguments"'), {})
        self.assertEqual(firmware.parse_pmic_adc(None), {})

    def test_numbers(self):
        self.assertEqual(firmware.parse_number("temp=40.5'C"), 40.5)
        self.assertEqual(firmware.parse_number('volt=0.7500V'), 0.75)
        self.assertEqual(firmware.parse_number('frequency(0)=1500022656'), 1500022656.0)
        self.assertEqual(firmware.parse_number("temp=-3.2'C"), -3.2)
        self.assertIsNone(firmware.parse_number('error_msg="Invalid arguments"'))
        self.assertIsNone(firmware.parse_number(None))

    def test_version(self):
        text = ('2026/05/11 12:20:02 \n'
                'Copyright (c) 2012 Broadcom\n'
                'version 66f33f7e (release) (embedded)\n')
        self.assertEqual(firmware.parse_version(text), {'date': '2026/05/11 12:20:02', 'version': '66f33f7e'})
        self.assertEqual(firmware.parse_version(''), {'date': None, 'version': None})

    def test_ioctl_number_64bit(self):
        if struct.calcsize('P') == 8:
            self.assertEqual(firmware.ioctl_property(), 0xC0086400)   # value used on the van


class MailboxTests(unittest.TestCase):
    def test_get_throttled_clears_nothing(self):
        # The kernel rpi_volt driver needs the sticky bits: our request must carry a clear mask of 0
        vcio = FakeVcio(throttled=0x50000)
        self.assertEqual(vcio.mailbox().get_throttled(), 0x50000)
        req = vcio.requests[0]
        self.assertEqual(req[2], firmware.TAG_GET_THROTTLED)
        self.assertEqual(req[5], 0)
        self.assertEqual(req[0], len(req) * 4)

    def test_gencmd(self):
        vcio = FakeVcio(gencmd_out='EXT5V_V volt(24)=5.35464000V')
        out = vcio.mailbox().gencmd('pmic_read_adc EXT5V_V')
        self.assertEqual(out, 'EXT5V_V volt(24)=5.35464000V')
        req = vcio.requests[0]
        self.assertEqual(req[2], firmware.TAG_GENCMD)
        self.assertEqual(req[3], firmware.GENCMD_MAX)
        self.assertEqual(req[0], len(req) * 4)
        sent = struct.pack('=%dI' % len(req), *req)[24:].split(b'\0', 1)[0]
        self.assertEqual(sent, b'pmic_read_adc EXT5V_V')

    def test_gencmd_error_and_refusal(self):
        with self.assertRaises(firmware.FirmwareError):
            FakeVcio(gencmd_err=2).mailbox().gencmd('pmic_read_adc NOPE')
        with self.assertRaises(firmware.FirmwareError):
            FakeVcio(refuse=True).mailbox().get_throttled()

    def test_reopens_after_ioctl_error(self):
        vcio = FakeVcio()
        calls = []

        def failing(fd, request, buf, mutate):
            calls.append(1)
            if len(calls) == 1:
                raise OSError(5, 'EIO')
            vcio.ioctl(fd, request, buf, mutate)
        mb = firmware.Mailbox(opener=vcio.open, ioctl=failing)
        with self.assertRaises(OSError):
            mb.get_throttled()
        self.assertIsNone(mb.fd)
        mb.get_throttled()
        self.assertEqual(vcio.opened, 2)


if __name__ == '__main__':
    unittest.main()
