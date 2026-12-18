import unittest

import _path  # noqa: F401
import fake_pi
import sources


class SourcesTests(unittest.TestCase):
    def setUp(self):
        self.pi = fake_pi.FakePi()
        self.addCleanup(self.pi.cleanup)
        self.src = self.pi.sources()

    # ------------------------------------------------------------------ power ----

    def test_fast_power_readings(self):
        self.assertEqual(self.src.undervoltage_alarm(), 0)
        self.pi.write('sys/class/hwmon/hwmon3/in0_lcrit_alarm', '1')
        self.assertEqual(self.src.undervoltage_alarm(), 1)
        self.pi.mailbox.throttled = 0x50005
        self.assertEqual(self.src.throttled(), 0x50005)
        self.assertEqual(self.src.supply_voltage(), 5.368)

    def test_pmic_and_rtc(self):
        adc = self.src.pmic_adc()
        self.assertAlmostEqual(adc['EXT5V_V'], 5.3667)
        self.assertEqual(adc['BATT_V'], 0.0)
        # microvolts: 2564 uV = no battery (BATT_V says the same)
        self.assertEqual(self.src.rtc(), {'battery_voltage': 0.003, 'battery_present': False, 'charging_voltage': 0.0})
        self.pi.write('sys/class/rtc/rtc0/battery_voltage', '3012000')
        self.assertEqual(self.src.rtc()['battery_present'], True)

    def test_kernel_undervoltage(self):
        count, last = self.src.kernel_undervoltage()
        self.assertEqual(count, 2)                  # the "not an ..." line does not end with it
        self.assertEqual(last, 95.5)
        self.pi.kmsg = []
        self.assertEqual(self.src.kernel_undervoltage(), (0, None))

    def test_power_supply(self):
        self.assertEqual(self.src.power_supply(), {
            'max_current': 5.0, 'usb_current_limit_high': 1, 'usb_over_current_at_boot': 0,
            'sd_over_current_at_boot': 0, 'reset_event': 0,
            'pd_offers': [{'type': 'fixed', 'voltage': 5.0, 'max_current': 5.0}]})

    # ---------------------------------------------------------------- thermal ----

    def test_temperatures(self):
        self.assertEqual(self.src.cpu_temperature(), 43.5)
        self.assertEqual(self.src.pmic_temperature(), 40.5)
        self.assertEqual(self.src.rp1_temperature(), 51.4)
        self.assertIsNone(self.src.nvme_temperature())
        self.assertIsNone(self.src.fan())
        self.assertEqual(self.src.onewire(), [{'id': '28-00000036c9eb', 'family': '28', 'temperature': 16.0}])

    def test_fan_when_present(self):
        self.pi.write('sys/class/hwmon/hwmon4/name', 'pwmfan')
        self.pi.write('sys/class/hwmon/hwmon4/fan1_input', '2950')
        self.pi.write('sys/class/hwmon/hwmon4/pwm1', '128')
        self.assertEqual(self.src.fan(), {'rpm': 2950, 'pwm_percent': 50.2})

    def test_onewire_sensor_unreadable(self):
        self.pi.remove('sys/bus/w1/devices/28-00000036c9eb/temperature')
        self.pi.write('sys/bus/w1/devices/28-00000036c9eb/temperature', '')
        self.assertEqual(self.src.onewire()[0]['temperature'], None)

    # -------------------------------------------------------------- CPU / mem ----

    def test_cpu_memory_storage(self):
        self.assertEqual(self.src.cpu_frequency(), {'current_mhz': 1500.0, 'max_mhz': 2400.0, 'governor': 'ondemand'})
        busy, total = self.src.cpu_times()
        self.assertEqual(total, 14460 + 10528 + 943720 + 2667 + 7955 + 617)
        self.assertEqual(total - busy, 943720 + 2667)
        self.assertEqual(self.src.cpu_count(), 4)
        self.assertEqual(self.src.load_average(), [0.93, 0.96, 0.94])
        self.assertEqual(self.src.memory(), {'total_mb': 8062, 'available_mb': 7128, 'used_mb': 934,
                                             'used_percent': 11.6})
        self.assertEqual(self.src.filesystem('/data'), {'total_mb': 10571, 'free_mb': 9954, 'free_percent': 94.2})
        self.assertIsNone(self.src.filesystem('/nope'))
        self.assertEqual(self.src.sd_card(), {'name': 'SN32G', 'type': 'SD', 'manufacturer': 'SanDisk',
                                              'oem_id': '0x5344', 'date': '09/2022', 'size_gb': 31.9})
        self.assertEqual(self.src.written_mb(), 70.7)

    # --------------------------------------------------------------- hardware ----

    def test_identity_and_software(self):
        self.assertEqual(self.src.model(), 'Raspberry Pi 5 Model B Rev 1.1')
        self.assertEqual(self.src.serial(), 'f8222caaf6317d6e')
        self.assertEqual(self.src.revision(), 0xd04171)
        self.assertEqual(self.src.firmware_version(), {'date': '2026/05/11 12:20:02', 'version': '66f33f7e'})
        self.assertEqual(self.src.bootloader(), {
            'version': '66f33f7e', 'build_time': 1778498402, 'update_time': None, 'boot_mode': 'SD card',
            'reset_register': '0x1000', 'reset_reason': 'power-on'})
        self.assertEqual(self.src.venus(), {'version': 'v3.85', 'build': '20261022164917',
                                            'image_type': 'large', 'machine': 'raspberrypi5'})
        self.assertEqual(self.src.kernel(), '6.12.25-rpi-venus-2')
        self.assertEqual(self.src.uptime(), 2458.67)
        self.assertEqual(self.src.boot_time(), 1795359096)
        self.assertEqual(self.src.boot_id(), '67a8fa5d-4f40-4afe-8990-93d4f76c1464')

    def test_revision_from_cpuinfo(self):
        self.pi.remove('proc/device-tree/system')
        self.assertEqual(self.src.revision(), 0xd04171)

    def test_usb_devices(self):
        self.assertEqual(self.src.usb_devices(), [
            {'port': '1-1', 'id': '1546:01a7', 'name': 'u-blox AG - www.u-blox.com u-blox 7 - GPS/GNSS Receiver',
             'speed_mbps': 12.0},
            {'port': '1-2.1', 'id': '1a86:7523', 'name': 'USB Serial', 'speed_mbps': 12.0}])

    # ------------------------------------------------------------- robustness ----

    def test_everything_missing(self):
        """Another machine (or a firmware that refuses): every reading is None, nothing raises."""
        empty = fake_pi.FakePi(files={})
        self.addCleanup(empty.cleanup)
        empty.mailbox.broken = True
        empty.statvfs = {}
        src = empty.sources()
        with self.assertLogs('rpimonitor.sources', 'WARNING'):
            for name in ('undervoltage_alarm', 'throttled', 'supply_voltage', 'pmic_adc', 'rtc',
                         'cpu_temperature', 'pmic_temperature', 'rp1_temperature', 'nvme_temperature', 'fan',
                         'cpu_frequency', 'cpu_times', 'cpu_count', 'load_average', 'memory', 'sd_card',
                         'written_mb', 'model', 'serial', 'revision', 'firmware_version', 'bootloader',
                         'power_supply', 'venus', 'kernel', 'uptime', 'boot_time', 'boot_id'):
                self.assertIsNone(getattr(src, name)(), name)
            self.assertIsNone(src.filesystem('/data'))
            self.assertEqual(src.onewire(), [])
            self.assertEqual(src.usb_devices(), [])

    def test_warns_once_then_recovers(self):
        self.pi.mailbox.broken = True
        with self.assertLogs('rpimonitor.sources', 'WARNING') as logs:
            self.src.supply_voltage()
            self.src.supply_voltage()
        self.assertEqual(len(logs.records), 1)
        self.pi.mailbox.broken = False
        with self.assertLogs('rpimonitor.sources', 'INFO'):
            self.assertEqual(self.src.supply_voltage(), 5.368)

    def test_kmsg_records_reads_a_real_file(self):
        # /dev/kmsg gives one record per read; a regular file gives everything at once
        path = self.pi.root + '/kmsg'
        with open(path, 'wb') as f:
            f.write(b'2,1,5000000,-;hwmon hwmon3: Undervoltage detected!')
        self.assertEqual(sources.kernel_undervoltage(sources.kmsg_records(path)), (1, 5.0))


if __name__ == '__main__':
    unittest.main()
