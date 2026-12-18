"""The Raspberry Pi device: com.victronenergy.temperature.raspberrypi ("Raspberry Pi 5" in the GUI).

A temperature service (the CPU temperature) because that class is the one the CPU temperature
already had (VenusOS-TemperatureService, device instance 100): the VRM history goes on, the
Environment tab and the Victron MQTT integrations keep it. Everything else is published as
read-only indicators (Generic Input API), which gui-v2 shows for any service type: in the
Switches pane (one card per group) and on the device page under "Inputs". Checked in gui-v2
1.3.22 (Venus OS v3.85): src/iochannelgroupmodel.cpp scans every service for /GenericInput,
components/DevicePage.qml (base of PageTemperatureSensor.qml) adds the "Inputs" page.
The full detail is under /Pi/... (D-Bus and MQTT only). The controls (readings in the Switches
pane, LEDs, CPU power saving, reset of the counters) are under /Pi/Controls/, see controls.py; the
gui-v2 plugin page "Maintenance" shows them under the device. gui-v2 adds that page to the devices
whose /ProductId is the one the plugin names, PRODUCT_ID below.

Kept in localsettings under /Settings/Devices/raspberrypi: the device name, the temperature type,
the name, group and visibility of each indicator (editable from the GUI like on a native device),
the state of the controls, and the counters (under-voltages, abrupt shutdowns, boots).
"""

import logging
import time

import common
import controls
import migrate
from common import DISCRETE, RANGED, TEMPERATURE, VALUE, plain

log = logging.getLogger('rpimonitor.pi')

SERVICE_NAME = 'com.victronenergy.temperature.raspberrypi'
SETTINGS_ROOT = '/Settings/Devices/raspberrypi'
# Default device name: the product name ("Raspberry Pi 5"). Left empty, gui-v2 would add the device
# instance to it, "Raspberry Pi 5 (100)", like for any device nobody named.
COUNTERS = ('uv_total', 'abrupt', 'boots')
DEFAULT_INSTANCE = 'temperature:100'     # the instance of the former CPU temperature service
CONNECTION = 'Raspberry Pi'
# Product id of this device, and the one the gui-v2 plugin page is bound to
# (gui-v2/build.py --devicelist). Not a Victron product id: none exists for this, and gui-v2 only
# adds plugin pages to devices whose product id is above 0. Outside every range Victron uses
# (gui-v2 src/productinfo.h, VE.Direct and VE.Can lists). The 1-Wire sensors keep 0xFFFF (none).
PRODUCT_ID = 0xFE05
COUNTER_MAX = 2 ** 31 - 1

GROUP_POWER = 'Pi power'
GROUP_TEMPERATURES = 'Pi temperatures'
GROUP_SYSTEM = 'Pi system'

# Value of the throttling indicators: the most serious flag (labels below)
THROTTLE_LEVELS = (('under_voltage', 4), ('throttled', 3), ('arm_frequency_capped', 2),
                   ('soft_temperature_limit', 1))
THROTTLE_LABELS = ('/ok', 'Soft temp. limit', 'Frequency capped', 'Throttled', 'Under-voltage')
THROTTLE_TEXT = dict(enumerate(('OK',) + THROTTLE_LABELS[1:]))


def at(*keys):
    """Getter of a value nested in the snapshot (None when anything on the way is missing)."""
    def get(snap, counters):
        value = snap
        for key in keys:
            if not isinstance(value, dict):
                return None
            value = value.get(key)
        return value
    return get


def counter(name):
    return lambda snap, counters: counters.get(name)


def throttle_level(flags):
    if not isinstance(flags, dict):
        return None
    for name, level in THROTTLE_LEVELS:
        if flags.get(name):
            return level
    return 0


def scaled(getter, factor, digits):
    def get(snap, counters):
        value = getter(snap, counters)
        return None if value is None else round(value * factor, digits)
    return get


