# Jackery portable power station (Explorer 1000 Plus, model code 5) over local BLE.
# No pairing, account or cloud: the session key comes from the device's own advertisement.
#
# Protocol learned from (not depended on):
# https://github.com/porcupin26/private_jack (MIT)
# https://github.com/FritzK-25/OpenPowerstation (Apache-2.0)

import json
import logging
import random
import sys
import time

logger = logging.getLogger(__name__)

SERVICE_UUID = "0000bdee-0000-1000-8000-00805f9b34fb"
WRITE_UUID = "0000ee01-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID = "0000ee02-0000-1000-8000-00805f9b34fb"

_SALT_ADV = b"LYx*G!6u9#"
_SALT_KEY = b"6*SY1c5B9@"
_MAGIC = b"\xdf\xec"
_MULTI_PACKET = 0x80
_AES_MODEL_CODES = {20, 21}  # these use AES instead of RC4; not supported here
_MTU = 247

# Action IDs (msgType 4 = set control)
_MSG_PROPERTY = 3
_MSG_CONTROL = 4
_MSG_TIME_SYNC = 8
_ACTION_PROPERTY = 0xFC
_ACTION_TIME_SYNC = 0x0F
CONTROLS = {
    # name: (action id, property key)
    "dc": (1, "odc"),
    "usb": (2, "odcu"),
    "car": (3, "odcc"),
    "ac": (4, "oac"),
    "ac_input": (5, "iac"),
    "dc_input": (6, "idc"),
    "ups": (14, "ups"),
}

UTC_OFFSET_SECONDS = 9 * 3600  # Asia/Tokyo


def rc4(key, data):
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) & 0xFF
        s[i], s[j] = s[j], s[i]
    i = j = 0
    out = bytearray()
    for b in data:
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFF
        s[i], s[j] = s[j], s[i]
        out.append(b ^ s[(s[i] + s[j]) & 0xFF])
    return bytes(out)


def crc16(data):
    '''CRC-16/MODBUS, returned low byte first as on the wire.'''
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return bytes([crc & 0xFF, crc >> 8])


def _xor(data, k):
    return bytes(b ^ k for b in data)


def parse_advertisement(manufacturer, service_data):
    '''Decode a Jackery advertisement.
    @param manufacturer : raw manufacturer AD bytes ([app type][15-char serial])
    @param service_data : 14 bytes of service data under 0xBDEE (UUID stripped)
    @return : dict with Serial, Model, Battery, Key, or None if not a Jackery
    '''
    if len(manufacturer) != 16 or len(service_data) != 14:
        return None
    try:
        serial = manufacturer[1:].decode("ascii")
    except UnicodeDecodeError:
        return None
    p = rc4(serial[:3].encode() + serial[-5:].encode() + _SALT_ADV, service_data)
    if crc16(p[:12]) != p[12:14]:
        return None
    d = _xor(p[:11], p[11])
    guid = d[2:8]
    return {
        "Serial": serial,
        "Model": int.from_bytes(d[0:2], "big"),
        "Battery": d[8],
        "Key": serial[-6:].encode() + guid + _SALT_KEY,
    }


def encrypt(key, plain, mask=None):
    mask = mask if mask is not None else random.randint(1, 255)
    body = _xor(plain, mask) + bytes([mask])
    return rc4(key, body + crc16(body))


def decrypt(key, data):
    '''@return : the frame after the DF EC magic, or None if it does not check out'''
    p = rc4(key, data)
    if len(p) < 8 or crc16(p[:-2]) != p[-2:]:
        return None
    plain = _xor(p[:-3], p[-3])
    if not plain.startswith(_MAGIC):
        return None
    return plain[2:]


def build_frame(action, msg_type, body=None):
    payload = json.dumps(body, separators=(",", ":")).encode() if body is not None else b""
    return _MAGIC + bytes([0x00, action, msg_type, len(payload)]) + payload


