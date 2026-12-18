"""Pure decoding of raw Raspberry Pi values (no I/O, so they are easy to test).

Sources:
  - board revision codes: Raspberry Pi documentation, "Raspberry Pi revision codes";
  - get_throttled bits: Raspberry Pi documentation, "vcgencmd get_throttled";
  - boot modes: Raspberry Pi documentation, bootloader BOOT_ORDER (chosen/bootloader/boot-mode
    uses the same codes);
  - PM_RSTS (chosen/bootloader/rsts): the watchdog reset bits HADWRQ/HADWRF/HADWRH (0x10, 0x20,
    0x40; bcm2835_wdt.c). Read on a Raspberry Pi 5 on 22/11/2026: 0x1000 after a power cut,
    0x1020 after a reboot from Venus OS (0x1000 stays set since power-on);
  - USB Power Delivery PDOs: USB PD 3.x specification, source capabilities.
"""

import struct

# ------------------------------------------------------------------ board revision ----

BOARD_TYPES = {
    0x00: 'A', 0x01: 'B', 0x02: 'A+', 0x03: 'B+', 0x04: '2 Model B', 0x06: 'CM1',
    0x08: '3 Model B', 0x09: 'Zero', 0x0a: 'CM3', 0x0c: 'Zero W', 0x0d: '3 Model B+',
    0x0e: '3 Model A+', 0x10: 'CM3+', 0x11: '4 Model B', 0x12: 'Zero 2 W', 0x13: '400',
    0x14: 'CM4', 0x15: 'CM4S', 0x17: '5', 0x18: 'CM5', 0x19: '500', 0x1a: 'CM5 Lite',
}
PROCESSORS = ('BCM2835', 'BCM2836', 'BCM2837', 'BCM2711', 'BCM2712')
MANUFACTURERS = ('Sony UK', 'Egoman', 'Embest', 'Sony Japan', 'Embest', 'Stadium')


def decode_revision(code):
    """New-style revision code (bit 23 set) -> dict, None for an old-style or missing code."""
    if code is None or not code & (1 << 23):
        return None
    board_type = (code >> 4) & 0xff
    processor = (code >> 12) & 0xf
    manufacturer = (code >> 16) & 0xf
    memory = (code >> 20) & 0x7
    name = BOARD_TYPES.get(board_type)
    return {
        'type': name if name else '0x%02x' % board_type,
        'product_name': 'Raspberry Pi %s' % name if name else None,
        'revision': '1.%d' % (code & 0xf),
        'processor': PROCESSORS[processor] if processor < len(PROCESSORS) else str(processor),
        'manufacturer': MANUFACTURERS[manufacturer] if manufacturer < len(MANUFACTURERS) else str(manufacturer),
        'memory_mb': 256 << memory,
    }


# ------------------------------------------------------------------- get_throttled ----

THROTTLED_FLAGS = (
    ('under_voltage', 0),
    ('arm_frequency_capped', 1),
    ('throttled', 2),
    ('soft_temperature_limit', 3),
)


def throttled_flags(bits):
    """Bits 0-3 (or the sticky bits shifted down) -> {'under_voltage': False, ...}."""
    return {name: bool((bits >> bit) & 1) for name, bit in THROTTLED_FLAGS}


def throttled_current(value):
    return value & 0xf


def throttled_sticky(value):
    """Bits 16-19: what happened since the last read with a clear mask, i.e. in the last 2 s
    at most on Venus OS (the kernel driver rpi_volt clears them every 2 s)."""
    return (value >> 16) & 0xf


# -------------------------------------------------------------------- boot / reset ----

BOOT_MODES = {
    0x1: 'SD card', 0x2: 'network', 0x3: 'RPIBOOT', 0x4: 'USB mass storage',
    0x5: 'USB mass storage (BCM)', 0x6: 'NVMe', 0x7: 'HTTP',
}

RSTS_POWER_ON = 0x1000
RSTS_WATCHDOG = 0x70          # HADWRQ | HADWRF | HADWRH: a watchdog reset (software reboot or hang)


def boot_mode_text(mode):
    if mode is None:
        return None
    return BOOT_MODES.get(mode, 'unknown (0x%x)' % mode)


def reset_reason(rsts):
    """PM_RSTS at boot -> 'watchdog' (reboot or hang), 'power-on', 'unknown' or None."""
    if rsts is None:
        return None
    if rsts & RSTS_WATCHDOG:
        return 'watchdog'
    if rsts & RSTS_POWER_ON:
        return 'power-on'
    return 'unknown'


# -------------------------------------------------------------------------- USB-PD ----

def decode_pdos(raw):
    """chosen/power/usbpd_power_data_objects (big-endian u32 PDOs, zero = none) -> list."""
    out = []
    raw = raw or b''
    for i in range(0, len(raw) - len(raw) % 4, 4):
        pdo = struct.unpack('>I', raw[i:i + 4])[0]
        if pdo == 0:
            continue
        kind = pdo >> 30
        if kind == 0:                                   # fixed supply
            out.append({'type': 'fixed',
                        'voltage': round(((pdo >> 10) & 0x3ff) * 0.05, 2),
                        'max_current': round((pdo & 0x3ff) * 0.01, 2)})
        elif kind == 3 and (pdo >> 28) & 3 == 0:        # programmable power supply (APDO)
            out.append({'type': 'pps',
                        'min_voltage': round(((pdo >> 8) & 0xff) * 0.1, 1),
                        'max_voltage': round(((pdo >> 17) & 0xff) * 0.1, 1),
                        'max_current': round((pdo & 0x7f) * 0.05, 2)})
        else:
            out.append({'type': 'other', 'raw': '0x%08x' % pdo})
    return out


# ------------------------------------------------------------------------ SD card ----

# a few well-known SD card manufacturer ids (the list is not public)
SD_MANUFACTURERS = {0x03: 'SanDisk', 0x1b: 'Samsung', 0x74: 'Transcend'}


def sd_manufacturer(manfid):
    if manfid is None:
        return None
    return SD_MANUFACTURERS.get(manfid, '0x%02x' % manfid)


# ------------------------------------------------------------------- PMIC rails ----

def pmic_rails(adc):
    """{'VDD_CORE_V': 0.75, 'VDD_CORE_A': 0.59, ...} -> {'VDD_CORE': {'voltage', 'current',
    'power'}} for the rails measured both ways, plus the voltage-only channels."""
    raw = {}
    for name, value in (adc or {}).items():
        if name.endswith('_V') or name.endswith('_A'):
            raw.setdefault(name[:-2], {})['voltage' if name[-1] == 'V' else 'current'] = value
    rails = {}
    for name, values in raw.items():
        rail = {}
        if 'voltage' in values:
            rail['voltage'] = round(values['voltage'], 3)
        if 'current' in values:
            rail['current'] = round(values['current'], 4)
        if 'voltage' in values and 'current' in values:
            rail['power'] = round(values['voltage'] * values['current'], 4)
        rails[name] = rail
    return rails


def pmic_power(rails):
    """Sum of the rail powers the PMIC measures (SoC, RAM, Wi-Fi...). It leaves out the USB
    ports, the fan and the 5 V conversion losses: an estimate of the board's own use."""
    powers = [r['power'] for r in (rails or {}).values() if 'power' in r]
    return round(sum(powers), 3) if powers else None