class Indicator(object):
    def __init__(self, ident, name, kind, group, get, unit=None, decimals=None, value_range=None,
                 labels=None, text=None, optional=False):
        self.ident = ident
        self.optional = optional    # hardware that may be absent: published only when present at start
        self.name = name
        self.kind = kind
        self.group = group
        self.get = get
        self.unit = unit
        self.decimals = decimals
        self.value_range = value_range
        self.labels = labels
        self.text = text

    @property
    def base(self):
        return '/GenericInput/%s' % self.ident

    def static_paths(self):
        b = self.base
        p = {b + '/Name': self.name, b + '/Status': 0, b + '/Settings/Type': self.kind,
             b + '/Settings/ValidTypes': 1 << self.kind}
        if self.unit:
            p[b + '/Settings/Unit'] = self.unit
        if self.decimals is not None:
            p[b + '/Settings/Decimals'] = self.decimals
        if self.value_range:
            p[b + '/Settings/RangeMin'], p[b + '/Settings/RangeMax'] = self.value_range
        if self.labels:
            p[b + '/Settings/Labels'] = list(self.labels)
        return p


# gui-v2 sorts the indicators of a card by name
INDICATORS = (
    # ---- power
    Indicator('supply', '5V supply (low)', RANGED, GROUP_POWER, at('power', 'supply_voltage', 'min'),
              unit='V', decimals=2, value_range=(4.5, 5.5), text=common.fmt('%.2fV')),
    Indicator('undervoltage', 'Under-voltage', DISCRETE, GROUP_POWER, at('power', 'undervoltage', 'now'),
              labels=('/ok', '/alarm'), text=common.choice({0: 'OK', 1: 'Alarm'})),
    Indicator('uv_boot', 'Under-voltages (boot)', VALUE, GROUP_POWER, counter('uv_boot'), decimals=0),
    Indicator('uv_total', 'Under-voltages (total)', VALUE, GROUP_POWER, counter('uv_total'), decimals=0),
    Indicator('throttling', 'Throttling', DISCRETE, GROUP_POWER,
              lambda s, c: throttle_level(at('power', 'throttled', 'now')(s, c)),
              labels=THROTTLE_LABELS, text=common.choice(THROTTLE_TEXT)),
    Indicator('throttling_boot', 'Throttling (boot)', DISCRETE, GROUP_POWER,
              lambda s, c: throttle_level(at('power', 'throttled', 'since_start')(s, c)),
              labels=THROTTLE_LABELS, text=common.choice(THROTTLE_TEXT)),
    Indicator('usb_limited', 'USB current limited', DISCRETE, GROUP_POWER, at('power', 'usb_limited'),
              labels=('/no', '/yes'), text=common.choice({0: 'No', 1: 'Yes'})),
    Indicator('abrupt', 'Abrupt shutdowns', VALUE, GROUP_POWER, counter('abrupt'), decimals=0),
    Indicator('pi_power', 'Pi power (PMIC)', VALUE, GROUP_POWER, at('power', 'pmic', 'power_w'),
              unit='W', decimals=2, text=common.fmt('%.2fW')),
    # ---- temperatures
    Indicator('cpu_temp', 'CPU', TEMPERATURE, GROUP_TEMPERATURES, at('thermal', 'cpu'),
              unit='/Temperature', decimals=1, text=common.fmt('%.1fC')),
    Indicator('pmic_temp', 'PMIC', TEMPERATURE, GROUP_TEMPERATURES, at('thermal', 'pmic'),
              unit='/Temperature', decimals=1, text=common.fmt('%.1fC')),
    Indicator('rp1_temp', 'RP1 I/O chip', TEMPERATURE, GROUP_TEMPERATURES, at('thermal', 'rp1'),
              unit='/Temperature', decimals=1, text=common.fmt('%.1fC')),
    Indicator('nvme_temp', 'NVMe SSD', TEMPERATURE, GROUP_TEMPERATURES, at('thermal', 'nvme'),
              unit='/Temperature', decimals=1, text=common.fmt('%.1fC'), optional=True),
    Indicator('fan', 'Fan', VALUE, GROUP_TEMPERATURES, at('thermal', 'fan', 'rpm'), unit='rpm', decimals=0,
              optional=True),
    # ---- system
    Indicator('cpu_load', 'CPU load', RANGED, GROUP_SYSTEM, at('cpu', 'usage_percent'),
              unit='%', decimals=0, value_range=(0, 100), text=common.fmt('%.0f%%')),
    Indicator('cpu_freq', 'CPU frequency', VALUE, GROUP_SYSTEM, at('cpu', 'frequency', 'current_mhz'),
              unit='MHz', decimals=0, text=common.fmt('%.0fMHz')),
    Indicator('memory', 'Memory used', RANGED, GROUP_SYSTEM, at('memory', 'used_percent'),
              unit='%', decimals=0, value_range=(0, 100), text=common.fmt('%.0f%%')),
    Indicator('data_free', 'Free space /data', RANGED, GROUP_SYSTEM, at('storage', 'data', 'free_percent'),
              unit='%', decimals=0, value_range=(0, 100), text=common.fmt('%.0f%%')),
    Indicator('uptime', 'Uptime', VALUE, GROUP_SYSTEM, scaled(at('system', 'uptime'), 1 / 3600.0, 1),
              unit='h', decimals=1, text=common.fmt('%.1fh')),
)


