import json
import unittest

import _path  # noqa: F401
import collector
import fake_pi


class Clock(object):
    def __init__(self, t=1795362000.0):
        self.t = t

    def __call__(self):
        return self.t


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.pi = fake_pi.FakePi()
        self.addCleanup(self.pi.cleanup)
        self.clock = Clock()
        self.mono = Clock(1000.0)
        self.col = collector.Collector(self.pi.sources(), clock=self.clock, monotonic=self.mono)

    def set_alarm(self, value):
        self.pi.write('sys/class/hwmon/hwmon3/in0_lcrit_alarm', str(value))

    def test_snapshot_is_json_and_complete(self):
        self.col.sample()
        snap = self.col.snapshot()
        json.dumps(snap)
        self.assertEqual(snap['identity'], {'product_name': 'Raspberry Pi 5',
                                            'model': 'Raspberry Pi 5 Model B Rev 1.1', 'serial': 'f8222caaf6317d6e'})
        power = snap['power']
        self.assertEqual(power['undervoltage'], {'now': 0, 'events_since_boot': 2,
                                                 'last_event': 1795359096 + 96})     # boot + 95.5 s
        self.assertEqual(power['supply_voltage']['now'], 5.368)
        self.assertEqual(power['usb_limited'], 0)
        self.assertEqual(power['throttled']['raw'], '0x0')
        self.assertFalse(any(power['throttled']['now'].values()))
        self.assertAlmostEqual(power['pmic']['rails']['VDD_CORE']['power'], 0.443, places=3)
        self.assertEqual(power['rtc'], {'battery_voltage': 0.003, 'battery_present': False, 'charging_voltage': 0.0})
        self.assertEqual(snap['thermal']['cpu'], 43.5)
        self.assertEqual(snap['thermal']['onewire'][0]['temperature'], 16.0)
        self.assertEqual(snap['hardware']['board']['memory_mb'], 8192)
        self.assertEqual(snap['hardware']['board']['revision_code'], '0xd04171')
        self.assertEqual(snap['hardware']['bootloader']['reset_reason'], 'power-on')
        self.assertEqual(snap['software']['venus']['version'], 'v3.85')
        self.assertEqual(snap['storage']['data']['free_percent'], 94.2)
        self.assertEqual(snap['cpu']['count'], 4)
        self.assertEqual(snap['system']['boot_time'], 1795359096)

    def test_onewire_options(self):
        self.assertIsNone(self.col.snapshot(onewire=False)['thermal']['onewire'])
        given = [{'id': '28-x', 'family': '28', 'temperature': 20.0}]
        self.assertEqual(self.col.snapshot(onewire=given)['thermal']['onewire'], given)

    def test_undervoltage_edges_and_kernel_reconciliation(self):
        self.pi.kmsg = []
        self.assertFalse(self.col.sample())                 # first reading: a state, not an edge
        self.set_alarm(1)
        self.clock.t += 10
        self.assertTrue(self.col.sample())                  # rising edge
        self.assertEqual(self.col.uv_boot, 1)
        self.assertEqual(self.col.uv_last, self.clock.t)
        self.assertFalse(self.col.sample())                 # still on: nothing new
        self.set_alarm(0)
        self.assertTrue(self.col.sample())                  # falling edge: changed, not counted
        self.assertEqual(self.col.uv_boot, 1)
        # the kernel logged the same event: no double count
        self.pi.kmsg = [b'2,1,95500000,-;hwmon hwmon3: Undervoltage detected!']
        self.col.check_kernel(force=True)
        self.assertEqual(self.col.uv_boot, 1)
        # it also logged earlier ones (early boot, before the collector): taken
        self.pi.kmsg = [b'2,1,4000000,-;hwmon hwmon3: Undervoltage detected!'] * 3
        self.col.check_kernel(force=True)
        self.assertEqual(self.col.uv_boot, 3)

    def test_kernel_check_interval(self):
        self.col.check_kernel()
        self.assertEqual(self.col.uv_boot, 2)
        self.pi.kmsg = self.pi.kmsg * 2
        self.mono.t += 100
        self.col.check_kernel()
        self.assertEqual(self.col.uv_boot, 2)               # too early
        self.mono.t += 200
        self.col.check_kernel()
        self.assertEqual(self.col.uv_boot, 4)

    def test_throttled_flags_accumulate(self):
        self.pi.mailbox.throttled = 0x40000                 # throttled in the last 2 s (sticky only)
        self.col.sample()
        self.pi.mailbox.throttled = 0x8                     # soft temperature limit now
        self.col.sample()
        self.pi.mailbox.throttled = 0
        self.col.sample()
        snap = self.col.snapshot(onewire=False)
        self.assertFalse(any(snap['power']['throttled']['now'].values()))
        self.assertEqual(snap['power']['throttled']['since_start'], {
            'under_voltage': False, 'arm_frequency_capped': False, 'throttled': True,
            'soft_temperature_limit': True})

    def test_supply_minimum_window(self):
        answers = self.pi.mailbox.answers
        for volts in ('5.30', '5.12', '5.25'):
            answers['pmic_read_adc EXT5V_V'] = 'EXT5V_V volt(24)=%sV' % volts
            self.col.sample()
        snap = self.col.snapshot(onewire=False)
        self.assertEqual(snap['power']['supply_voltage']['now'], 5.25)
        self.assertEqual(snap['power']['supply_voltage']['min'], 5.12)
        self.assertIsNone(self.col.supply_min)              # a new window starts
        self.assertEqual(self.col.snapshot(onewire=False)['power']['supply_voltage']['min'], 5.25)

    def test_cpu_usage_between_snapshots(self):
        self.assertIsNone(self.col.snapshot(onewire=False)['cpu']['usage_percent'])     # no time elapsed
        self.pi.write('proc/stat', 'cpu  14560 0 10528 943820 2667 7955 617 0 0 0\nbtime 1795359096\n')
        self.assertEqual(self.col.snapshot(onewire=False)['cpu']['usage_percent'], 50.0)

    def test_usb_limited_fallbacks(self):
        self.pi.write('proc/device-tree/chosen/power/usb_max_current_enable', b'\0\0\0\0')
        col = collector.Collector(self.pi.sources())
        self.assertEqual(col.snapshot(onewire=False)['power']['usb_limited'], 1)
        self.pi.remove('proc/device-tree/chosen/power/usb_max_current_enable')
        col = collector.Collector(self.pi.sources())
        self.assertEqual(col.snapshot(onewire=False)['power']['usb_limited'], 0)     # 5 A supply

    def test_rtc_from_pmic_without_driver(self):
        self.pi.remove('sys/class/rtc')
        snap = self.col.snapshot(onewire=False)
        self.assertEqual(snap['power']['rtc'], {'battery_voltage': 0.0, 'battery_present': False,
                                                'charging_voltage': None})

    def test_static_read_once(self):
        self.col.snapshot(onewire=False)
        self.col.snapshot(onewire=False)
        self.assertEqual(self.pi.mailbox.calls.count('version'), 1)

    def test_nothing_available(self):
        empty = fake_pi.FakePi(files={})
        self.addCleanup(empty.cleanup)
        empty.mailbox.broken = True
        empty.statvfs = {}
        col = collector.Collector(empty.sources())
        with self.assertLogs('rpimonitor.sources', 'WARNING'):
            col.sample()
            snap = col.snapshot()
        json.dumps(snap)
        self.assertEqual(snap['identity']['product_name'], 'Raspberry Pi')
        self.assertIsNone(snap['power']['undervoltage']['now'])
        self.assertIsNone(snap['power']['usb_limited'])
        self.assertIsNone(snap['thermal']['cpu'])


if __name__ == '__main__':
    unittest.main()
