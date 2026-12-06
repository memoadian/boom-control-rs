from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


DESKTOP = Path(__file__).resolve().parents[1]
ROOT = DESKTOP.parents[1]
sys.path.insert(0, str(DESKTOP))

from client import Client, DaemonError


@contextmanager
def reply_server(response):
    with TemporaryDirectory(prefix="boom-client-") as temporary:
        path = Path(temporary) / "control.sock"
        with socket.socket(socket.AF_UNIX) as server, ThreadPoolExecutor() as executor:
            server.bind(str(path))
            server.listen()
            server.settimeout(3)

            def serve():
                connection, _ = server.accept()
                with connection, connection.makefile("rb") as stream:
                    connection.settimeout(3)
                    request = json.loads(stream.readline())
                    connection.sendall(response)
                    return request

            yield path, executor.submit(serve)


class ClientTests(unittest.TestCase):
    def test_reads_full_status_from_the_daemon(self):
        payload = (ROOT / "fixtures/ipc/status.json").read_text(encoding="utf-8")
        response = json.dumps(json.loads(payload), ensure_ascii=False).encode("utf-8") + b"\n"
        with reply_server(response) as (path, request):
            status = Client(path).status(force=True)
            self.assertEqual(request.result(), {"command": "status", "force": True, "address": None})
        self.assertEqual(status.device, "BOOM 4 (simulada)")
        self.assertEqual(status.history[0].percentage, 64)
        self.assertEqual(status.audio.volume, 25)

    def test_rejects_incomplete_response_and_device_errors(self):
        for response, reason in [
            (b'{"ok":true}', "Respuesta incompleta"),
            (b'{"ok":false,"error":"Bocina desconectada"}\n', "Bocina desconectada"),
        ]:
            with self.subTest(reason=reason):
                with reply_server(response) as (path, request):
                    with self.assertRaisesRegex(DaemonError, reason):
                        Client(path).request("ping")
                    self.assertEqual(request.result(), {"command": "ping"})

    def test_cli_volume_goes_to_the_selected_socket(self):
        with reply_server(b'{"ok":true,"audio":{"volume":48}}\n') as (path, request):
            completed = subprocess.run(
                [sys.executable, str(DESKTOP / "boom-control"), "--socket", str(path), "--api", "volume", "48"],
                capture_output=True, text=True, timeout=5, check=True,
            )
            self.assertEqual(request.result(), {"command": "volume", "percent": 48})
            self.assertEqual(json.loads(completed.stdout)["audio"]["volume"], 48)

    def test_cli_unavailable_daemon_returns_a_json_error(self):
        with TemporaryDirectory(prefix="boom-client-") as temporary:
            path = Path(temporary) / "missing.sock"
            completed = subprocess.run(
                [sys.executable, str(DESKTOP / "boom-control"), "--socket", str(path), "--json"],
                capture_output=True, text=True, timeout=5, check=False,
            )
            self.assertEqual(completed.returncode, 1)
            self.assertIn("missing.sock", json.loads(completed.stdout)["error"])