def _usb_text(snap, counters):
    devices = at('hardware', 'usb_devices')(snap, counters)
    if devices is None:
        return None
    return '; '.join('%s %s %s' % (d.get('port'), d.get('id'), d.get('name') or '') for d in devices).strip()


def _pd_text(snap, counters):
    offers = at('power', 'power_supply', 'pd_offers')(snap, counters)
    if not offers:
        return None
    out = []
    for o in offers:
        if o.get('type') == 'fixed':
            out.append('%gV %gA' % (o['voltage'], o['max_current']))
        elif o.get('type') == 'pps':
            out.append('PPS %g-%gV %gA' % (o['min_voltage'], o['max_voltage'], o['max_current']))
        else:
            out.append(str(o.get('raw')))
    return ', '.join(out)


def _flag(section, name):
    return lambda s, c: at('power', 'throttled', section, name)(s, c)


def _raw_throttled(snap, counters):
    raw = at('power', 'throttled', 'raw')(snap, counters)
    return None if raw is None else int(raw, 16)


V, A, W, C, PCT, MB = common.fmt('%.3fV'), common.fmt('%.3fA'), common.fmt('%.3fW'), common.fmt('%.1fC'), \
    common.fmt('%.1f%%'), common.fmt('%.0fMB')

# The full detail: (path, getter, GetText)
PI_PATHS = [
    ('/Pi/UnderVoltage/Now', at('power', 'undervoltage', 'now'), None),
    ('/Pi/UnderVoltage/SinceBoot', counter('uv_boot'), None),
    ('/Pi/UnderVoltage/Total', counter('uv_total'), None),
    ('/Pi/UnderVoltage/LastTime', at('power', 'undervoltage', 'last_event'), common.utc),
    ('/Pi/Supply/Voltage', at('power', 'supply_voltage', 'now'), V),
    ('/Pi/Supply/VoltageMin', at('power', 'supply_voltage', 'min'), V),
    ('/Pi/Supply/Hdmi5V', at('power', 'supply_voltage', 'hdmi_5v'), V),
    ('/Pi/Supply/UsbLimited', at('power', 'usb_limited'), None),
    ('/Pi/Supply/MaxCurrent', at('power', 'power_supply', 'max_current'), common.fmt('%.1fA')),
    ('/Pi/Supply/UsbCurrentLimitHigh', at('power', 'power_supply', 'usb_current_limit_high'), None),
    ('/Pi/Supply/UsbOverCurrentAtBoot', at('power', 'power_supply', 'usb_over_current_at_boot'), None),
    ('/Pi/Supply/SdOverCurrentAtBoot', at('power', 'power_supply', 'sd_over_current_at_boot'), None),
    ('/Pi/Supply/ResetEvent', at('power', 'power_supply', 'reset_event'), common.fmt('0x%x')),
    ('/Pi/Supply/PdOffers', _pd_text, None),
    ('/Pi/Throttled/Raw', _raw_throttled, common.fmt('0x%x')),
    ('/Pi/Pmic/Power', at('power', 'pmic', 'power_w'), W),
    ('/Pi/Temperature/Cpu', at('thermal', 'cpu'), C),
    ('/Pi/Temperature/Pmic', at('thermal', 'pmic'), C),
    ('/Pi/Temperature/Rp1', at('thermal', 'rp1'), C),
    ('/Pi/Temperature/Nvme', at('thermal', 'nvme'), C),
    ('/Pi/Fan/Rpm', at('thermal', 'fan', 'rpm'), None),
    ('/Pi/Fan/Pwm', at('thermal', 'fan', 'pwm_percent'), PCT),
    ('/Pi/Cpu/Usage', at('cpu', 'usage_percent'), PCT),
    ('/Pi/Cpu/Load1', lambda s, c: (at('cpu', 'load_average')(s, c) or [None] * 3)[0], None),
    ('/Pi/Cpu/Load5', lambda s, c: (at('cpu', 'load_average')(s, c) or [None] * 3)[1], None),
    ('/Pi/Cpu/Load15', lambda s, c: (at('cpu', 'load_average')(s, c) or [None] * 3)[2], None),
    ('/Pi/Cpu/Count', at('cpu', 'count'), None),
    ('/Pi/Cpu/Frequency', at('cpu', 'frequency', 'current_mhz'), common.fmt('%.0fMHz')),
    ('/Pi/Cpu/MaxFrequency', at('cpu', 'frequency', 'max_mhz'), common.fmt('%.0fMHz')),
    ('/Pi/Cpu/Governor', at('cpu', 'frequency', 'governor'), None),
    ('/Pi/Cpu/CoreVoltage', at('cpu', 'core_voltage'), V),
    ('/Pi/Memory/Total', at('memory', 'total_mb'), MB),
    ('/Pi/Memory/Used', at('memory', 'used_mb'), MB),
    ('/Pi/Memory/Available', at('memory', 'available_mb'), MB),
    ('/Pi/Memory/UsedPercent', at('memory', 'used_percent'), PCT),
    ('/Pi/Storage/Data/Total', at('storage', 'data', 'total_mb'), MB),
    ('/Pi/Storage/Data/Free', at('storage', 'data', 'free_mb'), MB),
    ('/Pi/Storage/Data/FreePercent', at('storage', 'data', 'free_percent'), PCT),
    ('/Pi/Storage/Root/Total', at('storage', 'root', 'total_mb'), MB),
    ('/Pi/Storage/Root/Free', at('storage', 'root', 'free_mb'), MB),
    ('/Pi/Storage/Root/FreePercent', at('storage', 'root', 'free_percent'), PCT),
    ('/Pi/Storage/SdCard/Name', at('storage', 'sd_card', 'name'), None),
    ('/Pi/Storage/SdCard/Manufacturer', at('storage', 'sd_card', 'manufacturer'), None),
    ('/Pi/Storage/SdCard/Date', at('storage', 'sd_card', 'date'), None),
    ('/Pi/Storage/SdCard/Size', at('storage', 'sd_card', 'size_gb'), common.fmt('%.1fGB')),
    ('/Pi/Storage/WrittenSinceBoot', at('storage', 'written_mb_since_boot'), common.fmt('%.1fMB')),
    ('/Pi/Hardware/Model', at('identity', 'model'), None),
    ('/Pi/Hardware/RevisionCode', at('hardware', 'board', 'revision_code'), None),
    ('/Pi/Hardware/Processor', at('hardware', 'board', 'processor'), None),
    ('/Pi/Hardware/Memory', at('hardware', 'board', 'memory_mb'), MB),
    ('/Pi/Hardware/Manufacturer', at('hardware', 'board', 'manufacturer'), None),
    ('/Pi/Hardware/Firmware', at('hardware', 'firmware', 'version'), None),
    ('/Pi/Hardware/FirmwareDate', at('hardware', 'firmware', 'date'), None),
    ('/Pi/Hardware/Bootloader', at('hardware', 'bootloader', 'version'), None),
    ('/Pi/Hardware/BootloaderDate', at('hardware', 'bootloader', 'build_time'), common.utc),
    ('/Pi/Hardware/BootMode', at('hardware', 'bootloader', 'boot_mode'), None),
    ('/Pi/Hardware/RtcBattery/Voltage', at('power', 'rtc', 'battery_voltage'), V),
    ('/Pi/Hardware/RtcBattery/Present', at('power', 'rtc', 'battery_present'), None),
    ('/Pi/Hardware/Usb/Count', lambda s, c: None if at('hardware', 'usb_devices')(s, c) is None
        else len(at('hardware', 'usb_devices')(s, c)), None),
    ('/Pi/Hardware/Usb/Devices', _usb_text, None),
    ('/Pi/Boot/Count', counter('boots'), None),
    ('/Pi/Boot/Time', at('system', 'boot_time'), common.utc),
    ('/Pi/Boot/ResetReason', at('hardware', 'bootloader', 'reset_reason'), None),
    ('/Pi/Boot/ResetRegister', at('hardware', 'bootloader', 'reset_register'), None),
    ('/Pi/Boot/PreviousShutdown', counter('previous_shutdown'), common.choice({0: 'Clean', 1: 'Abrupt'})),
    ('/Pi/Boot/AbruptShutdowns', counter('abrupt'), None),
    ('/Pi/Boot/LastAbruptLoss', counter('last_abrupt'), common.utc),
    ('/Pi/Software/Venus', at('software', 'venus', 'version'), None),
    ('/Pi/Software/VenusBuild', at('software', 'venus', 'build'), None),
    ('/Pi/Software/ImageType', at('software', 'venus', 'image_type'), None),
    ('/Pi/Software/Kernel', at('software', 'kernel'), None),
    ('/Pi/System/Uptime', at('system', 'uptime'), common.fmt('%.0fs')),
    ('/Pi/System/BootId', at('system', 'boot_id'), None),
]
for _section, _key in (('Now', 'now'), ('SinceBoot', 'since_start')):
    for _name, _path in (('under_voltage', 'UnderVoltage'), ('arm_frequency_capped', 'FrequencyCapped'),
                         ('throttled', 'Throttled'), ('soft_temperature_limit', 'SoftTemperatureLimit')):
        PI_PATHS.append(('/Pi/Throttled/%s/%s' % (_section, _path), _flag(_key, _name), None))

