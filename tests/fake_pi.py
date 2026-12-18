"""A fake Raspberry Pi 5 for the tests: a file tree shaped like /sys, /proc... (values read on
the van's Pi 5 under Venus OS v3.85 on 22/11/2026) and a fake firmware mailbox."""

import collections
import os
import shutil
import struct
import tempfile

import firmware

PMIC_ADC = """ 3V7_WL_SW_A current(0)=0.05757987A
   3V3_SYS_A current(1)=0.21275270A
  VDD_CORE_A current(7)=0.58938000A
      HDMI_A current(22)=0.01868130A
 3V7_WL_SW_V volt(8)=3.71091200V
   3V3_SYS_V volt(9)=3.31838500V
  VDD_CORE_V volt(15)=0.75159880V
      HDMI_V volt(23)=5.35598000V
     EXT5V_V volt(24)=5.36670000V
      BATT_V volt(25)=0.0
"""

VERSION = """2026/05/11 12:20:02
Copyright (c) 2012 Broadcom
version 66f33f7e (release) (embedded)
"""

KMSG = [
    b'6,1,0,-;Booting Linux on physical CPU 0x0',
    b'2,520,24100000,-;hwmon hwmon3: Undervoltage detected!',
    b'6,521,30000000,-;hwmon hwmon3: Voltage normalised',
    b'2,522,95500000,-;hwmon hwmon3: Undervoltage detected!\n SUBSYSTEM=platform',
    b'6,523,96000000,-;some driver: not an Undervoltage detected! message really',
]

FILES = {
    'sys/class/hwmon/hwmon0/name': 'cpu_thermal',
    'sys/class/hwmon/hwmon0/temp1_input': '43550',
    'sys/class/hwmon/hwmon1/name': 'rp1_adc',
    'sys/class/hwmon/hwmon1/temp1_input': '51404',
    'sys/class/hwmon/hwmon2/name': 'w1_slave_temp',
    'sys/class/hwmon/hwmon2/temp1_input': '16062',
    'sys/class/hwmon/hwmon3/name': 'rpi_volt',
    'sys/class/hwmon/hwmon3/in0_lcrit_alarm': '0',
    'sys/class/thermal/thermal_zone0/type': 'cpu-thermal',
    'sys/class/thermal/thermal_zone0/temp': '43550',
    'sys/class/rtc/rtc0/battery_voltage': '2564',
    'sys/class/rtc/rtc0/charging_voltage': '0',
    'sys/devices/system/cpu/online': '0-3',
    'sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq': '1500000',
    'sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq': '2400000',
    'sys/devices/system/cpu/cpu0/cpufreq/scaling_governor': 'ondemand',
    'sys/bus/w1/devices/w1_bus_master1/w1_master_slaves': '28-00000036c9eb',
    'sys/bus/w1/devices/28-00000036c9eb/temperature': '16000',
    'sys/bus/usb/devices/usb1/idVendor': '1d6b',
    'sys/bus/usb/devices/usb1/idProduct': '0002',
    'sys/bus/usb/devices/1-1/idVendor': '1546',
    'sys/bus/usb/devices/1-1/idProduct': '01a7',
    'sys/bus/usb/devices/1-1/manufacturer': 'u-blox AG - www.u-blox.com',
    'sys/bus/usb/devices/1-1/product': 'u-blox 7 - GPS/GNSS Receiver',
    'sys/bus/usb/devices/1-1/speed': '12',
    'sys/bus/usb/devices/1-1:1.0/bInterfaceClass': '02',
    'sys/bus/usb/devices/1-2.1/idVendor': '1a86',
    'sys/bus/usb/devices/1-2.1/idProduct': '7523',
    'sys/bus/usb/devices/1-2.1/product': 'USB Serial',
    'sys/bus/usb/devices/1-2.1/speed': '12',
    'sys/block/mmcblk0/size': '62309376',
    'sys/block/mmcblk0/stat': '18320 4612 852972 370582 7761 9161 138097 62149 0 21028 432731',
    'sys/block/mmcblk0/device/name': 'SN32G',
    'sys/block/mmcblk0/device/type': 'SD',
    'sys/block/mmcblk0/device/manfid': '0x000003',
    'sys/block/mmcblk0/device/oemid': '0x5344',
    'sys/block/mmcblk0/device/date': '09/2022',
    'proc/device-tree/model': 'Raspberry Pi 5 Model B Rev 1.1\0',
    'proc/device-tree/serial-number': 'f8222caaf6317d6e\0',
    'proc/device-tree/system/linux,revision': struct.pack('>I', 0x00d04171),
    'proc/device-tree/chosen/power/max_current': struct.pack('>I', 5000),
    'proc/device-tree/chosen/power/usb_max_current_enable': struct.pack('>I', 1),
    'proc/device-tree/chosen/power/usb_over_current_detected': struct.pack('>I', 0),
    'proc/device-tree/chosen/power/sd_overcurrent': struct.pack('>I', 0),
    'proc/device-tree/chosen/power/power_reset': struct.pack('>I', 0),
    'proc/device-tree/chosen/power/usbpd_power_data_objects': struct.pack('>I', 0x3e0191f4) + b'\0' * 24,
    'proc/device-tree/chosen/bootloader/version': '66f33f7e651cf482a26fb2c931a7587bb14e71db\0',
    'proc/device-tree/chosen/bootloader/build-timestamp': struct.pack('>I', 0x6a01bb62),
    'proc/device-tree/chosen/bootloader/update-timestamp': struct.pack('>I', 0),
    'proc/device-tree/chosen/bootloader/boot-mode': struct.pack('>I', 1),
    'proc/device-tree/chosen/bootloader/rsts': struct.pack('>I', 0x1000),
    'proc/cpuinfo': 'Revision\t: d04171\nModel\t\t: Raspberry Pi 5 Model B Rev 1.1\n',
    'proc/meminfo': 'MemTotal:        8255040 kB\nMemFree:         6909808 kB\nMemAvailable:    7298672 kB\n',
    'proc/stat': 'cpu  14460 0 10528 943720 2667 7955 617 0 0 0\ncpu0 1 2 3 4\nbtime 1795359096\n',
    'proc/loadavg': '0.93 0.96 0.94 1/466 14714',
    'proc/uptime': '2458.67 9437.20',
    'proc/sys/kernel/osrelease': '6.12.25-rpi-venus-2',
    'proc/sys/kernel/random/boot_id': '67a8fa5d-4f40-4afe-8990-93d4f76c1464',
    'opt/victronenergy/version': 'v3.85\nVictron Energy\n20261022164917\n',
    'proc/device-tree/leds/led-act/label': 'ACT\0',
    'proc/device-tree/leds/led-act/linux,default-trigger': 'mmc0\0',
    'proc/device-tree/leds/led-act/default-state': 'off\0',
    'proc/device-tree/leds/led-pwr/label': 'PWR\0',
    'proc/device-tree/leds/led-pwr/linux,default-trigger': 'none\0',
    'proc/device-tree/leds/led-pwr/default-state': 'off\0',
    'sys/class/leds/ACT/trigger': 'none rc-feedback [mmc0] timer',
    'sys/class/leds/ACT/brightness': '0',
    'sys/class/leds/PWR/trigger': '[none] rc-feedback mmc0 timer',
    'sys/class/leds/PWR/brightness': '0',
    'sys/devices/system/cpu/cpufreq/policy0/scaling_governor': 'ondemand',
    'sys/devices/system/cpu/cpufreq/policy0/scaling_available_governors':
        'conservative ondemand userspace powersave performance schedutil',
    'etc/venus/image-type': 'large',
    'etc/venus/machine': 'raspberrypi5',
}

