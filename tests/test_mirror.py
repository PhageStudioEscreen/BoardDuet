"""The local preview never grants remote agents continuous pictures or arbitrary keys."""
import contextlib
import errno
import io
import json
import struct
import sys
import tempfile
import threading
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from boardduet import mirror, mirror_device
from boardduet.backend import Backend
from boardduet.core import Fault
from tests.fakes import FakeTools


def packet(fmt=b"XR24", pitch=960):
    data = bytes(range(256)) * (pitch*536//256)
    data += bytes(pitch*536 - len(data))
    header = b"BD2 %s %d %d %d 3\n" % (fmt, pitch, data.count(10), zlib.crc32(data))
    return header + data, data


class Protocol(unittest.TestCase):
    def test_jpeg_header_limits_and_windows_transport(self):
        # Only header boundaries are parsed here. browser_qa exercises a real decoder.
        jpg = (b"\xff\xd8\xff\xe0\x00\x04\r\n\xff\xc0\x00\x11\x08\x00\xf0\x02\x18\x03" +
               bytes(9) + b"\xff\xd9")

        def wire(data):
            return b"BD2 JPEG 85 %d %d %d 3\n" % (len(data), data.count(10), zlib.crc32(data)) + data

        for encoded in (wire(jpg), wire(jpg).replace(b"\n", b"\r\n")):
            self.assertEqual(mirror.frame(io.BytesIO(encoded)), (85, mirror.JPEG | 3, jpg))
        info = {"name":"测试", "version":"0.2.1", "author":"Alice"}
        prefix = b"BD2 APP " + json.dumps(info).encode() + b"\r\n"
        self.assertEqual(mirror.frame(io.BytesIO(prefix+wire(jpg)))[3], info)
        identified = b"BD2 APP " + json.dumps(dict(info,id="demo")).encode() + b"\n"
        self.assertEqual(mirror.frame(io.BytesIO(identified+wire(jpg)))[3]["id"], "demo")
        for bad in [prefix+b"BD2 WAIT\n", b"BD2 APP {}\n"+wire(jpg),
                    identified.replace(b"demo",b"../demo")+wire(jpg),
                    prefix.replace(b"Alice", b"X"*49)+wire(jpg)]:
            with self.assertRaises(Fault):
                mirror.frame(io.BytesIO(bad))
        same = b"BD2 JPEG 85 0 0 0 35\n"
        self.assertEqual(mirror.frame(io.BytesIO(same), (85, mirror.JPEG)), (85, mirror.JPEG | 35, b""))
        for data in (same, wire(jpg[:-1]), wire(jpg.replace(b"\x02\x18", b"\x40\x00")),
                     wire(jpg).replace(b" 85 ", b" 86 "), b"BD2 JPEG 95 999999 0 0 1\n",
                     wire(jpg)[:-1]+b"!", wire(jpg).replace(b" 3\n", b" 35\n")):
            with self.assertRaises(Fault):
                mirror.frame(io.BytesIO(data), (95, mirror.JPEG))

    def test_quality_ack_only_for_jpeg_with_fixed_presets(self):
        for q in (65, 85, 95):
            self.assertEqual(mirror.command([7, "-", 0, 0, q], 7, mirror.JPEG), f"- 0 0 {q}\n".encode())
        for flags, q in [(0, 65), (mirror.WAITING, 85), (mirror.DEVICE_TASK, 95),
                         *((mirror.JPEG, q) for q in (True, 85.0, "85", 1, 70, 100, "65\n"))]:
            with self.assertRaises(Fault):
                mirror.command([1, "-", 0, 0, q], 1, flags)

    def test_rate_limits_and_adaptive_headroom(self):
        for fps in (0, 30, 45, 60):
            self.assertEqual(mirror.command([4, "-", 0, 0, 65, fps], 4, mirror.JPEG),
                             f"- 0 0 65 {fps}\n".encode())
            if fps:
                pacer = mirror_device.FramePacer(fps)
                self.assertEqual(pacer.interval(.01, True, False), 1/fps)
                self.assertEqual(pacer.interval(.01, False, True), .15)
        for fps in (-1, False, 60., "45", 31, 61):
            with self.assertRaises(Fault):
                mirror.command([4, "-", 0, 0, 65, fps], 4, mirror.JPEG)
        auto = mirror_device.FramePacer(0)
        for cost, motion, expected in ((.01, True, 45), (.021, True, 30), (.005, False, 15),
                                       (.032, True, 15), (.012, True, 30)):
            for _ in range(auto.rate):
                auto.interval(cost, motion, False)
            self.assertEqual(auto.rate, expected)

    def test_jpeg_refresh_and_handover_discard_stale_input(self):
        reader = mirror_device.Preview(lambda: self.fail("DRM used despite LVGL connection"))
        responses = [b"jpeg1", b"jpeg2"]
        transport = io.BytesIO(b"".join(struct.pack("<I", len(x))+x for x in responses))
        requests = []
        reader.sock = SimpleNamespace(sendall=requests.append, recv=lambda n: transport.read(min(2, n)),
                                      close=lambda: None)
        incoming = SimpleNamespace(buffer=io.BytesIO(b"- 0 0 95 45\nEnter 0 0\n"))
        output = io.BytesIO()
        with patch.object(mirror_device.sys, "stdin", incoming), \
                patch.object(mirror_device.sys, "stdout", SimpleNamespace(buffer=output)), \
                patch.object(mirror_device.select, "select", return_value=([incoming], [], [])), \
                patch.object(mirror_device.time, "sleep"), patch.object(mirror_device, "Pointer") as pointer, \
                patch.object(reader, "connected", side_effect=(True, False)), \
                patch.object(mirror_device, "input_flags", return_value=1):
            pointer.return_value.sock = None
            # A speculative reconnect before stdin EOF must not touch a real device.
            with patch.object(mirror_device.socket, "socket") as connect, \
                    patch.object(mirror_device.socket, "AF_UNIX", 1, create=True):
                connect.return_value.connect.side_effect = TimeoutError
                mirror_device.stream(reader)
        self.assertEqual(requests, [bytes([q]) for q in (65, 95)])
        self.assertIn(b"BD2 JPEG 95 5 ", output.getvalue())
        self.assertTrue(output.getvalue().endswith(b"BD2 WAIT\n"))
        self.assertIsNone(reader.last)
        pointer.return_value.apply.assert_not_called()

    def test_handover_probes_lvgl_before_legacy_and_checks_peer(self):
        prior = (b"XR24", 960, b"legacy")
        reader = mirror_device.Preview(lambda: prior)
        with patch.object(mirror_device.socket, "socket") as connect, \
                patch.object(mirror_device.time, "monotonic") as now, \
                patch.object(mirror_device.socket, "AF_UNIX", 1, create=True), \
                patch.object(mirror_device.socket, "SO_PEERCRED", 17, create=True):
            now.return_value = 10
            reader.sock = connect.return_value
            reader.close()
            connect.return_value.connect.side_effect = ConnectionRefusedError
            self.assertIsNone(reader())
            now.return_value = 12
            self.assertEqual(reader(), prior)
            now.return_value = 15
            connect.return_value.connect.side_effect = None
            connect.return_value.getsockopt.return_value = struct.pack("3i", 123, 1000, 0)
            with self.assertRaises(PermissionError):
                reader()
        connect.return_value.sendall.assert_not_called()

    @unittest.skipUnless(sys.platform == "linux", "Linux display reader")
    def test_transient_scanout_only_not_permissions_or_unsupported_layouts(self):
        from boardduet import drm_reader as drm
        for err in (SystemExit(drm.UNAVAILABLE), SystemExit(drm.BUSY), FileNotFoundError(errno.ENOENT, "old fb"),
                    OSError(errno.EINVAL, "blanked CRTC")):
            with patch.object(drm, "read_frame", side_effect=err):
                self.assertIsNone(drm.next_frame(4, preview=True))
        for err in (SystemExit(drm.MODE), SystemExit(drm.LAYERS), SystemExit(drm.PERMISSION),
                    PermissionError(errno.EACCES, "permission")):
            with patch.object(drm, "read_frame", side_effect=err), self.assertRaises(type(err)):
                drm.next_frame(4, preview=True)
        sample = (b"XR24", 960, b"new")
        with patch.object(drm, "capture", side_effect=[SystemExit(drm.UNAVAILABLE), sample]) as capture:
            self.assertEqual(drm.next_frame(4), sample)
            self.assertEqual(capture.call_count, 2)

    def test_wait_packets_cannot_send_input_or_reuse_pixels(self):
        for eol in (b"\n", b"\r\n"):
            self.assertEqual(mirror.frame(io.BytesIO(b"BD2 WAIT"+eol)), (0, mirror.WAITING, b""))
        for flags in (mirror.WAITING, mirror.DEVICE_TASK):
            self.assertEqual(mirror.command([1,"-",0,0],1,flags), mirror.IDLE)
            for msg in ([1,"Click",0,0], [1,"Enter",0,0], [1,"-",1,1], [1,"Down",1,1]):
                with self.assertRaises(Fault):
                    mirror.command(msg,1,flags)

    def test_stream_discards_in_flight_input_and_resends_after_handover(self):
        _, data = packet()
        sample = (b"XR24", 960, data)
        # The old and new apps can show identical frames (e.g. a black fade).
        # A key in transit on the old frame must not reach the new app.
        for after_input in (False, True):
            samples = iter([sample, sample, None, None, sample, sample] if after_input else
                           [sample, None, None, sample, sample])
            incoming = SimpleNamespace(buffer=io.BytesIO(b"Enter 0 0\n- 0 0\n- 0 0\n"))
            output = io.BytesIO()
            with patch.object(mirror_device.sys, "stdin", incoming), \
                    patch.object(mirror_device.sys, "stdout", SimpleNamespace(buffer=output)), \
                    patch.object(mirror_device.select, "select", return_value=([incoming], [], [])), \
                    patch.object(mirror_device.time, "sleep"), patch.object(mirror_device, "Pointer") as pointer, \
                    patch.object(mirror_device, "input_flags", side_effect=(3, 1)):
                pointer.return_value.sock = None
                mirror_device.stream(lambda: next(samples))
            self.assertEqual(pointer.return_value.apply.call_count, int(after_input))
            pointer.return_value.close.assert_called_once()
            output.seek(0)
            self.assertEqual(mirror.frame(output)[2], data)
            for _ in range(2):
                self.assertEqual(mirror.frame(output), (0, mirror.WAITING, b""))
            stride, flags, payload = mirror.frame(output)
            self.assertEqual((stride, flags & 3, payload), (960, 1, data))
            self.assertFalse(output.read())

    def test_windows_binary_lf_preserves_frame_boundaries(self):
        a, one = packet()
        b, two = packet(b"RG16", 512)
        for stream in (a+b, (a+b).replace(b"\n", b"\r\n")):
            pipe = io.BytesIO(stream)
            self.assertEqual(mirror.frame(pipe), (960, 3, one))
            self.assertEqual(mirror.frame(pipe), (512, 7, two))
            self.assertFalse(pipe.read())

    def test_bad_frame_and_stale_command(self):
        data, _ = packet()
        for wire in (data[:-1], data.replace(b"XR24", b"bad!"), data.replace(b" 960 ", b" 999 "),
                     data[:-1]+b"!", b"BD2 XR24 960 999999 123 0\n"):
            with self.assertRaises(Fault):
                mirror.frame(io.BytesIO(wire))
        for msg in ([2, "Enter", 0, 0], [1, "Power", 0, 0], [1, "Click\n", 0, 0],
                    [1, "ArrowLeft", 600, 0], [1, "Click", True, 0], [1, "Click", 0, .5],
                    [1, "Enter", 0, 0, 0], [1, {}, 0, 0], [True, "Enter", 0, 0]):
            with self.assertRaises(Fault):
                mirror.command(msg, 1, 3)
        for msg in ([1, "Enter", 0, 0], [1, "Click", 0, 0], [1, "-", -1, 0]):
            with self.assertRaises(Fault):
                mirror.command(msg, 1, 0)

    def test_same_frame_requires_matching_prior_layout(self):
        for wire, prior in ((b"BD2 XR24 960 0 0 35\n", None), (b"BD2 XR24 960 0 1 35\n", (960, 0)),
                            (b"BD2 RG16 512 0 0 35\n", (960, 0)), (b"BD2 XR24 960 0 0 66\n", (960, 0))):
            with self.assertRaises(Fault):
                mirror.frame(io.BytesIO(wire), prior)
        self.assertEqual(mirror.frame(io.BytesIO(b"BD2 XR24 960 0 0 51\r\n"), (960, 0)), (960, 51, b""))

    def test_absolute_gestures_are_negotiated_and_bounded(self):
        for bad in ([1, "Down", -1, 0], [1, "Up", 536, 1], [1, "Hold", 0, 240],
                    [1, "Click", 0, 0], [1, "-", 5, 8], [1, "Enter", 1, 1]):
            with self.assertRaises(Fault):
                mirror.command(bad, 1, 19)
        with self.assertRaises(Fault):
            mirror.command([1, "Down", 0, 0], 1, 3)
        packets = []
        pointer = mirror_device.Pointer()
        pointer.sock = SimpleNamespace(sendall=packets.append)
        for op in ("Down", "Move", "Hold", "Up", "Cancel"):
            pointer.apply(mirror.command([7, op, 535, 239], 7, 19), False)
            self.assertEqual(struct.unpack("<cHHI", packets[-1])[:3], (op[:1].encode(), 535, 239))
        with patch.object(mirror_device, "send") as wake:
            pointer.apply(b"Down 3 4\n", True)
            self.assertEqual(packets[-1][:1], b"C")
            wake.assert_called_once()

    def test_board_accepts_only_navigation_and_paired_taps(self):
        with patch.object(mirror_device, "send") as output:
            for name in mirror.KEYS:
                mirror_device.apply_input(mirror.command([1, name, 0, 0], 1, 3))
                mouse, raw = output.call_args.args
                self.assertFalse(mouse)
                events = [e[2:] for e in struct.iter_unpack("<iiHHi", raw)]
                key = mirror_device.KEYS[name]
                self.assertEqual(events, [(1,key,1), (0,0,0), (1,key,0), (0,0,0)])
            output.reset_mock()
            for wire in (b"Power 12 0", b"Click 0 0", b"- 5 -4", b"Click 0 300", b"0 0 0", b"Enter 1 2 3"):
                with self.assertRaises(ValueError):
                    mirror_device.apply_input(wire)
            output.assert_not_called()
            for message in ([1, "Click", 0, 0], [1, "-", 5, -4]):
                with self.assertRaises(Fault):
                    mirror.command(message, 1, 3)


class Session(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        b = self.board = Backend(Path(temp.name), FakeTools())
        self.addCleanup(b.journal.db.close)
        b.cfg.update(board="lab", adb="ADB1")
        self.valid = True
        self.start = {"board":"lab", "target":"ADB1", "code":"abc"}
        self.frames = []
        self.commands = []
        self.server = SimpleNamespace(backend=b, closing=threading.Event(), mirror_source=self.source,
                                      auth=SimpleNamespace(valid=lambda t: self.valid and t=="abc"))
        self.ws = SimpleNamespace(connected=True, send=self.frames.append, receive=lambda timeout: None)

    @contextlib.contextmanager
    def source(self, tool, target):
        self.assertEqual(target, "ADB1")
        def read(action):
            self.commands.append(action)
            return 960, 3, b"test"
        yield read

    def test_local_binding_login_and_one_consumer(self):
        for data in ({"code":"bad"}, {"station":"peer"}, {"board":"other"}, {"target":"other"}):
            with self.assertRaises(Fault):
                mirror.serve(self.server, self.ws, dict(self.start, **data))
        self.assertFalse(self.board.mirror_lock.locked())
        with self.board.mirror_lock, self.assertRaisesRegex(Fault, "另一个"):
            mirror.serve(self.server, self.ws, self.start)
        self.assertFalse(self.frames or self.commands)

    def test_one_response_per_frame_and_release(self):
        replies = iter([json.dumps([1,"ArrowLeft",0,0]), None])
        self.ws.receive = lambda timeout: next(replies)
        mirror.serve(self.server, self.ws, self.start)
        self.assertEqual(self.commands, [None,b"ArrowLeft 0 0\n"])
        self.assertEqual(self.frames[0], struct.pack("<IHH",1,960,3)+b"test")
        self.assertFalse(self.board.mirror_lock.locked())

    def test_release_backup_keeps_current_preview_and_input(self):
        def receive(timeout):
            if len(self.frames) == 1:
                self.board.programs.worker = SimpleNamespace(backup_only=True)
                return json.dumps([1, "Enter", 0, 0])
            self.board.programs.worker = None
        self.ws.receive = receive
        with patch.object(self.board, "target", wraps=self.board.target) as target:
            mirror.serve(self.server, self.ws, self.start)
        self.assertEqual(target.call_count, 1)
        self.assertEqual(self.frames[1], struct.pack("<IHH", 2, 960, 3)+b"test")
        self.assertEqual(self.commands, [None, b"Enter 0 0\n"])

    def test_app_launch_yields_adb_but_keeps_websocket_and_rechecks_target(self):
        def receive(timeout):
            n = len(self.frames)
            if n == 1:
                self.board.programs.worker = object()
                return json.dumps([n,"Enter",0,0])
            if n == 2:
                self.board.programs.worker = None
                return json.dumps([n,"-",0,0])
            return None
        self.ws.receive = receive
        with patch.object(self.board, "target", wraps=self.board.target) as target:
            mirror.serve(self.server,self.ws,self.start)
        self.assertEqual(target.call_count, 2)
        self.assertEqual(self.frames[1], struct.pack("<IHH",2,0,mirror.DEVICE_TASK))
        self.assertEqual(self.frames[2], struct.pack("<IHH",3,960,3)+b"test")
        self.assertEqual(self.commands, [None,None])

    def test_queued_input_dropped_after_logout_rebind_or_update(self):
        for reason in ("logout", "rebind", "flash", "shutdown"):
            def reply(timeout):
                if reason=="logout":
                    self.valid=False
                elif reason=="rebind":
                    self.board.cfg=self.board.cfg.copy()
                elif reason=="flash":
                    self.board.active="writing"
                else:
                    self.server.closing.set()
                return json.dumps([1,"Click",0,0])
            self.valid=True
            self.board.active=None
            self.commands.clear()
            self.ws.receive=reply
            mirror.serve(self.server,self.ws,self.start)
            self.assertEqual(self.commands, [None])
            self.assertFalse(self.board.mirror_lock.locked())