# Indicator settings the user can change: path suffix, settings key, validator
USER_SETTINGS = (
    ('CustomName', 'name', common.valid_text),
    ('Group', 'group', common.valid_text),
    ('ShowUIInput', 'show', common.valid_show),
)


def present(snap, indicators=INDICATORS):
    """The indicators to publish: an absent fan or NVMe drive would show 0 in gui-v2, not nothing."""
    return [ind for ind in indicators if not ind.optional or ind.get(snap, {}) is not None]


def settings_spec(indicators=INDICATORS, name='Raspberry Pi'):
    """localsettings: key -> [path, default, min, max]."""
    r = SETTINGS_ROOT
    spec = {
        'instance': [r + '/ClassAndVrmInstance', DEFAULT_INSTANCE, 0, 0],
        'name': [r + '/CustomName', name, 0, 0],
        'temperature_type': [r + '/TemperatureType', common.TEMPERATURE_GENERIC, 0, 6],
        'uv_total': [r + '/Counters/UnderVoltages', 0, 0, COUNTER_MAX],
        'abrupt': [r + '/Counters/AbruptShutdowns', 0, 0, COUNTER_MAX],
        'boots': [r + '/Counters/Boots', 0, 0, COUNTER_MAX],
    }
    for ind in indicators:
        base = '%s/GenericInput/%s/' % (r, ind.ident)
        spec[ind.ident + '/name'] = [base + 'CustomName', '', 0, 0]
        spec[ind.ident + '/group'] = [base + 'Group', ind.group, 0, 0]
        # not in the Switches pane by default (under Settings > Devices > the device > Inputs);
        # /Pi/Controls/ShowInfo shows them all
        spec[ind.ident + '/show'] = [base + 'ShowUIInput', 0, 0, 15]
    spec.update(controls.settings_spec(r))
    return spec