class FrameAssembler:
    '''Collects decrypted notification frames into JSON dicts.'''

    def __init__(self):
        self.parts = {}
        self.results = []

    def feed(self, frame):
        if frame[0] == _MULTI_PACKET:
            num = int.from_bytes(frame[4:6], "big")
            total = int.from_bytes(frame[6:8], "big")
            if num == 1:
                self.parts = {}
            self.parts[num] = frame[8:]
            if len(self.parts) < total:
                return
            payload = b"".join(self.parts[i] for i in sorted(self.parts))
            self.parts = {}
        else:
            payload = frame[4:]
        if not payload:
            return
        try:
            self.results.append(json.loads(payload))
        except ValueError:
            logger.debug("Unparseable Jackery payload: %s", payload)

    def merged(self):
        merged = {}
        for r in self.results:
            if isinstance(r, dict):
                merged.update(r)
        return merged


def parse_status(props):
    '''Map raw property keys to readable fields. Unknown keys stay in Raw.'''
    def scaled(key, div):
        return props[key] / div if key in props else None

    return {
        "Battery": props.get("rb"),
        "BatteryStatus": props.get("bs"),  # 0 idle (incl. mains pass-through), 1 charging, 2 discharging
        "BatteryTemperature": scaled("bt", 10),
        "InputPower": props.get("ip"),
        "ACInputPower": props.get("acip"),
        "OutputPower": props.get("op"),
        "ACOutput": bool(props["oac"]) if "oac" in props else None,
        "USBOutput": bool(props["odcu"]) if "odcu" in props else None,
        "CarOutput": bool(props["odcc"]) if "odcc" in props else None,
        "ACOutputVoltage": scaled("acov", 10),
        "RemainingHours": scaled("ot", 10) if props.get("ot") != 999 else None,
        "ErrorCode": props.get("ec"),
        "Raw": props,
    }


class _NotifyDelegate:
    '''bluepy delegate that decrypts EE02 notifications into an assembler.'''

    def __init__(self, key, assembler):
        self.key = key
        self.assembler = assembler

    def handleNotification(self, handle, data):
        frame = decrypt(self.key, data)
        if frame is None:
            logger.debug("Dropped Jackery notification that failed to decrypt")
            return
        self.assembler.feed(frame)


class JackeryClient:
    '''One BLE session with a Jackery. Use as a context manager.'''

    def __init__(self, address, key, addr_type="public", iface=0):
        self.address = address
        self.key = key
        self.addr_type = addr_type
        self.iface = iface
        self.peripheral = None

    def __enter__(self):
        from bluepy import btle
        self.peripheral = btle.Peripheral(self.address, self.addr_type, iface=self.iface)
        # bluepy stays at the default 23-byte MTU (20-byte writes); the station silently
        # drops longer frames such as the time sync, and then ignores status queries.
        self.peripheral.setMTU(_MTU)
        service = self.peripheral.getServiceByUUID(SERVICE_UUID)
        self.write_char = service.getCharacteristics(WRITE_UUID)[0]
        notify_char = service.getCharacteristics(NOTIFY_UUID)[0]
        cccd = notify_char.getDescriptors(forUUID=0x2902)[0]
        cccd.write(b"\x01\x00", withResponse=True)
        return self

    def __exit__(self, *exc):
        try:
            self.peripheral.disconnect()
        finally:
            self.peripheral = None

    def _send(self, frame, collect_seconds):
        assembler = FrameAssembler()
        self.peripheral.withDelegate(_NotifyDelegate(self.key, assembler))
        self.write_char.write(encrypt(self.key, frame), withResponse=False)
        deadline = time.monotonic() + collect_seconds
        while time.monotonic() < deadline:
            self.peripheral.waitForNotifications(max(0.05, deadline - time.monotonic()))
        return assembler.merged()

    def sync_time(self):
        body = {"ts": int(time.time()), "uo": UTC_OFFSET_SECONDS}
        self._send(build_frame(_ACTION_TIME_SYNC, _MSG_TIME_SYNC, body), 0.3)

    def status(self, collect_seconds=2.0):
        self.sync_time()
        props = self._send(build_frame(_ACTION_PROPERTY, _MSG_PROPERTY), collect_seconds)
        return parse_status(props) if props else None

    def set(self, control, on):
        '''Switch an output/input and confirm by re-reading the status.
        @return : True when the station reports the new state
        '''
        action, prop = CONTROLS[control]
        self._send(build_frame(action, _MSG_CONTROL, {prop: 1 if on else 0}), 0.5)
        status = self.status()
        return bool(status) and status["Raw"].get(prop) == (1 if on else 0)


