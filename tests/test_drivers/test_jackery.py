import json
import pytest
from unittest.mock import MagicMock, patch

import drivers.jackery as jackery

# Synthetic station: serial JE1000C24A12345, model 5, guid a1b2c3d4e5f6, battery 77%.
# Vectors cross-checked against the private_jack reference implementation.
SERIAL = "JE1000C24A12345"
MANUFACTURER = b"\x01" + SERIAL.encode()
SERVICE_DATA = bytes.fromhex("b5a12121ef3c90bece70ab8ca358")
KEY = bytes.fromhex("413132333435a1b2c3d4e5f6362a5359316335423940")
ENC_AC_ON_MASK33 = bytes.fromhex("32696a1ab66a24c481fc32f5cfa017a1ef7d")


def reply_frame(props):
    payload = json.dumps(props).encode()
    return b"\xdf\xec\x00\xfc\x03" + bytes([len(payload)]) + payload


def multi_packet_frames(props, size=10):
    payload = json.dumps(props).encode()
    chunks = [payload[i:i + size] for i in range(0, len(payload), size)]
    return [
        b"\xdf\xec\x80\xfc\x03\x00" + n.to_bytes(2, "big") + len(chunks).to_bytes(2, "big") + c
        for n, c in enumerate(chunks, 1)
    ]


class TestPrimitives:
    def test_crc16_modbus_check_value(self):
        assert jackery.crc16(b"123456789") == bytes.fromhex("374b")

    def test_rc4_known_vector(self):
        assert jackery.rc4(b"Key", b"Plaintext").hex() == "bbf316e8d940af0ad3"

    def test_rc4_is_symmetric(self):
        assert jackery.rc4(KEY, jackery.rc4(KEY, b"hello")) == b"hello"


class TestParseAdvertisement:
    def test_decodes_station(self):
        adv = jackery.parse_advertisement(MANUFACTURER, SERVICE_DATA)
        assert adv == {"Serial": SERIAL, "Model": 5, "Battery": 77, "Key": KEY}

    def test_rejects_bad_crc(self):
        tampered = SERVICE_DATA[:-1] + bytes([SERVICE_DATA[-1] ^ 1])
        assert jackery.parse_advertisement(MANUFACTURER, tampered) is None

    def test_rejects_wrong_lengths(self):
        assert jackery.parse_advertisement(MANUFACTURER[:-1], SERVICE_DATA) is None
        assert jackery.parse_advertisement(MANUFACTURER, SERVICE_DATA[:-1]) is None

    def test_rejects_non_ascii_serial(self):
        assert jackery.parse_advertisement(b"\x01" + b"\xff" * 15, SERVICE_DATA) is None


class TestFrames:
    def test_build_frame_with_body(self):
        frame = jackery.build_frame(4, 4, {"oac": 1})
        assert frame == b'\xdf\xec\x00\x04\x04\x09{"oac":1}'

    def test_build_frame_without_body(self):
        assert jackery.build_frame(0xFC, 3) == bytes.fromhex("dfec00fc0300")

    def test_encrypt_matches_vector(self):
        frame = jackery.build_frame(4, 4, {"oac": 1})
        assert jackery.encrypt(KEY, frame, mask=0x33) == ENC_AC_ON_MASK33

    def test_decrypt_strips_magic(self):
        assert jackery.decrypt(KEY, ENC_AC_ON_MASK33) == b'\x00\x04\x04\x09{"oac":1}'

    def test_round_trip_with_random_mask(self):
        frame = reply_frame({"rb": 50})
        assert jackery.decrypt(KEY, jackery.encrypt(KEY, frame)) == frame[2:]

    def test_decrypt_rejects_tampered(self):
        tampered = ENC_AC_ON_MASK33[:-1] + bytes([ENC_AC_ON_MASK33[-1] ^ 1])
        assert jackery.decrypt(KEY, tampered) is None

    def test_decrypt_rejects_wrong_key(self):
        assert jackery.decrypt(b"x" * 22, ENC_AC_ON_MASK33) is None

    def test_decrypt_rejects_short(self):
        assert jackery.decrypt(KEY, b"\x00\x01") is None

    def test_decrypt_rejects_missing_magic(self):
        assert jackery.decrypt(KEY, jackery.encrypt(KEY, b"\x00\x00\x00\x04\x04\x00")) is None


