"""Everything RpiMonitor reads from the Raspberry Pi and Venus OS: one method per source.

Each method returns None (or an empty list) when its source is missing (other Raspberry Pi
model, no fan, firmware refusal...) and logs the problem once; it never raises. All paths
are relative to `root` so the tests can use a fake tree.

Costs measured on the Pi 5 (Venus OS v3.85): get_throttled 1 ms, pmic_read_adc EXT5V_V 3 ms,
full pmic_read_adc 23 ms, measure_temp pmic 2 ms, one 1-Wire temperature ~800 ms (the
sensor converts on each read: never read it in a loop that must stay fast).
"""

import errno
import glob
import logging
import os
import re
import struct

import decoders
import firmware

log = logging.getLogger('rpimonitor.sources')

KERNEL_UNDERVOLTAGE = b'Undervoltage detected!'


# ------------------------------------------------------------------------ helpers ----

def read_text(path):
    try:
        with open(path, 'rb') as f:
            return f.read().decode('utf-8', 'replace').strip('\0\n ')
    except OSError:
        return None


def read_bytes(path):
    try:
        with open(path, 'rb') as f:
            return f.read()
    except OSError:
        return None


def read_be32(path):
    """Device-tree cell (big-endian u32), None when absent."""
    raw = read_bytes(path)
    if raw is None or len(raw) < 4:
        return None
    return struct.unpack('>I', raw[:4])[0]


def read_int(path, base=10):
    text = read_text(path)
    try:
        return int(text, base)
    except (TypeError, ValueError):
        return None


def kernel_undervoltage(records):
    """rpi_volt "Undervoltage detected!" messages in kmsg records ("prio,seq,usec,flags;text"
    followed by optional " KEY=value" lines) -> (count, seconds since boot of the last one)."""
    count, last = 0, None
    for record in records:
        head, _, rest = record.partition(b';')
        text = rest.split(b'\n', 1)[0].rstrip()
        if text.endswith(KERNEL_UNDERVOLTAGE):
            count += 1
            try:
                last = int(head.split(b',')[2]) / 1e6
            except (IndexError, ValueError):
                pass
    return count, last


def kmsg_records(path='/dev/kmsg'):
    """All the records left in the kernel ring buffer (one record per read on /dev/kmsg)."""
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0))
    try:
        while True:
            try:
                record = os.read(fd, 8192)
            except OSError as e:
                if e.errno == errno.EPIPE:      # record overwritten while reading: next one
                    continue
                if e.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    return
                raise
            if not record:
                return
            yield record
    finally:
        os.close(fd)


