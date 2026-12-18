"""Controls of the Raspberry Pi device: writeable paths under /Pi/Controls/.

The "Maintenance" page of the gui-v2 plugin (gui-v2/RpiMonitor), under Settings > Devices >
Raspberry Pi 5, shows them, with a confirmation dialog for the reset. MQTT and dbus-spy can use
them too. They are not switchable outputs (/SwitchableOutput/...) on purpose: gui-v2 would put
those in the Switches pane, which is no place for things used once in a while.

  /Pi/Controls/ShowInfo       0/1  every reading of the device as cards in the Switches pane, or
                                   none: sets their /Settings/ShowUIInput to 1 or 0. Hidden from
                                   the pane, they stay listed under the device's "Inputs" page
                                   (ShowUIInput only filters the pane). Off by default.
  /Pi/Controls/Leds           0/1  the green activity LED and the red power LED on (their
                                   device-tree defaults: ACT = SD card activity, PWR = off) or
                                   off (dark van at night)
  /Pi/Controls/CpuPowerSave   0/1  CPU governor "powersave" (1.5 GHz on a Pi 5) instead of the
                                   original one
  /Pi/Controls/ResetCounters  write 1: under-voltages and abrupt shutdowns back to zero; it goes
                                   back to 0 by itself
The three switches are kept in localsettings (Controls/*). The LEDs and the governor are set again
at each start and given back at each stop. Rebooting is left to Venus OS: the page uses gui-v2's
own reboot button.
"""

import glob
import logging
import os

import common

log = logging.getLogger('rpimonitor.controls')

RESET_PATH = '/Pi/Controls/ResetCounters'
ON_OFF = common.choice({0: 'Off', 1: 'On'})


class Toggle(object):
    def __init__(self, ident, path, setting, default):
        self.ident = ident          # localsettings key in the device's settings
        self.path = path            # D-Bus path
        self.setting = setting      # localsettings path, under the device's root
        self.default = default


TOGGLES = (
    Toggle('show_info', '/Pi/Controls/ShowInfo', 'Controls/ShowInfo', 0),
    Toggle('leds', '/Pi/Controls/Leds', 'Controls/Leds', 1),
    Toggle('cpu_powersave', '/Pi/Controls/CpuPowerSave', 'Controls/CpuPowerSave', 0),
)


def settings_spec(root):
    return dict((t.ident, ['%s/%s' % (root, t.setting), t.default, 0, 1]) for t in TOGGLES)


def _switch_value(value):
    """0 or 1 from D-Bus or MQTT (an int), None otherwise."""
    if isinstance(value, bool) or value not in (0, 1):
        return None
    return int(value)


# --------------------------------------------------------------------- hardware ----

def _read(path):
    try:
        with open(path, 'rb') as f:
            return f.read().decode('utf-8', 'replace').strip('\0\n ')
    except OSError:
        return None


def _write(path, text):
    with open(path, 'w') as f:
        f.write(text)


def selected_trigger(text):
    """'none rc-feedback [mmc0] timer' -> 'mmc0'."""
    for word in (text or '').split():
        if word.startswith('[') and word.endswith(']'):
            return word[1:-1]
    return None


class PiActions(object):
    """What the controls do to the Raspberry Pi. Each method returns True when it worked."""

    def __init__(self, root='/'):
        self.root = root
        self.led_defaults = self._led_defaults()
        self.governor = None            # the governor to give back

    def path(self, *parts):
        return os.path.join(self.root, *parts)

    # ---- LEDs

    def _led_defaults(self):
        """label -> (default trigger, default brightness on?) from the device tree."""
        out = {}
        for d in sorted(glob.glob(self.path('proc', 'device-tree', 'leds', '*'))):
            label = _read(os.path.join(d, 'label'))
            if label in ('ACT', 'PWR'):
                out[label] = (_read(os.path.join(d, 'linux,default-trigger')) or 'none',
                              _read(os.path.join(d, 'default-state')) == 'on')
        return out

    def leds_present(self):
        return any(os.path.isdir(self.path('sys', 'class', 'leds', label)) for label in self.led_defaults)

    def set_leds(self, on):
        ok = True
        for label, (trigger, lit) in sorted(self.led_defaults.items()):
            base = self.path('sys', 'class', 'leds', label)
            if not os.path.isdir(base):
                continue
            try:
                if on:
                    _write(os.path.join(base, 'trigger'), trigger)
                    if trigger == 'none':
                        _write(os.path.join(base, 'brightness'), '1' if lit else '0')
                else:
                    _write(os.path.join(base, 'trigger'), 'none')
                    _write(os.path.join(base, 'brightness'), '0')
            except OSError as e:
                log.warning('LED %s: %s', label, e)
                ok = False
        return ok

    # ---- CPU governor

    def _governor_path(self):
        return self.path('sys', 'devices', 'system', 'cpu', 'cpufreq', 'policy0', 'scaling_governor')

    def governor_present(self):
        available = (_read(self.path('sys', 'devices', 'system', 'cpu', 'cpufreq', 'policy0',
                                     'scaling_available_governors')) or '').split()
        return 'powersave' in available

    def set_cpu_powersave(self, on):
        path = self._governor_path()
        current = _read(path)
        if current is None:
            return False
        if self.governor is None:
            # left in powersave by a run that could not give it back: the kernel default
            self.governor = current if current != 'powersave' else 'ondemand'
        try:
            _write(path, 'powersave' if on else self.governor)
        except OSError as e:
            log.warning('CPU governor: %s', e)
            return False
        return True