class TestFrameAssembler:
    def test_single_packet(self):
        a = jackery.FrameAssembler()
        a.feed(reply_frame({"rb": 71, "oac": 1})[2:])
        assert a.merged() == {"rb": 71, "oac": 1}

    def test_multi_packet_out_of_order(self):
        props = {"rb": 71, "bt": 311, "ip": 313, "op": 147, "oac": 1}
        frames = multi_packet_frames(props)
        assert len(frames) > 2
        a = jackery.FrameAssembler()
        for f in [frames[0]] + frames[:0:-1]:
            a.feed(f[2:])
        assert a.merged() == props

    def test_packet_one_resets_buffer(self):
        a = jackery.FrameAssembler()
        stale = multi_packet_frames({"rb": 1, "op": 2, "ip": 3})
        a.feed(stale[0][2:])
        for f in multi_packet_frames({"rb": 71, "op": 147, "ip": 313}):
            a.feed(f[2:])
        assert a.merged() == {"rb": 71, "op": 147, "ip": 313}

    def test_merges_several_replies(self):
        a = jackery.FrameAssembler()
        a.feed(reply_frame({"rb": 71})[2:])
        a.feed(reply_frame({"oac": 0})[2:])
        assert a.merged() == {"rb": 71, "oac": 0}

    def test_ignores_empty_and_garbage(self):
        a = jackery.FrameAssembler()
        a.feed(b"\x00\x0f\x08\x00")
        a.feed(b"\x00\xfc\x03\x03{x}")
        a.feed(b"\x00\xfc\x03\x02[]")
        assert a.merged() == {}


class TestParseStatus:
    def test_maps_and_scales_fields(self):
        props = {"rb": 71, "bt": 311, "ip": 313, "acip": 0, "op": 147, "oac": 1,
                 "odcu": 1, "odcc": 0, "acov": 1001, "ot": 52, "ec": 0}
        s = jackery.parse_status(props)
        assert s["Battery"] == 71
        assert s["BatteryTemperature"] == 31.1
        assert s["InputPower"] == 313 and s["ACInputPower"] == 0 and s["OutputPower"] == 147
        assert s["ACOutput"] is True and s["USBOutput"] is True and s["CarOutput"] is False
        assert s["ACOutputVoltage"] == 100.1
        assert s["RemainingHours"] == 5.2
        assert s["ErrorCode"] == 0
        assert s["Raw"] is props

    def test_missing_fields_are_none(self):
        s = jackery.parse_status({"ot": 999})
        assert s["Battery"] is None and s["ACOutput"] is None
        assert s["BatteryTemperature"] is None and s["RemainingHours"] is None


class FakePeripheral:
    '''Answers each write with the frames returned by respond(plain_frame).'''

    def __init__(self, respond):
        self.respond = respond
        self.delegate = None
        self.pending = []
        self.written = []
        self.disconnected = False
        self.write_char = MagicMock()
        self.write_char.write.side_effect = self._on_write
        self.cccd = MagicMock()
        notify_char = MagicMock()
        notify_char.getDescriptors.return_value = [self.cccd]
        service = MagicMock()
        service.getCharacteristics.side_effect = lambda uuid: (
            [self.write_char] if uuid == jackery.WRITE_UUID else [notify_char])
        self.service = service

    def setMTU(self, mtu):
        self.mtu = mtu

    def getServiceByUUID(self, uuid):
        assert uuid == jackery.SERVICE_UUID
        return self.service

    def withDelegate(self, delegate):
        self.delegate = delegate

    def _on_write(self, data, withResponse):
        assert withResponse is False
        frame = b"\xdf\xec" + jackery.decrypt(KEY, data)
        self.written.append(frame)
        self.pending += [jackery.encrypt(KEY, f) for f in self.respond(frame)]

    def waitForNotifications(self, timeout):
        while self.pending:
            self.delegate.handleNotification(0x0E, self.pending.pop(0))
        return False

    def disconnect(self):
        self.disconnected = True


