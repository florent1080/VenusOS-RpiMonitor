import unittest

import _path  # noqa: F401
import controls
import rpi_device
from test_rpi_device import DeviceTestBase


class ControlsTests(DeviceTestBase):
    """Device set-up shared with test_rpi_device (fake Pi, fake velib, fake scheduler)."""

    def run_timers(self):
        fire, self.timers = self.timers, []
        for _seconds, callback in fire:
            callback()

    def test_published(self):
        dev, svc = self.started()
        self.assertEqual(svc['/Pi/Controls/ShowInfo'], 0)
        self.assertEqual(svc['/Pi/Controls/Leds'], 1)
        self.assertEqual(svc['/Pi/Controls/CpuPowerSave'], 0)
        self.assertEqual(svc['/Pi/Controls/ResetCounters'], 0)
        self.assertEqual(svc.gettext('/Pi/Controls/Leds'), 'On')
        # nothing in the Switches pane, nothing under the device's "Outputs"
        self.assertFalse([p for p in svc.paths if p.startswith('/SwitchableOutput/')])
        self.assertFalse([p for p in self.bus.settings if '/SwitchableOutput/' in p])
        self.assertEqual(svc['/ProductId'], rpi_device.PRODUCT_ID)
        self.assertEqual(svc.gettext('/ProductId'), '0xFE05')

    def test_show_info_cards(self):
        dev, svc = self.started()
        idents = [ind.ident for ind in dev.indicators]
        self.assertTrue(svc.set_from_gui('/Pi/Controls/ShowInfo', 1))
        for ident in idents:
            self.assertEqual(svc['/GenericInput/%s/Settings/ShowUIInput' % ident], 1, ident)
            self.assertEqual(self.setting('GenericInput/%s/ShowUIInput' % ident), 1, ident)
        self.assertEqual(self.setting('Controls/ShowInfo'), 1)
        # one indicator hidden by hand stays hidden until the next "show all"
        self.assertTrue(svc.set_from_gui('/GenericInput/uptime/Settings/ShowUIInput', 0))
        self.assertTrue(svc.set_from_gui('/Pi/Controls/ShowInfo', 0))
        for ident in idents:
            self.assertEqual(svc['/GenericInput/%s/Settings/ShowUIInput' % ident], 0, ident)
        self.assertEqual(self.setting('Controls/ShowInfo'), 0)

    def test_show_info_kept_across_restarts(self):
        dev, svc = self.started()
        svc.set_from_gui('/Pi/Controls/ShowInfo', 1)
        svc.set_from_gui('/GenericInput/uptime/Settings/ShowUIInput', 0)      # one hidden by hand
        dev.stop()
        dev, svc = self.started()
        self.assertEqual(svc['/Pi/Controls/ShowInfo'], 1)
        self.assertEqual(svc['/GenericInput/cpu_temp/Settings/ShowUIInput'], 1)
        self.assertEqual(svc['/GenericInput/uptime/Settings/ShowUIInput'], 0)   # not overridden at start

    def test_leds(self):
        dev, svc = self.started()
        self.assertTrue(svc.set_from_gui('/Pi/Controls/Leds', 0))
        self.assertEqual(self.pi.read('sys/class/leds/ACT/trigger'), 'none')
        self.assertEqual(self.pi.read('sys/class/leds/ACT/brightness'), '0')
        self.assertEqual(self.setting('Controls/Leds'), 0)
        self.assertTrue(svc.set_from_gui('/Pi/Controls/Leds', 1))
        self.assertEqual(self.pi.read('sys/class/leds/ACT/trigger'), 'mmc0')     # device-tree default
        self.assertEqual(self.pi.read('sys/class/leds/PWR/trigger'), 'none')
        self.assertEqual(self.pi.read('sys/class/leds/PWR/brightness'), '0')     # default-state off
        self.assertFalse(svc.set_from_gui('/Pi/Controls/Leds', 2))
        self.assertFalse(svc.set_from_gui('/Pi/Controls/Leds', False))
        self.assertFalse(svc.set_from_gui('/Pi/Controls/Leds', '0'))

    def test_saved_state_applied_at_start_and_given_back_at_stop(self):
        self.bus.settings[rpi_device.SETTINGS_ROOT + '/Controls/Leds'] = 0
        self.bus.settings[rpi_device.SETTINGS_ROOT + '/Controls/CpuPowerSave'] = 1
        dev, svc = self.started()
        self.assertEqual(self.pi.read('sys/class/leds/ACT/trigger'), 'none')
        self.assertEqual(self.pi.read('sys/devices/system/cpu/cpufreq/policy0/scaling_governor'), 'powersave')
        self.assertEqual(svc['/Pi/Controls/Leds'], 0)
        self.assertEqual(svc['/Pi/Controls/CpuPowerSave'], 1)
        dev.stop()
        self.assertEqual(self.pi.read('sys/class/leds/ACT/trigger'), 'mmc0')
        self.assertEqual(self.pi.read('sys/devices/system/cpu/cpufreq/policy0/scaling_governor'), 'ondemand')
        self.assertEqual(self.setting('Controls/Leds'), 0)                    # the choice is kept

    def test_cpu_powersave(self):
        dev, svc = self.started()
        self.assertTrue(svc.set_from_gui('/Pi/Controls/CpuPowerSave', 1))
        self.assertEqual(self.pi.read('sys/devices/system/cpu/cpufreq/policy0/scaling_governor'), 'powersave')
        self.assertTrue(svc.set_from_gui('/Pi/Controls/CpuPowerSave', 0))
        self.assertEqual(self.pi.read('sys/devices/system/cpu/cpufreq/policy0/scaling_governor'), 'ondemand')

    def test_governor_left_in_powersave(self):
        self.pi.write('sys/devices/system/cpu/cpufreq/policy0/scaling_governor', 'powersave')
        dev, svc = self.started()                                             # setting says off
        self.assertEqual(self.pi.read('sys/devices/system/cpu/cpufreq/policy0/scaling_governor'), 'ondemand')

    def test_reset_counters(self):
        self.bus.settings[rpi_device.SETTINGS_ROOT + '/Counters/UnderVoltages'] = 7
        self.bus.settings[rpi_device.SETTINGS_ROOT + '/Counters/AbruptShutdowns'] = 2
        dev, svc = self.started()
        dev.runstate.data['last_abrupt_seen'] = 1795300000.0
        boots = self.setting('Counters/Boots')
        self.assertFalse(svc.set_from_gui(controls.RESET_PATH, 2))
        self.assertEqual(self.setting('Counters/UnderVoltages'), 9)           # 7 + the 2 of this boot
        with self.assertLogs('rpimonitor', 'WARNING'):
            self.assertTrue(svc.set_from_gui(controls.RESET_PATH, 1))
        self.assertEqual((self.setting('Counters/UnderVoltages'), self.setting('Counters/AbruptShutdowns')), (0, 0))
        self.assertEqual(self.setting('Counters/Boots'), boots)               # still counted
        self.assertEqual(svc['/GenericInput/uv_total/Value'], 0)
        self.assertEqual(svc['/GenericInput/abrupt/Value'], 0)
        self.assertIsNone(svc['/Pi/Boot/LastAbruptLoss'])
        self.assertIsNone(dev.runstate['last_abrupt_seen'])
        self.assertEqual(svc[controls.RESET_PATH], 1)
        self.run_timers()
        self.assertEqual(svc[controls.RESET_PATH], 0)                         # ready for the next one

    def test_toggle_changed_elsewhere(self):
        dev, svc = self.started()
        dev.settings.change('leds', 0)
        self.assertEqual(svc['/Pi/Controls/Leds'], 0)
        self.assertEqual(self.pi.read('sys/class/leds/ACT/trigger'), 'none')

    def test_without_leds_or_governor(self):
        self.pi.remove('sys/class/leds')
        self.pi.remove('sys/devices/system/cpu/cpufreq')
        dev, svc = self.started()
        self.assertNotIn('/Pi/Controls/Leds', svc.paths)
        self.assertNotIn('/Pi/Controls/CpuPowerSave', svc.paths)
        self.assertIn('/Pi/Controls/ShowInfo', svc.paths)
        self.assertIn(controls.RESET_PATH, svc.paths)


class HelpersTests(unittest.TestCase):
    def test_selected_trigger(self):
        self.assertEqual(controls.selected_trigger('none rc-feedback [mmc0] timer'), 'mmc0')
        self.assertIsNone(controls.selected_trigger('none mmc0'))


if __name__ == '__main__':
    unittest.main()
