import os
import shutil
import tempfile
import unittest

import _path  # noqa: F401
import collector
import controls
import fake_pi
import fake_velib
import rpi_device
import runstate


class Clock(object):
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class DeviceTestBase(unittest.TestCase):
    """Fake Pi, fake velib, fake scheduler; no tests of its own."""

    def setUp(self):
        self.pi = fake_pi.FakePi()
        self.addCleanup(self.pi.cleanup)
        self.dir = tempfile.mkdtemp(prefix='rpimon-dev-')
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.state_path = os.path.join(self.dir, 'rpi-monitor.json')
        self.bus = fake_velib.FakeBus()
        self.clock = Clock(1795362000.0)
        self.mono = Clock(1000.0)
        self.timers = []                    # (seconds, callback) given to the scheduler

    def device(self, boot_id=None):
        if boot_id:
            self.pi.write('proc/sys/kernel/random/boot_id', boot_id)
        col = collector.Collector(self.pi.sources(), clock=self.clock, monotonic=self.mono)
        dev = rpi_device.RpiDevice(col, runstate.RunState(self.state_path), bus=self.bus, clock=self.clock,
                                   vedbus_cls=fake_velib.FakeVeDbusService,
                                   settings_cls=fake_velib.FakeSettingsDevice,
                                   bus_factory=self.bus.connection,
                                   actions=controls.PiActions(root=self.pi.root),
                                   scheduler=lambda seconds, cb: self.timers.append((seconds, cb)),
                                   store=fake_velib.FakeStore(self.bus),
                                   pipower_state=os.path.join(self.dir, 'pi-power.json'))
        dev.begin()
        return dev

    def started(self, boot_id=None):
        self.bus.names.pop(rpi_device.SERVICE_NAME, None)          # the previous process has exited
        dev = self.device(boot_id)
        dev.connect()
        return dev, dev.svc

    def setting(self, name):
        return self.bus.settings[rpi_device.SETTINGS_ROOT + '/' + name]