@pytest.fixture
def station():
    state = {"rb": 71, "oac": 1, "odcu": 1}

    def respond(frame):
        if frame[3] == 0xFC:
            return multi_packet_frames(state)
        if frame[4] == 4:
            state.update(json.loads(frame[6:]))
        return []

    peripheral = FakePeripheral(respond)
    btle = MagicMock()
    btle.Peripheral.return_value = peripheral
    bluepy = MagicMock(btle=btle)
    with patch.dict("sys.modules", {"bluepy": bluepy, "bluepy.btle": btle}):
        yield peripheral, state, btle


class TestJackeryClient:
    def test_status_syncs_time_then_queries(self, station):
        peripheral, _, btle = station
        with jackery.JackeryClient("aa:bb:cc:dd:ee:ff", KEY, "random") as client:
            status = client.status(collect_seconds=0.01)
        btle.Peripheral.assert_called_once_with("aa:bb:cc:dd:ee:ff", "random", iface=0)
        assert peripheral.mtu == 247
        peripheral.cccd.write.assert_called_once_with(b"\x01\x00", withResponse=True)
        sync, query = peripheral.written
        assert sync[3:5] == b"\x0f\x08"
        assert json.loads(sync[6:])["uo"] == 9 * 3600
        assert query == bytes.fromhex("dfec00fc0300")
        assert status["Battery"] == 71 and status["ACOutput"] is True
        assert peripheral.disconnected

    def test_set_confirms_new_state(self, station):
        peripheral, state, _ = station
        with jackery.JackeryClient("aa:bb:cc:dd:ee:ff", KEY) as client:
            assert client.set("usb", False) is True
        assert peripheral.written[0] == b'\xdf\xec\x00\x02\x04\x0a{"odcu":0}'
        assert state["odcu"] == 0

    def test_set_not_confirmed_when_state_unchanged(self, station):
        peripheral, state, _ = station
        peripheral.respond = lambda frame: multi_packet_frames(state) if frame[3] == 0xFC else []
        with jackery.JackeryClient("aa:bb:cc:dd:ee:ff", KEY) as client:
            assert client.set("ac", False) is False

    def test_status_none_when_no_reply(self, station):
        peripheral, _, _ = station
        peripheral.respond = lambda frame: []
        with jackery.JackeryClient("aa:bb:cc:dd:ee:ff", KEY) as client:
            assert client.status(collect_seconds=0.01) is None

    def test_undecryptable_notification_ignored(self, station):
        peripheral, state, _ = station
        peripheral.respond = lambda frame: []
        with jackery.JackeryClient("aa:bb:cc:dd:ee:ff", KEY) as client:
            peripheral.pending.append(b"garbage-bytes")
            assert client.status(collect_seconds=0.01) is None


def scan_entry(addr, scan_data, addr_type="public"):
    dev = MagicMock(addr=addr, addrType=addr_type)
    dev.getScanData.return_value = scan_data
    return dev


class TestScan:
    def test_finds_station_and_skips_others(self):
        jack = scan_entry("aa:bb:cc:dd:ee:ff", [
            (0x01, "Flags", "06"),
            (0x09, "Complete Local Name", "HT-JE1000C"),
            (0x16, "16b Service Data", "0d00ffff"),
            (0x16, "16b Service Data", "eebd" + SERVICE_DATA.hex()),
            (0xFF, "Manufacturer", MANUFACTURER.hex()),
        ], "random")
        other = scan_entry("11:22:33:44:55:66", [(0xFF, "Manufacturer", "6909aabb")])
        bad = scan_entry("22:33:44:55:66:77", [
            (0x16, "16b Service Data", "eebd" + "00" * 14),
            (0xFF, "Manufacturer", MANUFACTURER.hex()),
        ])
        btle = MagicMock()
        btle.Scanner.return_value.scan.return_value = [jack, other, bad]
        with patch.dict("sys.modules", {"bluepy": MagicMock(btle=btle), "bluepy.btle": btle}):
            found = jackery.scan(timeout=1)
        assert len(found) == 1
        addr, adv = found[0]
        assert addr == "aa:bb:cc:dd:ee:ff"
        assert adv["Serial"] == SERIAL and adv["AddrType"] == "random"


