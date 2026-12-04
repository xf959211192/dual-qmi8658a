from binascii import crc_hqx
import unittest

from accel_protocol import (
    Acceleration, ConfigReadback, IdentityReadback, PreviousFirmwareError, SensorStatus, parse_acceleration,
)
from protocol import LineReader

PAYLOAD = b"QMA1,ABCDEF01,D,A,20,340000,21,-8192,8192,0"


def frame(payload):
    return b"$" + payload + b"*" + f"{crc_hqx(payload, 0xFFFF):04X}".encode()


class AccelProtocolTests(unittest.TestCase):
    def test_signed_values_and_units(self):
        packet = parse_acceleration(frame(PAYLOAD))
        self.assertIsInstance(packet, Acceleration)
        self.assertEqual(packet.raw, (-8192, 8192, 0))
        self.assertEqual(packet.axes_g, (-1, 1, 0))
        self.assertEqual(packet.axes_ms2, (-9.80665, 9.80665, 0))
        self.assertEqual((packet.sensor, packet.sequence, packet.time_us, packet.sensor_tick),
                         ("A", 20, 340000, 21))

    def test_tick_wrap_and_raw_limits(self):
        last = parse_acceleration(frame(b"QMA1,ABCDEF01,D,B,1,100,16777215,-32768,32767,0"))
        next_sample = parse_acceleration(frame(b"QMA1,ABCDEF01,D,B,2,200,0,0,0,0"))
        self.assertEqual(last.sensor_tick, 0xFFFFFF)
        self.assertEqual(next_sample.sensor_tick, 0)
        self.assertEqual(last.raw[:2], (-32768, 32767))

    def test_status_and_legacy(self):
        packet = parse_acceleration(frame(b"QMA1,ABCDEF01,S,B,BAD_ID,FF"))
        self.assertEqual(packet, SensorStatus("ABCDEF01", "B", "BAD_ID", 255))
        with self.assertRaises(PreviousFirmwareError):
            parse_acceleration(frame(b"QMI1,ABCDEF01,1,3,1,05,FF,1,0,1,0,1,1,0"))

    def test_identity_diagnostics_without_configuration(self):
        packet = parse_acceleration(frame(b"QMA1,ABCDEF01,I,A,3,3E,3E,05,7C"))
        self.assertEqual(packet, IdentityReadback("ABCDEF01", "A", 3, (0x3E, 0x3E, 0x05), 0x7C))
        self.assertIn("ID=3E 3E 05", packet.details())
        with self.assertRaises(ValueError):
            parse_acceleration(frame(b"QMA1,ABCDEF01,I,A,1,3E,3E,05,7C"))

    def test_configuration_diagnostics(self):
        packet = parse_acceleration(frame(b"QMA1,ABCDEF01,C,A,0,7C,80,40,17,01,00"))
        self.assertEqual(packet, ConfigReadback("ABCDEF01", "A", 0, 0x7C, 0x80, 0x40, 0x17, 1, 0))
        self.assertIn("CTRL1=40  CTRL2=17  CTRL7=01", packet.summary())
        self.assertIn("REV=7C  RESET=80", packet.details())
        for suffix in (b"1,7C,80,40,17,01,00", b"3,7C,80,400,17,01,00", b"3,7C,80,40,17,01"):
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                parse_acceleration(frame(b"QMA1,ABCDEF01,C,A," + suffix))

    def test_reject_malformed_frames(self):
        bad_packets = (
            frame(PAYLOAD).replace(b",-8192,", b",-8193,"),
            frame(PAYLOAD.replace(b",-8192,", b",-32769,")),
            frame(PAYLOAD.replace(b",340000,", b",+1,")),
            frame(PAYLOAD.replace(b",D,A,", b",D,C,")),
            frame(PAYLOAD.replace(b",20,", b",0,")),
            frame(PAYLOAD.replace(b",21,", b",16777216,")),
            frame(b"QMA1,ABCDEF01,S,A,OK,FF"),
            frame(b"QMA1,ABCDEF01,S,A,BAD_ID,05"),
        )
        for packet in bad_packets:
            with self.subTest(packet=packet), self.assertRaises(ValueError):
                parse_acceleration(packet)

    def test_serial_fragment_and_recovery(self):
        packet = frame(PAYLOAD)
        reader = LineReader()
        self.assertEqual(list(reader.feed(packet[:20])), [])
        self.assertEqual(list(reader.feed(packet[20:] + b"\n")), [packet])
        self.assertEqual(list(reader.feed(b"x" * 400 + b"\n" + packet + b"\r\n")),
                         [None, packet])


if __name__ == "__main__":
    unittest.main()