# --------------------------------------------------------------------- controls ----

class Controls(object):
    """The /Pi/Controls paths of the device and what happens when the GUI writes them."""

    def __init__(self, actions, reset_counters, scheduler, show_info=None):
        self.actions = actions
        self.reset_counters = reset_counters
        self.scheduler = scheduler      # scheduler(seconds, callback): callback() once, later
        self.show_info = show_info      # show_info(on): the readings in the Switches pane or not
        self.settings = None
        self.svc = None
        self.available = [t for t in TOGGLES if self._available(t)]

    def _available(self, toggle):
        if toggle.ident == 'leds':
            return self.actions.leds_present()
        if toggle.ident == 'cpu_powersave':
            return self.actions.governor_present()
        return True

    def apply_saved(self, settings):
        """At start: the LEDs and the governor as the user left them."""
        self.settings = settings
        for t in self.available:
            # show_info is a one-off action on the readings, whose own settings are kept
            if t.ident != 'show_info':
                self._set_hardware(t, int(settings[t.ident]))

    def restore(self):
        """At stop: LEDs and governor back to their defaults."""
        for t in self.available:
            if t.ident == 'leds':
                self.actions.set_leds(True)
            elif t.ident == 'cpu_powersave' and self.actions.governor is not None:
                self.actions.set_cpu_powersave(False)

    def _set_hardware(self, toggle, on):
        if toggle.ident == 'leds':
            return self.actions.set_leds(bool(on))
        if toggle.ident == 'cpu_powersave':
            return self.actions.set_cpu_powersave(bool(on))
        if toggle.ident == 'show_info':
            if self.show_info is None:
                return False
            self.show_info(bool(on))
            return True
        return False

    def add_paths(self, add):
        """add(path, value, **kw): VeDbusService.add_path."""
        for t in self.available:
            add(t.path, int(self.settings[t.ident]), writeable=True, onchangecallback=self._toggle_writer(t),
                gettextcallback=ON_OFF)
        add(RESET_PATH, 0, writeable=True, onchangecallback=self._reset)

    def setting_changed(self, setting, new):
        """A switch changed in localsettings by someone else (dbus-spy, MQTT W/...): follow it.
        Returns True when the setting is one of the switches."""
        for t in self.available:
            if t.ident == setting:
                if new is None or self.svc is None:
                    return True
                value = int(new)
                if self.svc[t.path] != value:
                    self._set_hardware(t, value)
                    self.svc[t.path] = value
                return True
        return False

    def _toggle_writer(self, toggle):
        def write(path, value):
            value = _switch_value(value)
            if value is None or not self._set_hardware(toggle, value):
                return False
            try:
                self.settings[toggle.ident] = value
            except Exception:
                log.exception('%s: cannot save', toggle.ident)
            log.info('%s %s', toggle.path, 'on' if value else 'off')
            return True
        return write

    def _reset(self, path, value):
        # velib calls this only for a value different from the current one (0)
        if _switch_value(value) != 1:
            return False
        try:
            self.reset_counters()
        except Exception:
            log.exception('counters reset failed')
            return False

        def back_to_zero():
            if self.svc is not None:
                self.svc[RESET_PATH] = 0
            return False
        self.scheduler(0, back_to_zero)
        return True
