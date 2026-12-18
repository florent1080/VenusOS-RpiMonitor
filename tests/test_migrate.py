import json
import os
import unittest

import _path  # noqa: F401
import migrate
import rpi_device
from test_rpi_device import DeviceTestBase

BOOT = '67a8fa5d-4f40-4afe-8990-93d4f76c1464'          # boot_id of the fake Pi


class PiPowerCountsTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.path = os.path.join(tempfile.mkdtemp(prefix='rpimon-mig-'), 'pi-power.json')

    def write(self, data):
        with open(self.path, 'w', encoding='utf-8') as f:
            f.write(data if isinstance(data, str) else json.dumps(data))

    def test_same_boot(self):
        self.write({'boot_id': BOOT, 'boots': 3, 'abrupt_shutdowns': 2, 'uv_events': 5, 'uv_events_boot': 1,
                    'last_abrupt_seen': 1795356536.1})
        self.assertEqual(migrate.pipower_counts(self.path, BOOT),
                         {'uv_total': 4, 'abrupt': 2, 'boots': 2, 'last_abrupt_seen': 1795356536.1})

    def test_other_boot(self):
        self.write({'boot_id': 'old', 'boots': 3, 'abrupt_shutdowns': 2, 'uv_events': 5, 'uv_events_boot': 1})
        self.assertEqual(migrate.pipower_counts(self.path, BOOT),
                         {'uv_total': 5, 'abrupt': 2, 'boots': 3, 'last_abrupt_seen': None})

    def test_missing_or_bad(self):
        self.assertIsNone(migrate.pipower_counts(self.path, BOOT))
        self.write('{"boots": ')
        self.assertIsNone(migrate.pipower_counts(self.path, BOOT))
        self.write({'boots': -4, 'uv_events': 'x', 'abrupt_shutdowns': True})
        self.assertEqual(migrate.pipower_counts(self.path, BOOT),
                         {'uv_total': 0, 'abrupt': 0, 'boots': 0, 'last_abrupt_seen': None})

    def test_old_onewire_group(self):
        self.assertEqual(migrate.old_onewire_settings('28-00000036c9eb'), '/Settings/Temperature/00000036c9eb')


class DeviceMigrationTests(DeviceTestBase):
    def old_packages(self):
        state = os.path.join(self.dir, 'pi-power.json')
        with open(state, 'w', encoding='utf-8') as f:
            json.dump({'boot_id': BOOT, 'boots': 3, 'abrupt_shutdowns': 2, 'uv_events': 5, 'uv_events_boot': 1,
                       'last_abrupt_seen': 1795356536.1, 'clean_stop': False}, f)
        s = self.bus.settings
        s['/Settings/Devices/pi_power/ClassAndVrmInstance'] = 'switch:101'
        s['/Settings/Devices/pi_power/CustomName'] = ''
        s['/Settings/Devices/pi_power/GenericInput/supply/Group'] = ''
        s['/Settings/Temperature/1/TemperatureType'] = 3
        s['/Settings/Temperature/1/CustomName'] = 'Pi CPU'
        return state

    def test_takes_over_everything_once(self):
        state = self.old_packages()
        self.bus.delay_signals = True                                         # like velib 3.85
        dev, svc = self.started()
        self.bus.deliver_signals()
        # PiPower: 3 boots - this one (counted by RpiMonitor) ; 5 under-voltages - this boot's (kernel log: 2)
        self.assertEqual(self.setting('Counters/Boots'), 3)
        self.assertEqual(self.setting('Counters/AbruptShutdowns'), 2)
        self.assertEqual(self.setting('Counters/UnderVoltages'), 4 + 2)
        self.assertEqual(svc['/GenericInput/uv_total/Value'], 6)
        self.assertEqual(svc['/Pi/Boot/LastAbruptLoss'], 1795356536)
        self.assertFalse(os.path.exists(state))
        self.assertTrue(os.path.exists(state + '.migrated'))
        self.assertFalse(any(p.startswith('/Settings/Devices/pi_power/') for p in self.bus.settings))
        # VenusOS-TemperatureService (CPU)
        self.assertEqual((svc['/TemperatureType'], svc['/CustomName']), (3, 'Pi CPU'))
        self.assertFalse(any(p.startswith('/Settings/Temperature/1/') for p in self.bus.settings))
        self.assertEqual(self.setting('TemperatureType'), 3)
        # a restart (same boot) takes nothing over again
        dev.stop()
        with open(state, 'w', encoding='utf-8') as f:
            json.dump({'boot_id': BOOT, 'boots': 9, 'uv_events': 9}, f)
        dev, svc = self.started()
        self.bus.deliver_signals()
        self.assertEqual((self.setting('Counters/Boots'), self.setting('Counters/UnderVoltages')), (3, 6))

    def test_nothing_to_take_over(self):
        dev, svc = self.started()
        self.assertEqual(self.setting('Counters/Boots'), 1)
        self.assertEqual(svc['/CustomName'], 'Raspberry Pi 5')
        self.assertTrue(dev.runstate['migrated'])

    def test_old_cpu_name_empty_keeps_ours(self):
        self.bus.settings['/Settings/Temperature/1/TemperatureType'] = 2
        self.bus.settings['/Settings/Temperature/1/CustomName'] = ''
        dev, svc = self.started()
        self.assertEqual(svc['/CustomName'], 'Raspberry Pi 5')


if __name__ == '__main__':
    unittest.main()
