"""Turns the raw sources into one snapshot (a JSON-friendly dict) of the Raspberry Pi.

Two rhythms:
  - sample(): every second, the cheap readings that must not miss short events: the kernel
    under-voltage alarm (rising edges counted), get_throttled (flags accumulated since start,
    because the kernel clears the firmware's own "has occurred" bits every 2 s) and the 5 V
    input (lowest value kept until the next snapshot);
  - snapshot(): every 30-60 s in the service (once for --print), everything else.
The under-voltage count since boot is reconciled with the kernel log (every 5 minutes), which
also holds the under-voltages of early boot, before RpiMonitor starts.
"""

import time

import decoders

KERNEL_CHECK_INTERVAL = 300.0


def _round(value, digits):
    return None if value is None else round(value, digits)


class Collector(object):
    def __init__(self, sources, clock=time.time, monotonic=time.monotonic):
        self.src = sources
        self.clock = clock
        self.monotonic = monotonic
        self.started = clock()
        self._static = None
        # fast readings
        self.alarm = None
        self.throttled = None
        self.throttled_seen = 0          # bits 0-3 seen set since start (own samples)
        self.supply = None
        self.supply_min = None           # lowest 5 V since the last snapshot
        # under-voltages
        self.uv_boot = 0                 # events since boot (edges, reconciled with the kernel)
        self.uv_last = None              # unix time of the last one, None if none known
        self._kernel_checked = None
        self._cpu_prev = sources.cpu_times()

    # ------------------------------------------------------------- every second ----

    def sample(self):
        """Reads the fast sources. Returns True when the under-voltage alarm changed."""
        changed = False
        alarm = self.src.undervoltage_alarm()
        if alarm is not None:
            if self.alarm is not None and alarm != self.alarm:
                changed = True
                if alarm:
                    self.uv_boot += 1
                    self.uv_last = self.clock()
            self.alarm = alarm

        value = self.src.throttled()
        if value is not None:
            self.throttled = value
            self.throttled_seen |= decoders.throttled_current(value) | decoders.throttled_sticky(value)

        volts = self.src.supply_voltage()
        if volts is not None:
            self.supply = volts
            self.supply_min = volts if self.supply_min is None else min(self.supply_min, volts)
        return changed

    def check_kernel(self, force=False):
        """Reconciles the under-voltage count with the kernel log (at most every 5 min)."""
        now = self.monotonic()
        if not force and self._kernel_checked is not None and now - self._kernel_checked < KERNEL_CHECK_INTERVAL:
            return
        self._kernel_checked = now
        count, last = self.src.kernel_undervoltage()
        if count is None:
            return
        self.uv_boot = max(self.uv_boot, count)
        boot = self.src.boot_time()
        if last is not None and boot is not None:
            when = boot + last
            self.uv_last = when if self.uv_last is None else max(self.uv_last, when)

    # ---------------------------------------------------------- read once ----

    def static(self):
        """What cannot change without a reboot."""
        if self._static is None:
            src = self.src
            code = src.revision()
            board = decoders.decode_revision(code)
            self._static = {
                'identity': {
                    'product_name': (board or {}).get('product_name') or 'Raspberry Pi',
                    'model': src.model(),
                    'serial': src.serial(),
                },
                'board': dict(board or {}, revision_code=None if code is None else '0x%x' % code),
                'firmware': src.firmware_version(),
                'bootloader': src.bootloader(),
                'power_supply': src.power_supply(),
                'sd_card': src.sd_card(),
                'venus': src.venus(),
                'kernel': src.kernel(),
                'boot_id': src.boot_id(),
                'cpu_count': src.cpu_count(),
            }
        return self._static

    # ------------------------------------------------------------- snapshot ----

    def _cpu_usage(self):
        current = self.src.cpu_times()
        previous, self._cpu_prev = self._cpu_prev, current
        if current is None or previous is None:
            return None
        busy, total = current[0] - previous[0], current[1] - previous[1]
        if total <= 0:
            return None
        return round(busy * 100.0 / total, 1)

    def snapshot(self, onewire=True):
        """Everything, as a dict. onewire=False skips the slow 1-Wire sensors (~800 ms each);
        a list given instead is used as is (read elsewhere)."""
        src = self.src
        static = self.static()
        self.check_kernel()
        if self.throttled is None or self.supply is None:
            self.sample()

        adc = src.pmic_adc() or {}
        rails = decoders.pmic_rails(adc)
        supply = static['power_supply'] or {}
        limit_high = supply.get('usb_current_limit_high')
        if limit_high is not None:
            usb_limited = 0 if limit_high else 1
        elif supply.get('max_current') is not None:
            usb_limited = 1 if supply['max_current'] < 5.0 else 0
        else:
            usb_limited = None
        throttled = self.throttled
        supply_now = self.supply if self.supply is not None else _round(adc.get('EXT5V_V'), 3)
        rtc = src.rtc()
        if rtc is None and adc.get('BATT_V') is not None:          # no RTC driver: the PMIC channel
            rtc = {'battery_voltage': round(adc['BATT_V'], 3), 'battery_present': adc['BATT_V'] >= 1.0,
                   'charging_voltage': None}
        boot = src.boot_time()
        if onewire is True:
            onewire = src.onewire()
        elif onewire is False:
            onewire = None

        snap = {
            'time': round(self.clock(), 1),
            'identity': static['identity'],
            'power': {
                'undervoltage': {
                    'now': self.alarm,
                    'events_since_boot': self.uv_boot,
                    'last_event': None if self.uv_last is None else round(self.uv_last),
                },
                'supply_voltage': {
                    'now': supply_now,
                    'min': self.supply_min if self.supply_min is not None else supply_now,
                    'hdmi_5v': _round(adc.get('HDMI_V'), 3),
                },
                'usb_limited': usb_limited,
                'power_supply': static['power_supply'],
                'throttled': {
                    'raw': None if throttled is None else '0x%x' % throttled,
                    'now': None if throttled is None else decoders.throttled_flags(decoders.throttled_current(throttled)),
                    'since_start': decoders.throttled_flags(self.throttled_seen),
                },
                'pmic': {
                    'rails': rails or None,
                    'power_w': decoders.pmic_power(rails),
                },
                'rtc': rtc,
            },
            'thermal': {
                'cpu': src.cpu_temperature(),
                'pmic': src.pmic_temperature(),
                'rp1': src.rp1_temperature(),
                'nvme': src.nvme_temperature(),
                'fan': src.fan(),
                'onewire': onewire,
            },
            'cpu': {
                'usage_percent': self._cpu_usage(),
                'load_average': src.load_average(),
                'count': static['cpu_count'],
                'frequency': src.cpu_frequency(),
                'core_voltage': _round(adc.get('VDD_CORE_V'), 3),
            },
            'memory': src.memory(),
            'storage': {
                'data': src.filesystem('/data'),
                'root': src.filesystem('/'),
                'sd_card': static['sd_card'],
                'written_mb_since_boot': src.written_mb(),
            },
            'hardware': {
                'board': static['board'],
                'firmware': static['firmware'],
                'bootloader': static['bootloader'],
                'usb_devices': src.usb_devices(),
            },
            'software': {
                'venus': static['venus'],
                'kernel': static['kernel'],
            },
            'system': {
                'uptime': src.uptime(),
                'boot_time': boot,
                'boot_id': static['boot_id'],
                'collector_started': round(self.started),
            },
        }
        self.supply_min = None          # a new window starts
        return snap