StatVfs = collections.namedtuple('StatVfs', 'f_blocks f_frsize f_bavail')


class FakeMailbox(object):
    def __init__(self):
        self.throttled = 0
        self.answers = {
            'pmic_read_adc': PMIC_ADC,
            'pmic_read_adc EXT5V_V': '     EXT5V_V volt(24)=5.36804000V\n',
            'version': VERSION,
            'measure_temp pmic': "temp=40.5'C",
        }
        self.calls = []
        self.broken = False

    def get_throttled(self):
        if self.broken:
            raise OSError(5, 'Input/output error')
        return self.throttled

    def gencmd(self, command):
        self.calls.append(command)
        if self.broken:
            raise OSError(5, 'Input/output error')
        if command not in self.answers:
            raise firmware.FirmwareError('%r: gencmd error 2' % command)
        return self.answers[command]


class FakePi(object):
    """Temporary tree + mailbox; call cleanup() (or use addCleanup) when done."""

    def __init__(self, files=None):
        self.root = tempfile.mkdtemp(prefix='fakepi-')
        self.mailbox = FakeMailbox()
        self.kmsg = list(KMSG)
        self.statvfs = {'/data': StatVfs(2580810, 4096, 2430235), '/': StatVfs(2403909, 4096, 2013184)}
        for path, content in (FILES if files is None else files).items():
            self.write(path, content)

    def write(self, path, content):
        if os.name == 'nt' and ':' in path:
            return                  # USB interface directories ("1-1:1.0") cannot exist on Windows
        full = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, 'wb') as f:
            f.write(content if isinstance(content, bytes) else content.encode('utf-8'))

    def remove(self, path):
        full = os.path.join(self.root, path)
        if os.path.isdir(full):
            shutil.rmtree(full)
        elif os.path.exists(full):
            os.remove(full)

    def fake_statvfs(self, mount):
        if mount not in self.statvfs:
            raise OSError(2, 'No such file or directory')
        return self.statvfs[mount]

    def sources(self):
        import sources
        return sources.PiSources(mailbox=self.mailbox, root=self.root, statvfs=self.fake_statvfs,
                                 kmsg_reader=lambda path: iter(self.kmsg))

    def read(self, path):
        with open(os.path.join(self.root, path), encoding='utf-8') as f:
            return f.read()

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)