class TestMain:
    ADV = {"Serial": SERIAL, "Model": 5, "Battery": 77, "Key": KEY, "AddrType": "public"}

    def run(self, argv, stations=None, client=None):
        stations = [("aa:bb:cc:dd:ee:ff", dict(self.ADV))] if stations is None else stations
        with patch("sys.argv", ["jackery.py"] + argv), \
                patch.object(jackery, "scan", return_value=stations), \
                patch.object(jackery, "JackeryClient") as cls:
            cls.return_value.__enter__.return_value = client or MagicMock()
            with pytest.raises(SystemExit) as exc:
                jackery.main()
        return exc.value.code

    def test_usage_on_bad_args(self, capsys):
        assert self.run([]) == 1
        assert self.run(["fly"]) == 1
        assert "python -m drivers.jackery" in capsys.readouterr().out

    def test_scan_lists_stations(self, capsys):
        with patch("sys.argv", ["jackery.py", "scan"]), \
                patch.object(jackery, "scan", return_value=[("aa:bb:cc:dd:ee:ff", self.ADV)]):
            jackery.main()
        assert "serial=JE1000C24A12345 model=5 battery=77%" in capsys.readouterr().out

    def test_no_station_found(self, capsys):
        assert self.run(["status"], stations=[]) == 1
        assert "DC/USB + AC" in capsys.readouterr().out

    def test_aes_model_refused(self):
        adv = dict(self.ADV, Model=20)
        assert self.run(["status"], stations=[("aa:bb:cc:dd:ee:ff", adv)]) == 1

    def test_status(self, capsys):
        client = MagicMock()
        client.status.return_value = {"Battery": 71}
        assert self.run(["status"], client=client) == 0
        assert '"Battery": 71' in capsys.readouterr().out

    def test_status_no_reply(self):
        client = MagicMock()
        client.status.return_value = None
        assert self.run(["status"], client=client) == 1

    def test_control_confirmed(self):
        client = MagicMock()
        client.set.return_value = True
        assert self.run(["usb", "off"], client=client) == 0
        client.set.assert_called_once_with("usb", False)

    def test_control_not_confirmed(self):
        client = MagicMock()
        client.set.return_value = False
        assert self.run(["ac", "on"], client=client) == 1

    def test_control_needs_on_or_off(self):
        assert self.run(["ac"]) == 1
        assert self.run(["ac", "maybe"]) == 1


class TestReadCommand:
    def test_read_status_json_drops_raw(self, station):
        line = jackery.read_status_json("aa:bb:cc:dd:ee:ff", "public", KEY)
        status = json.loads(line)
        assert status["Battery"] == 71 and "Raw" not in status
        assert "\n" not in line

    def test_read_status_json_none_without_reply(self, station):
        peripheral, _, _ = station
        peripheral.respond = lambda frame: []
        assert jackery.read_status_json("aa:bb:cc:dd:ee:ff", "public", KEY) is None

    def run_read(self, line):
        with patch("sys.argv", ["jackery.py", "read", "aa:bb:cc:dd:ee:ff", "random"]), \
                patch("sys.stdin") as stdin, \
                patch.object(jackery, "read_status_json", return_value=line) as read, \
                patch.object(jackery, "scan") as scan:
            stdin.read.return_value = KEY.hex() + "\n"
            with pytest.raises(SystemExit) as exc:
                jackery.main()
        scan.assert_not_called()
        read.assert_called_once_with("aa:bb:cc:dd:ee:ff", "random", KEY)
        return exc.value.code

    def test_read_cli_prints_line(self, capsys):
        assert self.run_read('{"Battery":71}') == 0
        assert capsys.readouterr().out == '{"Battery":71}\n'

    def test_read_cli_fails_without_reply(self, capsys):
        assert self.run_read(None) == 1
        assert capsys.readouterr().out == ""