def setting_paths(indicators=INDICATORS):
    """localsettings key -> D-Bus path of the service, for the settings the GUI edits."""
    out = {'name': '/CustomName', 'temperature_type': '/TemperatureType'}
    for ind in indicators:
        for suffix, key, _valid in USER_SETTINGS:
            out['%s/%s' % (ind.ident, key)] = '%s/Settings/%s' % (ind.base, suffix)
    return out


def glib_scheduler(seconds, callback):
    from gi.repository import GLib
    GLib.timeout_add(int(seconds * 1000), callback)


class RpiDevice(object):
    def __init__(self, collector, runstate, bus=None, clock=time.time, vedbus_cls=None, settings_cls=None,
                 bus_factory=None, actions=None, scheduler=None, store=None,
                 pipower_state=migrate.PIPOWER_STATE):
        self.col = collector
        self.runstate = runstate
        self.bus = bus
        self.clock = clock
        self._classes = (vedbus_cls, settings_cls) if vedbus_cls else None
        self.bus_factory = bus_factory
        self.store = store                  # other packages' settings (migrate.LocalSettingsStore)
        self.pipower_state = pipower_state
        self.snap = {}
        self.rails = []
        self.svc = None
        self.svc_bus = None
        self.paths = set()
        self.settings = None
        self.instance = None
        self.indicators = list(INDICATORS)
        # The counters as this service knows them. velib's SettingsDevice (Venus OS v3.85) only
        # updates a value when localsettings signals the change back, so reading a setting just
        # after writing it gives the old value: the counts are kept here and only written there.
        self.counts = None
        self.controls = controls.Controls(actions or controls.PiActions(), self.reset_counters,
                                          scheduler or glib_scheduler, show_info=self.show_info_cards)
        self.paths_of_settings = setting_paths()

    # ---------------------------------------------------------------- start / stop ----

    def begin(self):
        """Everything that does not need D-Bus. Called once, before connect()."""
        st = self.runstate
        new_boot = st.start(self.col.src.boot_id(), self.clock())
        # a restart within the same boot goes on from the count already made
        self.col.uv_boot = max(self.col.uv_boot, st['uv_boot'])
        self.col.sample()
        self.col.check_kernel(force=True)
        self.snap = self.col.snapshot(onewire=False)
        self.rails = sorted((at('power', 'pmic', 'rails')(self.snap, {}) or {}).keys())
        self.indicators = present(self.snap)
        self.paths_of_settings = setting_paths(self.indicators)
        if new_boot:
            log.info('new boot, previous shutdown: %s', st['previous_shutdown'] or 'unknown (first boot seen)')
            if st['previous_shutdown'] == 'abrupt':
                log.warning('the previous shutdown was abrupt (power cut, brown-out reset or hang); last seen '
                            'alive %s', common.utc(None, st['last_abrupt_seen']))
        boot = at('hardware', 'bootloader')(self.snap, {}) or {}
        log.info('reset at boot: %s (%s); under-voltages this boot: %d', boot.get('reset_reason'),
                 boot.get('reset_register'), self.col.uv_boot)

    def connect(self):
        """Registers the D-Bus service. Raises when localsettings is not there yet (retry later)."""
        if self.svc is not None:
            return
        VeDbusService, SettingsDevice = self._classes or common.velib()
        if self.settings is None:
            # timeout=0: raise at once if localsettings is not up yet, never block the loop
            name = at('identity', 'product_name')(self.snap, {}) or 'Raspberry Pi'
            self.settings = common.FreshSettings(SettingsDevice(
                self.bus, settings_spec(self.indicators, name), self._setting_changed, timeout=0))
        if self.counts is None:
            self.counts = dict((key, int(self.settings[key])) for key in COUNTERS)
        if not self.runstate['migrated']:
            self._migrate()
        self._count_boot()
        self.sync_undervoltages()           # before building: the first values are already right
        self.controls.apply_saved(self.settings)
        self.instance = common.parse_instance(self.settings['instance'])
        conn = common.new_connection(self.bus_factory)
        try:
            svc = self._build(VeDbusService, conn)
        except Exception:
            common.close_connection(conn)
            raise
        self.svc, self.svc_bus = svc, conn
        self.controls.svc = svc
        log.info('published as %s, device instance %d', SERVICE_NAME, self.instance)

    def stop(self):
        """SIGTERM: Venus OS is rebooting or shutting down, or the service is being restarted."""
        self.runstate.stop(self.clock())
        self.controls.restore()
        log.info('stopped cleanly')

    # ------------------------------------------------------------------ counters ----

    def _count_boot(self):
        """Adds this boot (and the abrupt shutdown before it) to the settings counters, once."""
        st = self.runstate
        if st['counted']:
            return
        self._set_count('boots', self.counts['boots'] + 1)
        if st['previous_shutdown'] == 'abrupt':
            self._set_count('abrupt', self.counts['abrupt'] + 1)
        st.mark_counted()

    def _migrate(self):
        """Once: takes over VenusOS-PiPower and the CPU part of VenusOS-TemperatureService."""
        st = self.runstate
        counts = migrate.pipower_counts(self.pipower_state, st['boot_id'])
        if counts is not None:
            for key in COUNTERS:
                if counts[key]:
                    self._set_count(key, self.counts[key] + counts[key])
            if counts['last_abrupt_seen'] is not None and st['last_abrupt_seen'] is None:
                st.data['last_abrupt_seen'] = counts['last_abrupt_seen']
            log.info('VenusOS-PiPower counters taken over: %d under-voltage(s), %d abrupt shutdown(s), '
                     '%d boot(s)', counts['uv_total'], counts['abrupt'], counts['boots'])
        st.mark_migrated()                  # from here on, nothing can be counted twice
        if counts is not None:
            migrate.retire_pipower_state(self.pipower_state)
        try:
            store = self.store or migrate.LocalSettingsStore(self.bus)
            old = store.get(migrate.PIPOWER_SETTINGS)
            if old:
                store.remove(migrate.PIPOWER_SETTINGS, list(old))
                log.info('VenusOS-PiPower settings removed')
            ttype, name = migrate.old_temperature_settings(store, migrate.OLD_CPU_SETTINGS)
            if ttype is not None:
                self.settings['temperature_type'] = ttype
            if name:
                self.settings['name'] = name
        except Exception:
            log.exception('the settings of the former packages could not all be taken over')

    def _set_count(self, key, value):
        self.counts[key] = value
        self.settings[key] = value

    def sync_undervoltages(self):
        """Adds to the settings total the under-voltages of this boot not added yet."""
        if self.counts is None:
            return 0
        missing = self.col.uv_boot - self.runstate['uv_boot']
        if missing <= 0:
            return 0
        self._set_count('uv_total', self.counts['uv_total'] + missing)
        self.runstate.set_uv_boot(self.col.uv_boot)
        return missing

    def show_info_cards(self, on):
        # /Pi/Controls/ShowInfo: every indicator in the Switches pane, or none
        value = 1 if on else 0
        for ind in self.indicators:
            self.settings[ind.ident + '/show'] = value
            path = ind.base + '/Settings/ShowUIInput'
            if self.svc is not None and path in self.paths:
                self.svc[path] = value
        log.info('readings %s the Switches pane', 'shown in' if on else 'hidden from')

    def reset_counters(self):
        """/Pi/Controls/ResetCounters: under-voltages and abrupt shutdowns back to zero, with the
        time of the last abrupt shutdown. The boots are still counted."""
        if self.counts is None:
            return
        self._set_count('uv_total', 0)
        self._set_count('abrupt', 0)
        self.runstate.clear_last_abrupt()
        log.warning('counters reset from the GUI (under-voltages, abrupt shutdowns)')
        self.apply()

    def counters(self):
        n, st = self.counts or {}, self.runstate
        return {
            'uv_boot': self.col.uv_boot,
            'uv_total': n.get('uv_total'),
            'abrupt': n.get('abrupt'),
            'boots': n.get('boots'),
            'previous_shutdown': {'clean': 0, 'abrupt': 1}.get(st['previous_shutdown']),
            'last_abrupt': None if st['last_abrupt_seen'] is None else int(st['last_abrupt_seen']),
        }

    # ------------------------------------------------------------------ readings ----

    def alarm_changed(self):
        """The under-voltage alarm changed (collector.sample() returned True): count, show at once."""
        if self.col.alarm:
            log.warning('under-voltage detected (%d this boot), supply %s V', self.col.uv_boot, self.col.supply)
        else:
            log.info('voltage normalised, supply %s V', self.col.supply)
        self.sync_undervoltages()
        self._refresh_undervoltage()

    def _refresh_undervoltage(self):
        """Publishes the under-voltage values now, without waiting for the next snapshot."""
        uv = at('power', 'undervoltage')(self.snap, {})
        if uv is not None:
            uv.update({'now': self.col.alarm, 'events_since_boot': self.col.uv_boot,
                       'last_event': None if self.col.uv_last is None else round(self.col.uv_last)})
        self.apply()

    def publish(self):
        """Every 30 s: a new snapshot, published."""
        self.snap = self.col.snapshot(onewire=False)
        self.apply()

    def heartbeat(self):
        """Every 5 minutes: time last seen alive, and under-voltages the polling missed."""
        self.runstate.heartbeat(self.clock())
        self.col.check_kernel()
        missing = self.sync_undervoltages()
        if missing:
            log.warning('%d under-voltage(s) found in the kernel log, now counted', missing)
            self._refresh_undervoltage()

    def values(self):
        s, c = self.snap, self.counters()
        cpu = at('thermal', 'cpu')(s, c)
        out = {'/Temperature': cpu, '/Status': common.STATUS_OK if cpu is not None else common.STATUS_UNKNOWN}
        for ind in self.indicators:
            out[ind.base + '/Value'] = plain(ind.get(s, c))
        for path, get, _text in PI_PATHS:
            out[path] = plain(get(s, c))
        rails = at('power', 'pmic', 'rails')(s, c) or {}
        for rail in self.rails:
            for key, name in (('voltage', 'Voltage'), ('current', 'Current'), ('power', 'Power')):
                out['/Pi/Pmic/%s/%s' % (rail, name)] = (rails.get(rail) or {}).get(key)
        return out

    def apply(self):
        if self.svc is None:
            return
        values = self.values()
        with self.svc as s:
            for path, value in values.items():
                if path in self.paths and s[path] != value:
                    s[path] = value

    # --------------------------------------------------------------------- build ----

    def _text(self, path):
        for ind in INDICATORS:
            if path == ind.base + '/Value':
                return ind.text
        for p, _get, text in PI_PATHS:
            if p == path:
                return text
        if path.startswith('/Pi/Pmic/'):
            return {'Voltage': V, 'Current': A, 'Power': W}.get(path.rsplit('/', 1)[1])
        if path == '/Temperature':
            return C
        return None

    def _build(self, VeDbusService, conn):
        svc = VeDbusService(SERVICE_NAME, bus=conn, register=False)
        paths = set()

        def add(path, value, **kw):
            svc.add_path(path, value, **kw)
            paths.add(path)

        ident = self.snap.get('identity') or {}
        add('/Mgmt/ProcessName', common.PROCESS_NAME)
        add('/Mgmt/ProcessVersion', common.VERSION)
        add('/Mgmt/Connection', CONNECTION)
        add('/DeviceInstance', self.instance)
        add('/ProductId', PRODUCT_ID, gettextcallback=common.fmt('0x%X'))
        add('/ProductName', ident.get('product_name') or 'Raspberry Pi')
        add('/CustomName', str(self.settings['name']), writeable=True,
            onchangecallback=self._writer('name', common.valid_text))
        add('/Serial', ident.get('serial'))
        add('/HardwareVersion', at('hardware', 'board', 'revision')(self.snap, {}))
        add('/Connected', 1)
        add('/TemperatureType', int(self.settings['temperature_type']), writeable=True,
            onchangecallback=self._writer('temperature_type', common.valid_temperature_type),
            gettextcallback=common.choice(common.TEMPERATURE_TYPES))
        for ind in self.indicators:
            for path, value in sorted(ind.static_paths().items()):
                add(path, value, gettextcallback=common.choice(common.TYPE_TEXT)
                    if path.endswith('/Settings/Type') else None)
            for suffix, key, valid in USER_SETTINGS:
                skey = '%s/%s' % (ind.ident, key)
                add('%s/Settings/%s' % (ind.base, suffix), self._setting(skey), writeable=True,
                    onchangecallback=self._writer(skey, valid),
                    gettextcallback=common.show_ui if suffix == 'ShowUIInput' else None)
        self.controls.add_paths(add)
        for path, value in sorted(self.values().items()):
            add(path, value, gettextcallback=self._text(path))
        svc.register()
        self.paths = paths
        return svc

    def _setting(self, key):
        value = self.settings[key]
        return str(value) if isinstance(value, str) else int(value)

    # ------------------------------------------------------------- GUI settings ----

    def _writer(self, key, valid):
        """onchangecallback of a writeable path: True accepts the value, False makes D-Bus refuse it."""
        def write(path, value):
            if not valid(value):
                log.info('%s: value %r refused', path, value)
                return False
            try:
                self.settings[key] = str(value) if isinstance(value, str) else int(value)
            except Exception:
                log.exception('%s: cannot save %r', path, value)
                return False
            return True
        return write

    def _setting_changed(self, setting, old, new):
        if self.settings is not None:
            self.settings.signalled(setting)
        if self.svc is None:
            return
        if setting == 'instance':
            try:
                instance = common.parse_instance(new)
            except (ValueError, IndexError):
                log.warning('unexpected ClassAndVrmInstance %r', new)
                return
            # localsettings also signals a setting it has just created (same value): not a change
            if instance != self.instance:
                self.instance = instance
                self.svc['/DeviceInstance'] = instance
                log.info('device instance changed to %d', instance)
            return
        if setting in COUNTERS:
            # our own writes coming back, or a change made elsewhere (dbus-spy...)
            if new is not None and self.counts is not None and self.counts.get(setting) != int(new):
                self.counts[setting] = int(new)
                self.apply()
            return
        if self.controls.setting_changed(setting, new):
            return
        path = self.paths_of_settings.get(setting)
        if path is None or new is None:
            return
        value = str(new) if isinstance(new, str) else int(new)
        if self.svc[path] != value:
            self.svc[path] = value