class PiSources(object):
    def __init__(self, mailbox=None, root='/', statvfs=None, kmsg_reader=None):
        self.mailbox = mailbox or firmware.Mailbox()
        self.root = root
        self._statvfs = statvfs or os.statvfs
        self._kmsg_reader = kmsg_reader or kmsg_records
        self._hwmon = {}
        self._warned = set()

    def path(self, *parts):
        return os.path.join(self.root, *parts)

    def _warn_once(self, key, message, *args):
        if key not in self._warned:
            self._warned.add(key)
            log.warning(message, *args)

    def _ok(self, key):
        if key in self._warned:
            self._warned.discard(key)
            log.info('%s readable again', key)

    def _gencmd(self, key, command):
        try:
            text = self.mailbox.gencmd(command)
        except Exception as e:
            self._warn_once(key, '%s (%s) unreadable: %s', key, command, e)
            return None
        self._ok(key)
        return text

    def hwmon(self, name):
        """Directory of the hwmon device called `name` (cached, looked up again if it went)."""
        d = self._hwmon.get(name)
        if d and os.path.isdir(d):
            return d
        for d in sorted(glob.glob(self.path('sys', 'class', 'hwmon', 'hwmon*'))):
            if read_text(os.path.join(d, 'name')) == name:
                self._hwmon[name] = d
                return d
        self._hwmon.pop(name, None)
        return None

    def _hwmon_value(self, name, attribute, scale=1.0):
        d = self.hwmon(name)
        value = read_int(os.path.join(d, attribute)) if d else None
        return None if value is None else value / scale

    # ===================================================== power (read every second) ====

    def undervoltage_alarm(self):
        """1 while the kernel sees an under-voltage (bit 16 of its last get_throttled)."""
        value = self._hwmon_value('rpi_volt', 'in0_lcrit_alarm')
        if value is None:
            self._warn_once('under-voltage alarm', 'hwmon rpi_volt in0_lcrit_alarm not found')
            return None
        self._ok('under-voltage alarm')
        return 1 if value else 0

    def throttled(self):
        try:
            value = self.mailbox.get_throttled()
        except Exception as e:
            self._warn_once('throttled', 'get_throttled failed: %s', e)
            return None
        self._ok('throttled')
        return value

    def supply_voltage(self):
        """5 V input (PMIC ADC channel EXT5V_V, Raspberry Pi 5 only)."""
        text = self._gencmd('supply voltage', 'pmic_read_adc EXT5V_V')
        value = firmware.parse_pmic_adc(text).get('EXT5V_V') if text is not None else None
        if text is not None and value is None:
            self._warn_once('supply voltage', 'no EXT5V_V channel (not a Raspberry Pi 5?)')
        return None if value is None else round(value, 3)

    # ============================================================== power (periodic) ====

    def pmic_adc(self):
        """Every PMIC ADC channel: {'EXT5V_V': 5.36, 'VDD_CORE_A': 0.59, ...}, None if none."""
        text = self._gencmd('PMIC ADC', 'pmic_read_adc')
        values = firmware.parse_pmic_adc(text) if text is not None else {}
        return values or None

    def kernel_undervoltage(self):
        """(events since boot, seconds since boot of the last one) from the kernel log."""
        try:
            result = kernel_undervoltage(self._kmsg_reader(self.path('dev', 'kmsg')))
        except OSError as e:
            self._warn_once('kernel log', 'kernel log unreadable: %s', e)
            return None, None
        self._ok('kernel log')
        return result

    def rtc(self):
        """Raspberry Pi 5 RTC backup battery: voltage and charging voltage (V, 0 = charging off).
        The driver gives microvolts (like dtparam=rtc_bbat_vchg=3000000): 2564 is 2.6 mV, i.e.
        no battery, which the PMIC channel BATT_V confirms."""
        base = self.path('sys', 'class', 'rtc', 'rtc0')
        battery = read_int(os.path.join(base, 'battery_voltage'))
        if battery is None:
            return None
        charging = read_int(os.path.join(base, 'charging_voltage'))
        volts = battery / 1e6
        return {'battery_voltage': round(volts, 3),
                'battery_present': volts >= 1.0,
                'charging_voltage': None if charging is None else round(charging / 1e6, 3)}

    # ======================================================================== thermal ====

    def cpu_temperature(self):
        zones = sorted(glob.glob(self.path('sys', 'class', 'thermal', 'thermal_zone*')))
        chosen = None
        for zone in zones:
            if read_text(os.path.join(zone, 'type')) == 'cpu-thermal':
                chosen = zone
                break
        if chosen is None and zones:
            chosen = zones[0]
        value = read_int(os.path.join(chosen, 'temp')) if chosen else None
        if value is None:
            self._warn_once('CPU temperature', 'no CPU thermal zone')
            return None
        self._ok('CPU temperature')
        return round(value / 1000.0, 1)

    def pmic_temperature(self):
        text = self._gencmd('PMIC temperature', 'measure_temp pmic')
        return firmware.parse_number(text) if text is not None else None

    def rp1_temperature(self):
        """RP1 (the Raspberry Pi 5 I/O chip: USB, Ethernet, GPIO) temperature."""
        value = self._hwmon_value('rp1_adc', 'temp1_input', 1000.0)
        return None if value is None else round(value, 1)

    def nvme_temperature(self):
        value = self._hwmon_value('nvme', 'temp1_input', 1000.0)
        return None if value is None else round(value, 1)

    def fan(self):
        """Active cooler (hwmon pwmfan): {'rpm', 'pwm_percent'}, None without a fan."""
        d = self.hwmon('pwmfan')
        if d is None:
            return None
        rpm = read_int(os.path.join(d, 'fan1_input'))
        pwm = read_int(os.path.join(d, 'pwm1'))
        return {'rpm': rpm, 'pwm_percent': None if pwm is None else round(pwm * 100.0 / 255, 1)}

    def onewire(self):
        """1-Wire temperature sensors (DS18B20...): [{'id', 'family', 'temperature'}].
        SLOW: each reading makes the sensor convert (~800 ms at 12 bits)."""
        sensors = []
        base = self.path('sys', 'bus', 'w1', 'devices')
        for d in sorted(glob.glob(os.path.join(base, '*-*'))):
            sensor_id = os.path.basename(d)
            if not re.match(r'^[0-9a-f]{2}-[0-9a-f]+$', sensor_id):
                continue
            if not os.path.exists(os.path.join(d, 'temperature')):
                continue                                    # not a temperature sensor
            value = read_int(os.path.join(d, 'temperature'))
            sensors.append({'id': sensor_id, 'family': sensor_id[:2],
                            'temperature': None if value is None else round(value / 1000.0, 2)})
        return sensors

    # ============================================================================ CPU ====

    def cpu_frequency(self):
        base = self.path('sys', 'devices', 'system', 'cpu', 'cpu0', 'cpufreq')
        current = read_int(os.path.join(base, 'scaling_cur_freq'))
        if current is None:
            return None
        maximum = read_int(os.path.join(base, 'cpuinfo_max_freq'))
        return {'current_mhz': current / 1000.0,
                'max_mhz': None if maximum is None else maximum / 1000.0,
                'governor': read_text(os.path.join(base, 'scaling_governor'))}

    def cpu_times(self):
        """(busy, total) jiffies of all CPUs, from the first line of /proc/stat."""
        text = read_text(self.path('proc', 'stat'))
        try:
            fields = [int(x) for x in text.splitlines()[0].split()[1:]]
        except (AttributeError, IndexError, ValueError):
            return None
        idle = fields[3] + (fields[4] if len(fields) > 4 else 0)     # idle + iowait
        total = sum(fields[:8])                                       # without guest time
        return total - idle, total

    def cpu_count(self):
        text = read_text(self.path('sys', 'devices', 'system', 'cpu', 'online'))
        try:
            count = 0
            for part in text.split(','):
                first, _, last = part.partition('-')
                count += int(last or first) - int(first) + 1
            return count
        except (AttributeError, ValueError):
            return None

    def load_average(self):
        text = read_text(self.path('proc', 'loadavg'))
        try:
            return [float(x) for x in text.split()[:3]]
        except (AttributeError, ValueError):
            return None

    # ======================================================================= memory ====

    def memory(self):
        """{'total_mb', 'available_mb', 'used_mb', 'used_percent'} from /proc/meminfo."""
        text = read_text(self.path('proc', 'meminfo')) or ''
        values = {}
        for line in text.splitlines():
            match = re.match(r'^(\w+):\s+(\d+)\s*kB', line)
            if match:
                values[match.group(1)] = int(match.group(2)) / 1024.0
        total, available = values.get('MemTotal'), values.get('MemAvailable')
        if not total or available is None:
            self._warn_once('memory', '/proc/meminfo unreadable')
            return None
        used = total - available
        return {'total_mb': round(total), 'available_mb': round(available), 'used_mb': round(used),
                'used_percent': round(used * 100.0 / total, 1)}

    # ====================================================================== storage ====

    def filesystem(self, mount):
        try:
            st = self._statvfs(mount)
        except OSError as e:
            self._warn_once('filesystem ' + mount, '%s unreadable: %s', mount, e)
            return None
        total = st.f_blocks * st.f_frsize / 1e6
        free = st.f_bavail * st.f_frsize / 1e6
        if total <= 0:
            return None
        return {'total_mb': round(total), 'free_mb': round(free), 'free_percent': round(free * 100.0 / total, 1)}

    def sd_card(self, device='mmcblk0'):
        block = self.path('sys', 'block', device)
        sectors = read_int(os.path.join(block, 'size'))
        if sectors is None:
            return None
        dev = os.path.join(block, 'device')
        manfid = read_int(os.path.join(dev, 'manfid'), 16)
        return {'name': read_text(os.path.join(dev, 'name')),
                'type': read_text(os.path.join(dev, 'type')),
                'manufacturer': decoders.sd_manufacturer(manfid),
                'oem_id': read_text(os.path.join(dev, 'oemid')),
                'date': read_text(os.path.join(dev, 'date')),
                'size_gb': round(sectors * 512 / 1e9, 1)}

    def written_mb(self, device='mmcblk0'):
        """Data written to the device since boot (MB): sectors written, 7th field of stat."""
        text = read_text(self.path('sys', 'block', device, 'stat'))
        try:
            return round(int(text.split()[6]) * 512 / 1e6, 1)
        except (AttributeError, IndexError, ValueError):
            return None

    # ====================================================================== hardware ====

    def model(self):
        return read_text(self.path('proc', 'device-tree', 'model'))

    def serial(self):
        return read_text(self.path('proc', 'device-tree', 'serial-number'))

    def revision(self):
        code = read_be32(self.path('proc', 'device-tree', 'system', 'linux,revision'))
        if code is not None:
            return code
        text = read_text(self.path('proc', 'cpuinfo')) or ''
        match = re.search(r'^Revision\s*:\s*([0-9a-fA-F]+)', text, re.M)
        return int(match.group(1), 16) if match else None

    def firmware_version(self):
        text = self._gencmd('firmware version', 'version')
        return firmware.parse_version(text) if text is not None else None

    def bootloader(self):
        base = self.path('proc', 'device-tree', 'chosen', 'bootloader')
        if not os.path.isdir(base):
            return None
        version = read_text(os.path.join(base, 'version'))
        mode = read_be32(os.path.join(base, 'boot-mode'))
        rsts = read_be32(os.path.join(base, 'rsts'))
        updated = read_be32(os.path.join(base, 'update-timestamp'))
        return {'version': version[:8] if version else None,
                'build_time': read_be32(os.path.join(base, 'build-timestamp')),
                'update_time': updated or None,
                'boot_mode': decoders.boot_mode_text(mode),
                'reset_register': None if rsts is None else '0x%x' % rsts,
                'reset_reason': decoders.reset_reason(rsts)}

    def power_supply(self):
        """What the bootloader learnt from the power supply at power-on (chosen/power)."""
        base = self.path('proc', 'device-tree', 'chosen', 'power')
        if not os.path.isdir(base):
            return None
        max_ma = read_be32(os.path.join(base, 'max_current'))
        reset = read_be32(os.path.join(base, 'reset_event'))       # name in the documentation
        if reset is None:
            reset = read_be32(os.path.join(base, 'power_reset'))   # name seen on Venus OS v3.85
        return {
            'max_current': None if max_ma is None else max_ma / 1000.0,
            'usb_current_limit_high': read_be32(os.path.join(base, 'usb_max_current_enable')),
            'usb_over_current_at_boot': read_be32(os.path.join(base, 'usb_over_current_detected')),
            'sd_over_current_at_boot': read_be32(os.path.join(base, 'sd_overcurrent')),
            'reset_event': reset,
            'pd_offers': decoders.decode_pdos(read_bytes(os.path.join(base, 'usbpd_power_data_objects'))),
        }

    def usb_devices(self):
        """USB devices plugged in (root hubs left out): [{'port', 'id', 'name', 'speed_mbps'}]."""
        devices = []
        for d in sorted(glob.glob(self.path('sys', 'bus', 'usb', 'devices', '*'))):
            port = os.path.basename(d)
            if port.startswith('usb') or ':' in port:
                continue
            vendor = read_text(os.path.join(d, 'idVendor'))
            if vendor is None:
                continue
            name = ' '.join(x for x in (read_text(os.path.join(d, 'manufacturer')),
                                         read_text(os.path.join(d, 'product'))) if x)
            speed = read_text(os.path.join(d, 'speed'))
            devices.append({'port': port,
                            'id': '%s:%s' % (vendor, read_text(os.path.join(d, 'idProduct'))),
                            'name': name or None,
                            'speed_mbps': float(speed) if speed and re.match(r'^[0-9.]+$', speed) else None})
        return devices

    # ======================================================================= software ====

    def venus(self):
        lines = (read_text(self.path('opt', 'victronenergy', 'version')) or '').splitlines()
        if not lines:
            return None
        return {'version': lines[0].strip(),
                'build': lines[2].strip() if len(lines) > 2 else None,
                'image_type': read_text(self.path('etc', 'venus', 'image-type')),
                'machine': read_text(self.path('etc', 'venus', 'machine'))}

    def kernel(self):
        return read_text(self.path('proc', 'sys', 'kernel', 'osrelease'))

    # ========================================================================= system ====

    def uptime(self):
        text = read_text(self.path('proc', 'uptime'))
        try:
            return float(text.split()[0])
        except (AttributeError, IndexError, ValueError):
            return None

    def boot_time(self):
        """Unix time of the boot, as the kernel computes it now (right once the clock is)."""
        text = read_text(self.path('proc', 'stat')) or ''
        match = re.search(r'^btime\s+(\d+)', text, re.M)
        return int(match.group(1)) if match else None

    def boot_id(self):
        return read_text(self.path('proc', 'sys', 'kernel', 'random', 'boot_id'))