class RpiDeviceTests(DeviceTestBase):
    # ------------------------------------------------------------------ publish ----

    def test_published_as_native_temperature_device(self):
        dev, svc = self.started()
        self.assertIn(rpi_device.SERVICE_NAME, self.bus.names)
        self.assertEqual(svc['/DeviceInstance'], 100)
        self.assertEqual(svc['/ProductName'], 'Raspberry Pi 5')
        self.assertEqual(svc['/CustomName'], 'Raspberry Pi 5')
        self.assertEqual(svc['/Temperature'], 43.5)
        self.assertEqual(svc['/Status'], 0)
        self.assertEqual(svc['/TemperatureType'], 2)
        self.assertEqual(svc['/Serial'], 'f8222caaf6317d6e')
        self.assertEqual(svc['/HardwareVersion'], '1.1')
        self.assertEqual(svc['/Connected'], 1)
        self.assertEqual(svc.gettext('/TemperatureType'), 'Generic')

    def test_indicators(self):
        dev, svc = self.started()
        self.assertEqual(svc['/GenericInput/supply/Value'], 5.368)
        self.assertEqual(svc['/GenericInput/undervoltage/Value'], 0)
        self.assertEqual(svc['/GenericInput/uv_boot/Value'], 2)              # from the kernel log
        self.assertEqual(svc['/GenericInput/uv_total/Value'], 2)
        self.assertEqual(svc['/GenericInput/usb_limited/Value'], 0)
        self.assertEqual(svc['/GenericInput/throttling/Value'], 0)
        self.assertEqual(svc['/GenericInput/abrupt/Value'], 0)
        self.assertEqual(svc['/GenericInput/cpu_temp/Value'], 43.5)
        self.assertEqual(svc['/GenericInput/pmic_temp/Value'], 40.5)
        self.assertNotIn('/GenericInput/fan/Value', svc.paths)               # no fan: no indicator
        self.assertNotIn('/GenericInput/nvme_temp/Value', svc.paths)
        self.assertNotIn(rpi_device.SETTINGS_ROOT + '/GenericInput/fan/Group', self.bus.settings)
        self.assertEqual(svc['/GenericInput/memory/Value'], 11.6)
        self.assertEqual(svc['/GenericInput/uptime/Value'], 0.7)
        self.assertEqual(svc['/GenericInput/supply/Settings/Group'], 'Pi power')
        self.assertEqual(svc['/GenericInput/cpu_temp/Settings/Group'], 'Pi temperatures')
        self.assertEqual(svc['/GenericInput/memory/Settings/Group'], 'Pi system')
        self.assertEqual(svc['/GenericInput/cpu_temp/Settings/Unit'], '/Temperature')
        self.assertEqual(svc['/GenericInput/throttling/Settings/Labels'][4], 'Under-voltage')
        self.assertEqual(svc['/GenericInput/supply/Settings/ValidTypes'], 1 << 2)
        self.assertEqual(svc['/GenericInput/uv_total/Settings/ShowUIInput'], 0)       # not in the pane by default

    def test_detail_paths(self):
        dev, svc = self.started()
        self.assertEqual(svc['/Pi/Supply/PdOffers'], '5V 5A')
        self.assertEqual(svc['/Pi/Supply/UsbCurrentLimitHigh'], 1)
        self.assertEqual(svc['/Pi/Throttled/Raw'], 0)
        self.assertEqual(svc['/Pi/Throttled/Now/UnderVoltage'], 0)
        self.assertEqual(svc['/Pi/Pmic/VDD_CORE/Voltage'], 0.752)
        self.assertEqual(svc['/Pi/Hardware/Memory'], 8192)
        self.assertEqual(svc['/Pi/Hardware/RtcBattery/Present'], 0)
        self.assertEqual(svc['/Pi/Hardware/Usb/Count'], 2)
        self.assertTrue(svc['/Pi/Hardware/Usb/Devices'].startswith('1-1 1546:01a7 u-blox'))
        self.assertEqual(svc['/Pi/Boot/ResetReason'], 'power-on')
        self.assertEqual(svc['/Pi/Boot/Count'], 1)
        self.assertIsNone(svc['/Pi/Boot/PreviousShutdown'])                  # first boot seen
        self.assertEqual(svc['/Pi/Software/Venus'], 'v3.85')
        self.assertEqual(svc['/Pi/UnderVoltage/LastTime'], 1795359096 + 96)
        self.assertEqual(svc.gettext('/Pi/UnderVoltage/LastTime'), '2026-11-22 14:53:12 UTC')
        for path, value in svc.paths.items():
            self.assertNotIsInstance(value, (bool, dict), path)               # D-Bus friendly

    def test_publish_updates_values(self):
        dev, svc = self.started()
        self.pi.write('sys/class/thermal/thermal_zone0/temp', '61234')
        self.pi.mailbox.throttled = 0x80008                                   # soft temperature limit
        dev.col.sample()
        dev.publish()
        self.assertEqual(svc['/Temperature'], 61.2)
        self.assertEqual(svc['/GenericInput/throttling/Value'], 1)
        self.assertEqual(svc['/GenericInput/throttling_boot/Value'], 1)
        self.assertEqual(svc.gettext('/GenericInput/throttling/Value'), 'Soft temp. limit')
        self.pi.mailbox.throttled = 0
        dev.col.sample()
        dev.publish()
        self.assertEqual(svc.gettext('/GenericInput/throttling/Value'), 'OK')

    def test_fan_and_nvme_when_present(self):
        self.pi.write('sys/class/hwmon/hwmon4/name', 'pwmfan')
        self.pi.write('sys/class/hwmon/hwmon4/fan1_input', '2950')
        self.pi.write('sys/class/hwmon/hwmon4/pwm1', '128')
        self.pi.write('sys/class/hwmon/hwmon5/name', 'nvme')
        self.pi.write('sys/class/hwmon/hwmon5/temp1_input', '38850')
        dev, svc = self.started()
        self.assertEqual(svc['/GenericInput/fan/Value'], 2950)
        self.assertEqual(svc['/GenericInput/nvme_temp/Value'], 38.9)
        self.assertEqual(svc['/GenericInput/fan/Settings/Group'], 'Pi temperatures')

    # ----------------------------------------------------------------- counters ----

    def test_undervoltage_counted_once_and_kept(self):
        dev, svc = self.started('b1')
        self.assertEqual(self.setting('Counters/UnderVoltages'), 2)
        self.pi.write('sys/class/hwmon/hwmon3/in0_lcrit_alarm', '1')
        self.assertTrue(dev.col.sample())
        dev.alarm_changed()
        self.assertEqual(svc['/GenericInput/undervoltage/Value'], 1)
        self.assertEqual(svc['/GenericInput/uv_boot/Value'], 3)
        self.assertEqual(self.setting('Counters/UnderVoltages'), 3)
        # the kernel logged it too: no double count at the heartbeat
        self.pi.kmsg.append(b'2,600,200000000,-;hwmon hwmon3: Undervoltage detected!')
        self.mono.t += 301
        dev.heartbeat()
        self.assertEqual(self.setting('Counters/UnderVoltages'), 3)
        # service restart within the same boot: nothing counted again
        dev.stop()
        dev2, svc2 = self.started('b1')
        self.assertEqual(self.setting('Counters/UnderVoltages'), 3)
        self.assertEqual(svc2['/GenericInput/uv_boot/Value'], 3)
        self.assertEqual(self.setting('Counters/Boots'), 1)

    def test_heartbeat_finds_missed_events(self):
        dev, svc = self.started()
        self.pi.kmsg += [b'2,700,300000000,-;hwmon hwmon3: Undervoltage detected!'] * 2
        self.mono.t += 301
        with self.assertLogs('rpimonitor.pi', 'WARNING'):
            dev.heartbeat()
        self.assertEqual(svc['/GenericInput/uv_boot/Value'], 4)
        self.assertEqual(self.setting('Counters/UnderVoltages'), 4)

    def test_clean_reboot_then_power_cut(self):
        dev, svc = self.started('b1')
        dev.stop()
        self.pi.kmsg = []
        self.clock.t += 3600
        dev, svc = self.started('b2')                                         # clean reboot
        self.assertEqual((self.setting('Counters/Boots'), self.setting('Counters/AbruptShutdowns')), (2, 0))
        self.assertEqual(svc['/Pi/Boot/PreviousShutdown'], 0)
        self.assertEqual(self.setting('Counters/UnderVoltages'), 2)          # b1's two, b2 has none
        dev.heartbeat()
        self.clock.t += 3600
        with self.assertLogs('rpimonitor.pi', 'WARNING'):
            dev, svc = self.started('b3')                                     # no stop(): power cut
        self.assertEqual((self.setting('Counters/Boots'), self.setting('Counters/AbruptShutdowns')), (3, 1))
        self.assertEqual(svc['/GenericInput/abrupt/Value'], 1)
        self.assertEqual(svc['/Pi/Boot/PreviousShutdown'], 1)
        self.assertEqual(svc['/Pi/Boot/LastAbruptLoss'], 1795362000 + 3600)

    def test_localsettings_late(self):
        self.bus.fail_settings = True
        dev = self.device('b1')
        with self.assertRaises(Exception):
            dev.connect()
        self.assertIsNone(dev.svc)
        # an under-voltage while waiting is counted once localsettings is there
        self.pi.write('sys/class/hwmon/hwmon3/in0_lcrit_alarm', '1')
        dev.col.sample()
        dev.alarm_changed()
        self.bus.fail_settings = False
        dev.connect()
        self.assertEqual(self.setting('Counters/UnderVoltages'), 3)
        self.assertEqual(self.setting('Counters/Boots'), 1)

    def test_counts_with_late_settings_signals(self):
        # velib 3.85: a setting read just after a write still gives the old value
        self.bus.delay_signals = True
        dev, svc = self.started()
        self.bus.deliver_signals()
        for _ in range(2):                                                   # two quick under-voltages
            self.pi.write('sys/class/hwmon/hwmon3/in0_lcrit_alarm', '1')
            dev.col.sample()
            dev.alarm_changed()
            self.pi.write('sys/class/hwmon/hwmon3/in0_lcrit_alarm', '0')
            dev.col.sample()
            dev.alarm_changed()
        self.assertEqual(self.setting('Counters/UnderVoltages'), 4)          # 2 at start + 2, none lost
        self.assertEqual(svc['/GenericInput/uv_total/Value'], 4)
        dev.reset_counters()
        self.assertEqual(svc['/GenericInput/uv_total/Value'], 0)             # at once, not 30 s later
        self.bus.deliver_signals()
        self.assertEqual(svc['/GenericInput/uv_total/Value'], 0)
        dev.settings.change('uv_total', 12)                                  # changed elsewhere
        self.bus.deliver_signals()
        self.assertEqual(svc['/GenericInput/uv_total/Value'], 12)

    def test_kept_instance_and_values(self):
        self.bus.settings[rpi_device.SETTINGS_ROOT + '/Counters/UnderVoltages'] = 40
        self.bus.settings[rpi_device.SETTINGS_ROOT + '/ClassAndVrmInstance'] = 'temperature:100'
        self.bus.settings['/Settings/Devices/other/ClassAndVrmInstance'] = 'temperature:101'
        dev, svc = self.started()
        self.assertEqual(svc['/DeviceInstance'], 100)
        self.assertEqual(svc['/GenericInput/uv_total/Value'], 42)

    # ---------------------------------------------------------------------- GUI ----

    def test_gui_writes(self):
        dev, svc = self.started()
        self.assertTrue(svc.set_from_gui('/CustomName', 'Raspberry'))
        self.assertEqual(self.setting('CustomName'), 'Raspberry')
        self.assertTrue(svc.set_from_gui('/TemperatureType', 6))
        self.assertEqual(self.setting('TemperatureType'), 6)
        self.assertFalse(svc.set_from_gui('/TemperatureType', 9))
        self.assertTrue(svc.set_from_gui('/GenericInput/cpu_temp/Settings/Group', 'Temperatures'))
        self.assertEqual(self.setting('GenericInput/cpu_temp/Group'), 'Temperatures')
        self.assertTrue(svc.set_from_gui('/GenericInput/rp1_temp/Settings/ShowUIInput', 0))
        self.assertFalse(svc.set_from_gui('/GenericInput/rp1_temp/Settings/ShowUIInput', 99))
        self.assertFalse(svc.set_from_gui('/CustomName', 'x' * 33))
        self.assertFalse(svc.set_from_gui('/Temperature', 20))                # read only
        self.assertFalse(svc.set_from_gui('/GenericInput/uv_total/Value', 0))

    def test_setting_changed_elsewhere(self):
        dev, svc = self.started()
        dev.settings.change('name', 'pi')
        self.assertEqual(svc['/CustomName'], 'pi')
        dev.settings.change('cpu_load/group', '')
        self.assertEqual(svc['/GenericInput/cpu_load/Settings/Group'], '')
        dev.settings.change('instance', 'temperature:120')
        self.assertEqual(svc['/DeviceInstance'], 120)

    def test_names_fit_and_unique(self):
        idents = [i.ident for i in rpi_device.INDICATORS]
        self.assertEqual(len(idents), len(set(idents)))
        for ind in rpi_device.INDICATORS:
            self.assertLessEqual(len(ind.name.encode('utf-8')), 32, ind.name)
            self.assertLessEqual(len(ind.group.encode('utf-8')), 32, ind.group)
        paths = [p for p, _g, _t in rpi_device.PI_PATHS]
        self.assertEqual(len(paths), len(set(paths)))


if __name__ == '__main__':
    unittest.main()
