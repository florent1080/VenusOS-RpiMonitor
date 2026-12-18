# VenusOS-RpiMonitor

Shows the Raspberry Pi that runs Venus OS as one device, **"Raspberry Pi 5"**, with everything
about it: CPU temperature, 5 V supply and under-voltages, throttling, PMIC rails, CPU, memory,
storage, hardware and software versions. A **Maintenance** page under the device holds the
controls (LEDs, CPU power saving, reset of the counters, reboot). It also publishes the
**1-Wire temperature sensors** (DS18B20...).

Everything is native Venus OS: no patched GUI file; the Maintenance page is a gui-v2 plugin, the
mechanism Venus OS has for that. It shows on the GX display and in the VRM remote console, and
goes to MQTT like any other device. Tested on Venus OS v3.85 (gui-v2 1.3.22) on a Raspberry Pi 5.
Installed with [SetupHelper](https://github.com/kwindrem/SetupHelper).

It replaces two packages, which must be uninstalled first (see [Replacing...](#replacing-venusos-pipower-and-venusos-temperatureservice)):
[VenusOS-PiPower](https://github.com/florent1080/VenusOS-PiPower) and
[VenusOS-TemperatureService](https://github.com/Rikkert-RS/VenusOS-TemperatureService).

## What appears in Venus OS

**Settings > Devices > Raspberry Pi 5** is a temperature sensor (the CPU) like any other: the
temperature, its type (*Setup*), and the VRM history of the former CPU temperature device goes on
(same class and device instance, 100). The page also has:

- **Inputs**: every reading below, with its value.
- **Maintenance**: the controls, see below.

**Switches pane**: nothing by default. The *Readings in the Switches pane* switch of the
Maintenance page adds the readings as three cards, *Pi power*, *Pi system* and *Pi temperatures*
(each reading can also be shown or hidden on its own, from its page under *Inputs*).

**1-Wire sensors**: one temperature device each ("DS18B20 1-Wire sensor"), with name, type and
offset in *Setup*. The first one keeps the device instance it had before, 101.

### Readings (Inputs)

| Name | Value |
|---|---|
| 5V supply (low) | lowest 5 V input of the last 30 s, sampled every second (PMIC ADC) |
| Under-voltage | OK / Alarm, as the kernel sees it now |
| Under-voltages (boot) / (total) | under-voltage events this boot / since installation |
| Throttling / Throttling (boot) | the most serious firmware flag now / seen since boot: OK, soft temperature limit, frequency capped, throttled, under-voltage |
| USB current limited | No / Yes: the firmware limits the USB ports to 600 mA (supply not seen as 5 A, and `usb_max_current_enable` not set) |
| Abrupt shutdowns | boots not preceded by a clean shutdown (power cut, brown-out reset, hang) |
| Pi power (PMIC) | sum of the PMIC rails (SoC, RAM...), USB devices not included |
| CPU, PMIC, RP1 I/O chip | temperatures (NVMe SSD and fan speed too when present) |
| CPU load, CPU frequency, Memory used, Free space /data, Uptime | |

### Maintenance page

At the bottom of *Settings > Devices > Raspberry Pi 5*, in English or French with the GUI:

| Item | What it does |
|---|---|
| Readings in the Switches pane | the readings as cards in the Switches pane, or not |
| LEDs | the green activity LED and the red power LED on (their defaults) or off; kept across reboots |
| CPU power saving | CPU governor `powersave` (1.5 GHz on a Pi 5) instead of the default one; kept across reboots |
| Under-voltages, Abrupt shutdowns, Last abrupt shutdown | the counters, and the last time the Pi was seen running before an abrupt shutdown |
| Reset counters | after a confirmation: under-voltages and abrupt shutdowns back to zero (the boots are still counted) |
| Reboot | gui-v2's own reboot button, as in *Settings > General* |

The LEDs and the governor are given back to their defaults when the service stops. The controls
are not switchable outputs on purpose: gui-v2 would put those in the Switches pane.

## Installation

With SetupHelper's PackageManager (Settings > PackageManager > Inactive packages > new):
package name `VenusOS-RpiMonitor`, GitHub user `florent1080`, branch/tag `latest`.

The setup installs the Maintenance page as the Venus OS app `RpiMonitor`
(`/data/apps/available/RpiMonitor`, enabled by a link in `/data/apps/enabled`).

Or by hand, as root on the GX device:

    cd /data && wget -qO - https://github.com/florent1080/VenusOS-RpiMonitor/archive/latest.tar.gz | tar -xzf -
    mv /data/VenusOS-RpiMonitor-latest /data/VenusOS-RpiMonitor
    /data/VenusOS-RpiMonitor/setup install

### 1-Wire bus

The setup adds `dtoverlay=w1-gpio,gpiopin=N` to `/u-boot/config.txt` (between
`#### VenusOS-RpiMonitor 1-Wire` lines; removed at uninstall). GPIO N is the number in
`/data/setupOptions/VenusOS-RpiMonitor/onewireGpio` if that file exists, otherwise the GPIO of the
1-Wire bus running at that moment. Nothing is added when a `w1-gpio` overlay is already active in
`config.txt`, or when no GPIO is known: then there is simply no 1-Wire bus. For a new bus:

    mkdir -p /data/setupOptions/VenusOS-RpiMonitor && echo 4 > /data/setupOptions/VenusOS-RpiMonitor/onewireGpio

then install (or reinstall) the package and reboot.

## Replacing VenusOS-PiPower and VenusOS-TemperatureService

PackageManager refuses to install RpiMonitor while either is installed (`packageDependencies`).
In PackageManager:

1. Uninstall **VenusOS-PiPower** and **VenusOS-TemperatureService**. Do not reboot yet: the 1-Wire
   bus keeps running, and RpiMonitor takes its GPIO from it (or set the option file above first).
2. Install **VenusOS-RpiMonitor**.
3. Reboot once, to check that everything comes back by itself.

At its first start, the service takes over, once:

- from VenusOS-PiPower: the counters in `/data/conf/pi-power.json` (renamed `.migrated`), without
  counting the running boot twice; its settings `/Settings/Devices/pi_power` are removed;
- from VenusOS-TemperatureService: the type and name of the CPU temperature
  (`/Settings/Temperature/1`) and of each 1-Wire sensor (`/Settings/Temperature/<serial>`), which
  are then removed. The device instances (100, 101) need nothing: the old services used them
  without reserving them, and RpiMonitor reserves the same ones.

The two old package folders stay in `/data` (remove them from PackageManager's list if wanted).

## D-Bus and MQTT

`com.victronenergy.temperature.raspberrypi` (device instance from
`/Settings/Devices/raspberrypi/ClassAndVrmInstance`, `temperature:100` by default):

- standard temperature paths: `/Temperature` (CPU), `/Status`, `/TemperatureType`, `/CustomName`...
  `/ProductId` is `0xFE05`: not a Victron product id (there is none for this), it binds the
  Maintenance page to this device;
- `/GenericInput/<id>/...`: the readings;
- `/Pi/Controls/{ShowInfo,Leds,CpuPowerSave}` (0/1, writeable) and `/Pi/Controls/ResetCounters`
  (write 1): the controls of the Maintenance page;
- `/Pi/...`: the full detail (about 120 paths): `/Pi/UnderVoltage/{Now,SinceBoot,Total,LastTime}`,
  `/Pi/Supply/*` (voltage, minimum, HDMI 5 V, USB limit, USB-PD offers...), `/Pi/Throttled/Raw`,
  `/Pi/Throttled/{Now,SinceBoot}/*`, `/Pi/Pmic/<rail>/{Voltage,Current,Power}`,
  `/Pi/Temperature/*`, `/Pi/Cpu/*`, `/Pi/Memory/*`, `/Pi/Storage/*` (filesystems, SD card),
  `/Pi/Hardware/*` (board, firmware, bootloader, RTC battery, USB devices), `/Pi/Boot/*` (count,
  time, reset reason, previous shutdown, last abrupt loss), `/Pi/Software/*`, `/Pi/System/*`.

1-Wire sensors: `com.victronenergy.temperature.w1_<serial>` (`/Settings/Devices/w1_<serial>`).

Kept in localsettings under `/Settings/Devices/raspberrypi`: device name and temperature type,
names/groups/visibility of the readings, the three switches of the Maintenance page
(`Controls/*`), and the counters (`Counters/UnderVoltages`, `Counters/AbruptShutdowns`,
`Counters/Boots`).

`python3 /data/VenusOS-RpiMonitor/src/main.py --print` prints everything the service reads, as
JSON, without D-Bus.

### Home Assistant

The Victron MQTT integrations of Home Assistant (HACS ha-victron-mqtt and the official
victron_gx) show the two `/Temperature` values (CPU, 1-Wire sensors), but they only read the paths
of their own list: none of `/GenericInput/...` or `/Pi/...`. Use HA's own MQTT integration
instead. When it already serves another broker (Zigbee2MQTT...), let that broker fetch the few
topics needed from the GX device with a bridge, for example in Mosquitto (98fe541f894b = the VRM
portal id; one line per topic, never `N/#`):

```
connection van-venus
address <GX address>:1883
clientid gx-bridge
try_private false
notifications false
cleansession true
keepalive_interval 300
topic UnderVoltage/# in 0 van/pi5/ N/98fe541f894b/temperature/100/Pi/
topic Supply/VoltageMin in 0 van/pi5/ N/98fe541f894b/temperature/100/Pi/
topic Boot/Count in 0 van/pi5/ N/98fe541f894b/temperature/100/Pi/
topic Boot/AbruptShutdowns in 0 van/pi5/ N/98fe541f894b/temperature/100/Pi/
topic throttling/Value in 0 van/pi5/ N/98fe541f894b/temperature/100/GenericInput/
```

and in HA (`mqtt:` section of `configuration.yaml`):

```yaml
binary_sensor:
  - name: "Pi under-voltage"
    unique_id: gx_pi_undervoltage
    state_topic: "van/pi5/UnderVoltage/Now"
    value_template: "{{ value_json.value }}"
    payload_on: "1"
    payload_off: "0"
    device_class: problem
sensor:
  - name: "Pi 5 V supply (30 s low)"
    unique_id: gx_pi_supply_min
    state_topic: "van/pi5/Supply/VoltageMin"
    value_template: "{{ none if value_json.value is none else value_json.value }}"
    unit_of_measurement: "V"
    device_class: voltage
    state_class: measurement
  - name: "Pi last under-voltage"
    unique_id: gx_pi_undervoltage_last
    state_topic: "van/pi5/UnderVoltage/LastTime"
    value_template: "{{ none if value_json.value is none else value_json.value | timestamp_local }}"
    device_class: timestamp
```

The GX device sends a topic when its value changes (every 30 s at most) and all of them again
every 3 minutes while an MQTT client keeps it awake (the Victron integration does): over a 4G
link, count about 1.5 MB a month per bridged topic, plus about 15 MB for one that changes all the
time, such as `Supply/VoltageMin`.

## How it measures

- **Firmware data** (5 V input, PMIC rails and temperature, throttling flags, versions) through
  the VideoCore mailbox `/dev/vcio`, with the requests `vcgencmd` would send (Venus OS has no
  vcgencmd). `get_throttled` is read with a clear mask of 0: the kernel driver `rpi_volt` clears
  the "has occurred" bits every 2 s itself, so "since boot" is what this service saw (every second).
- **Under-voltages**: rising edges of the kernel alarm `rpi_volt/in0_lcrit_alarm` (every second),
  reconciled every 5 minutes with the kernel log, which also has those of early boot.
- **Abrupt shutdowns**: at a reboot or shutdown, Venus OS stops every service and this one records
  a clean stop in `/data/conf/rpi-monitor.json` (written at once: localsettings may already be gone
  then). A boot that finds no clean stop followed a power cut, a brown-out reset or a hang.
- **Reset reason**: the PM_RSTS register the bootloader leaves in the device tree (`power-on` after
  a power cut, `watchdog` after a reboot or a hang).
- Everything else: sysfs and procfs, published every 30 s (only what changed goes out).

## Limits

- Throttling and under-voltages of the first seconds of boot, before the service starts, are seen
  only through the kernel log (under-voltages) or not at all (the other flags).
- gui-v2 1.3.22: the *Inputs* page does not show the units (V, %, W); the Switches pane does.
- The Maintenance page is written for the plugin API of gui-v2 1.3 (Venus OS v3.85). gui-v2 1.4.3
  has a new one (`Victron.GuiPlugins`): the plugin says it works up to 1.4.2, so a later gui-v2
  skips it, and the page is missing until it is ported. The service and its settings do not
  depend on it (`/Pi/Controls/...` stay usable through MQTT or dbus-spy).
- gui-v2 1.3.22 loads a new plugin at once, but keeps showing the previous version of an updated
  one: when a package update changes the plugin, the setup restarts the GUI (a few seconds).
- After a change of language, the Maintenance page is translated the next time it is opened.
- Remote console (VRM or browser): gui-v2 1.3.22 looks for the plugins once, when its MQTT
  connection is ready. That is when the GX device has sent all its values, or after 5 s at most
  (veutil's ready-state fallback timer). The plugin list comes last, so over a slow link (a GX on
  4G sends about 200 kB first) the Maintenance page is often missing there, and only a new
  connection tries again. The GX display reads the plugins from disk and always has it.
- A shutdown while the service was stopped by hand (`svc -d`) is counted as clean.

## Files and logs

| | |
|---|---|
| `/data/VenusOS-RpiMonitor` | the package (SetupHelper) |
| `/service/dbus-rpi-monitor` | the runit service |
| `/var/log/dbus-rpi-monitor/current` | log (`tai64nlocal < /var/log/dbus-rpi-monitor/current`) |
| `/data/conf/rpi-monitor.json` | run marker (clean stop, last seen alive), kept on uninstall |
| `/data/apps/available/RpiMonitor` | the Maintenance page (gui-v2 plugin), enabled by `/data/apps/enabled/RpiMonitor` |

## Development

    python -m unittest discover -s tests -v

The tests run anywhere (no D-Bus, no Raspberry Pi): fake velib (including the delayed setting
updates of Venus OS v3.85), fake firmware mailbox, fake sysfs tree.

The Maintenance page is `gui-v2/RpiMonitor/` (QML page and its English and French translations).
After changing it, rebuild `gui-v2/RpiMonitor.json` with gui-v2's plugin compiler (from the GX
device, `/opt/victronenergy/gui-v2/gui-v2-plugin-compiler.py`) and Qt's lupdate, lrelease and rcc
(for example from `pip install PySide6-Essentials`):

    python gui-v2/build.py --compiler gui-v2-plugin-compiler.py --qt-bin <PySide6 directory>