def advertisement_from_scan_entry(dev):
    '''Decode a bluepy ScanEntry. @return : advertisement dict with AddrType, or None'''
    mfr = svc = None
    # Only these two AD types are hex; bluepy returns names etc. as text
    for adtype, _desc, value in dev.getScanData():
        if adtype == 0xFF:
            mfr = bytes.fromhex(value)
        elif adtype == 0x16 and value[:4].lower() == "eebd":
            svc = bytes.fromhex(value[4:])
    if not (mfr and svc):
        return None
    adv = parse_advertisement(mfr, svc)
    if adv:
        adv["AddrType"] = dev.addrType
    return adv


def scan(timeout=10.0, iface=0):
    '''@return : list of (address, advertisement dict) for Jackery stations in range.
    The dict also carries AddrType ("public"/"random") for JackeryClient.
    '''
    from bluepy import btle
    found = {}
    for dev in btle.Scanner(iface).scan(timeout):
        adv = advertisement_from_scan_entry(dev)
        if adv:
            found[dev.addr] = adv
    return list(found.items())


def read_status_json(address, addr_type, key):
    '''One status read for the poller. @return : one-line JSON without Raw, or None'''
    with JackeryClient(address, key, addr_type) as client:
        status = client.status()
    if not status:
        return None
    status = {k: v for k, v in status.items() if k != "Raw"}
    return json.dumps(status, separators=(",", ":"), sort_keys=True)


def main():
    logging.basicConfig(level=logging.DEBUG if "-v" in sys.argv else logging.INFO)
    args = [a for a in sys.argv[1:] if a != "-v"]
    usage = "python -m drivers.jackery [-v] scan | status | <ac|usb|car|dc|ups> <on|off>"
    if args[:1] == ["read"] and len(args) == 3:
        # Used by JackeryPoller: no scan, the key comes on stdin (not visible in ps)
        line = read_status_json(args[1], args[2], bytes.fromhex(sys.stdin.read().strip()))
        if line:
            print(line)
        sys.exit(0 if line else 1)
    if not args or (args[0] != "scan" and args[0] != "status" and args[0] not in CONTROLS):
        print(usage)
        sys.exit(1)

    stations = scan()
    for addr, adv in stations:
        print(f"{addr} serial={adv['Serial']} model={adv['Model']} battery={adv['Battery']}%")
    if not stations:
        print("No Jackery found. Wake its Bluetooth by holding DC/USB + AC.")
        sys.exit(1)
    if args[0] == "scan":
        return

    addr, adv = stations[0]
    if adv["Model"] in _AES_MODEL_CODES:
        print(f"Model {adv['Model']} uses AES, which this driver does not support")
        sys.exit(1)
    with JackeryClient(addr, adv["Key"], adv["AddrType"]) as client:
        if args[0] == "status":
            status = client.status()
            print(json.dumps(status, indent=2, sort_keys=True) if status else "No reply")
            sys.exit(0 if status else 1)
        if len(args) != 2 or args[1] not in ("on", "off"):
            print(usage)
            sys.exit(1)
        ok = client.set(args[0], args[1] == "on")
        print("confirmed" if ok else "NOT confirmed")
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
