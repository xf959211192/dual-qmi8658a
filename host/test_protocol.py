from binascii import crc_hqx
import unittest

from protocol import LineReader, parse

GOOD = b"QMI1,ABCDEF01,1,3,1,05,FF,1,0,1,0,1,1,0"
END = b"QMI1,ABCDEF01,2,0,20,05,FF,20,0,39,0,80,79,0"


def frame(payload):
    return b"$" + payload + b"*" + f"{crc_hqx(payload, 0xFFFF):04X}".encode()


class ProtocolTests(unittest.TestCase):
    def test_round_progress(self):
        self.assertEqual(crc_hqx(b"123456789", 0xFFFF), 0x29B1)
        self.assertEqual(parse(frame(GOOD)).round_total, 1)
        last = parse(frame(END))
        self.assertEqual((last.round_total, last.total, last.passed_a), (40, 80, 79))

    def test_invalid_packets(self):
        for bad in (
            b"boot noise",
            frame(GOOD)[:-4] + b"0000",
            frame(GOOD.replace(b",3,1,", b",1,1,")),
            frame(GOOD.replace(b",05,FF,", b",00,FF,")),
            frame(GOOD + b",0"),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse(bad)

    def test_recovery(self):
        reader = LineReader()
        packet = frame(GOOD)
        self.assertEqual(list(reader.feed(packet[:5])), [])
        self.assertEqual(list(reader.feed(packet[5:] + b"\r\n")), [packet])
        self.assertEqual(list(reader.feed(b"x" * 500 + b"\n" + packet + b"\n")),
                         [None, packet])


if __name__ == "__main__":
    unittest.main()
