"""验证旧固件回退、新档位识别与采集命令。"""
from io import StringIO
import queue
import threading
import unittest
import csv

from minimal_crc_app import AcquisitionRound, LEGACY, SerialWorker, parse_capabilities

ANNOUNCEMENT = "#CAPS 1 rates=2:12500,8:160000 round_ms=3000 accel_lsb_g=4096 gyro_lsb_dps=64"


class FirmwarePort:
    def __init__(self, ready, capabilities):
        self.ready = ready
        self.capabilities = capabilities
        self.buffer = bytearray()
        self.commands = []

    @property
    def in_waiting(self):
        return min(len(self.buffer), 5)

    def write(self, command):
        self.commands.append(command)
        response = self.ready if command == b"?\n" else self.capabilities
        self.buffer.extend(response.encode("ascii") + b"\r\n")

    def read(self, length):
        data = bytes(self.buffer[:length])
        del self.buffer[:length]
        return data


class FirmwareCompatibilityTests(unittest.TestCase):
    def connect(self, port):
        worker = SerialWorker.__new__(SerialWorker)
        worker.closed = threading.Event()
        return worker.handshake(port)

    def test_old_firmware_uses_its_known_table(self):
        port = FirmwarePort("#READY minimal-test 4", "#ERROR command")
        self.assertEqual(self.connect(port), LEGACY)
        self.assertEqual(port.commands, [b"?\n", b"!\n"])

    def test_new_firmware_controls_labels_and_recorded_values(self):
        port = FirmwarePort("#READY minimal-test 4", ANNOUNCEMENT)
        capabilities = self.connect(port)
        self.assertEqual(capabilities.rate_labels(), {"125 Hz": "2", "1600 Hz": "8"})
        self.assertEqual(capabilities.round_seconds, 3)
        capture = AcquisitionRound(1, "B8FY", capabilities)
        capture.consume_line("#START B 8 F Y")
        rows = StringIO()
        capture.consume_packet(0, [(b"\xff\xa5", b"B", 0, 100, 1, 4096, 0, -4096, 64, 0, -64)], csv.writer(rows))
        self.assertEqual(capture.channels["B"].latest, (1, 0, -1, 1, 0, -1))
        self.assertEqual(next(csv.reader(StringIO(rows.getvalue())))[1], "1600.0")

    def test_incompatible_versions_and_invalid_details_are_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "#READY minimal-test 5"):
            self.connect(FirmwarePort("#READY minimal-test 5", ANNOUNCEMENT))
        with self.assertRaisesRegex(RuntimeError, "能力协议版本"):
            parse_capabilities(ANNOUNCEMENT.replace("#CAPS 1", "#CAPS 2"))
        with self.assertRaisesRegex(RuntimeError, "格式"):
            parse_capabilities(ANNOUNCEMENT.replace("8:160000", "2:160000"))

    def test_stop_action_sends_firmware_interrupt_byte(self):
        worker = SerialWorker.__new__(SerialWorker)
        worker.actions = queue.Queue()
        worker.wanted = "D0LY"
        worker.current = object()
        worker.actions.put(("stop", None))

        class Port:
            def __init__(self):
                self.writes = []

            def write(self, data):
                self.writes.append(data)

        port = Port()
        worker.drain_actions(port)

        self.assertIsNone(worker.wanted)
        self.assertEqual(port.writes, [b"X\n"])
