import struct
import unittest

import _path  # noqa: F401
import decoders


class RevisionTests(unittest.TestCase):
    def test_van_pi5(self):
        self.assertEqual(decoders.decode_revision(0x00d04171), {
            'type': '5', 'product_name': 'Raspberry Pi 5', 'revision': '1.1', 'processor': 'BCM2712',
            'manufacturer': 'Sony UK', 'memory_mb': 8192})

    def test_other_boards(self):
        self.assertEqual(decoders.decode_revision(0xc03114)['product_name'], 'Raspberry Pi 4 Model B')
        self.assertEqual(decoders.decode_revision(0xc03114)['memory_mb'], 4096)
        self.assertEqual(decoders.decode_revision(0xa02082)['product_name'], 'Raspberry Pi 3 Model B')

    def test_old_style_and_unknown(self):
        self.assertIsNone(decoders.decode_revision(0x0010))      # old-style code
        self.assertIsNone(decoders.decode_revision(None))
        unknown = decoders.decode_revision(0x00d047f1)           # type 0x7f
        self.assertEqual(unknown['type'], '0x7f')
        self.assertIsNone(unknown['product_name'])


class ThrottledTests(unittest.TestCase):
    def test_flags(self):
        self.assertEqual(decoders.throttled_flags(0), {
            'under_voltage': False, 'arm_frequency_capped': False, 'throttled': False,
            'soft_temperature_limit': False})
        value = 0x50005             # under-voltage + throttled now and since the last clear
        self.assertEqual(decoders.throttled_current(value), 0x5)
        self.assertEqual(decoders.throttled_sticky(value), 0x5)
        flags = decoders.throttled_flags(decoders.throttled_current(value))
        self.assertTrue(flags['under_voltage'] and flags['throttled'])
        self.assertFalse(flags['arm_frequency_capped'] or flags['soft_temperature_limit'])
        self.assertTrue(decoders.throttled_flags(decoders.throttled_sticky(0x80000))['soft_temperature_limit'])


class BootTests(unittest.TestCase):
    def test_boot_mode(self):
        self.assertEqual(decoders.boot_mode_text(1), 'SD card')
        self.assertEqual(decoders.boot_mode_text(6), 'NVMe')
        self.assertEqual(decoders.boot_mode_text(0x22), 'unknown (0x22)')
        self.assertIsNone(decoders.boot_mode_text(None))

    def test_reset_reason(self):
        self.assertEqual(decoders.reset_reason(0x1000), 'power-on')     # read after a power cut
        self.assertEqual(decoders.reset_reason(0x40), 'watchdog')
        self.assertEqual(decoders.reset_reason(0x1040), 'watchdog')     # watchdog wins
        self.assertEqual(decoders.reset_reason(0x1020), 'watchdog')     # read after a reboot from Venus OS
        self.assertEqual(decoders.reset_reason(0x10), 'watchdog')
        self.assertEqual(decoders.reset_reason(0), 'unknown')
        self.assertIsNone(decoders.reset_reason(None))


class PdoTests(unittest.TestCase):
    def test_van_supply(self):
        raw = struct.pack('>I', 0x3e0191f4) + b'\0' * 24
        self.assertEqual(decoders.decode_pdos(raw), [{'type': 'fixed', 'voltage': 5.0, 'max_current': 5.0}])

    def test_usual_charger(self):
        fixed_9v_3a = (0 << 30) | (180 << 10) | 300
        pps = (3 << 30) | (110 << 17) | (33 << 8) | 60          # 3.3-11 V, 3 A
        battery = (1 << 30) | 1234
        raw = b''.join(struct.pack('>I', p) for p in (fixed_9v_3a, pps, battery))
        self.assertEqual(decoders.decode_pdos(raw), [
            {'type': 'fixed', 'voltage': 9.0, 'max_current': 3.0},
            {'type': 'pps', 'min_voltage': 3.3, 'max_voltage': 11.0, 'max_current': 3.0},
            {'type': 'other', 'raw': '0x%08x' % battery}])

    def test_missing(self):
        self.assertEqual(decoders.decode_pdos(None), [])
        self.assertEqual(decoders.decode_pdos(b'\0\0\0\0\0\0'), [])


class PmicTests(unittest.TestCase):
    def test_rails_and_power(self):
        rails = decoders.pmic_rails({'VDD_CORE_V': 0.75, 'VDD_CORE_A': 0.6, 'EXT5V_V': 5.36, 'BATT_V': 0.0,
                                     '3V3_SYS_V': 3.3, '3V3_SYS_A': 0.2})
        self.assertEqual(rails['VDD_CORE'], {'voltage': 0.75, 'current': 0.6, 'power': 0.45})
        self.assertEqual(rails['EXT5V'], {'voltage': 5.36})              # no current channel
        self.assertEqual(decoders.pmic_rails({'X_V': 3.3123456, 'X_A': 0.123456789})['X'],
                         {'voltage': 3.312, 'current': 0.1235, 'power': 0.4089})
        self.assertAlmostEqual(decoders.pmic_power(rails), 1.11)
        self.assertIsNone(decoders.pmic_power({}))
        self.assertEqual(decoders.pmic_rails(None), {})

    def test_sd_manufacturer(self):
        self.assertEqual(decoders.sd_manufacturer(0x03), 'SanDisk')
        self.assertEqual(decoders.sd_manufacturer(0x99), '0x99')
        self.assertIsNone(decoders.sd_manufacturer(None))


if __name__ == '__main__':
    unittest.main()
