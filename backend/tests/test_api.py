"""REST / WebSocket 端到端测试（Mock 模式，无真机）。"""

from __future__ import annotations

import struct
import time

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.mock import MOCK_PASSWORD
from app.scrcpy_protocol import FRAME_HEADER_SIZE, decode_frame_header


def _client() -> TestClient:
    return TestClient(create_app(Settings(mock=True, adb_path=None)))


def _wait_devices(client: TestClient, expected: int = 2, timeout: float = 5.0) -> list[dict]:
    deadline = time.monotonic() + timeout
    devices: list[dict] = []
    while time.monotonic() < deadline:
        response = client.get("/api/devices")
        body = response.json()
        assert body["code"] == 0, body
        devices = body["data"]["devices"]
        if len(devices) >= expected:
            return devices
        time.sleep(0.05)
    return devices


def test_health_and_devices() -> None:
    with _client() as client:
        health = client.get("/api/system/health").json()
        assert health["code"] == 0
        data = health["data"]
        assert data["mock"] is True
        assert data["adbAvailable"] is True
        assert data["deviceCount"] == 2
        assert data["version"]

        devices = _wait_devices(client)
        assert {device["serial"] for device in devices} == {"MOCK0001", "MOCK0002"}
        locked = next(device for device in devices if device["serial"] == "MOCK0001")
        assert locked["screen"]["isLocked"] is True
        assert locked["resolution"] == {"width": 1080, "height": 2400}
        assert locked["stream"]["codec"] in {"h264", "jpeg"}
        assert isinstance(locked["capabilities"]["touchInject"], bool)


def test_unknown_device_returns_1002() -> None:
    with _client() as client:
        _wait_devices(client)
        response = client.get("/api/devices/NOPE")
        assert response.status_code == 404
        assert response.json()["code"] == 1002


def test_unlock_wrong_then_correct() -> None:
    with _client() as client:
        _wait_devices(client)
        wrong = client.post(
            "/api/devices/MOCK0001/unlock",
            json={"mode": "pin_or_password", "credential": "000000", "method": "adb_input"},
        )
        assert wrong.status_code == 200
        body = wrong.json()
        assert body["code"] == 1005
        assert body["data"]["unlocked"] is False
        assert body["data"]["isLocked"] is True

        correct = client.post(
            "/api/devices/MOCK0001/unlock",
            json={"mode": "pin_or_password", "credential": MOCK_PASSWORD, "method": "adb_input"},
        )
        assert correct.status_code == 200
        result = correct.json()
        assert result["code"] == 0
        assert result["data"]["unlocked"] is True
        assert result["data"]["isLocked"] is False
        assert result["data"]["methodUsed"] == "adb_input"


def test_unlock_validation_does_not_echo_credential() -> None:
    with _client() as client:
        _wait_devices(client)
        response = client.post(
            "/api/devices/MOCK0001/unlock",
            json={"mode": "pattern", "patternNodes": [1, 1, 2, 3]},
        )
        body = response.json()
        assert response.status_code == 400
        assert body["code"] == 1400
        assert "1, 1, 2" not in response.text
        assert "input" not in body["data"]


def test_power_swipe_keyevent_screenshot() -> None:
    with _client() as client:
        _wait_devices(client)

        power = client.post("/api/devices/MOCK0001/power", json={"action": "wake"}).json()
        assert power["code"] == 0
        assert power["data"]["action"] == "wake"

        swipe = client.post("/api/devices/MOCK0001/lockscreen/swipe-up").json()
        assert swipe["code"] == 0

        keyevent = client.post("/api/devices/MOCK0001/keyevent", json={"keycode": 224}).json()
        assert keyevent["code"] == 0

        png = client.get("/api/devices/MOCK0001/screenshot")
        assert png.status_code == 200
        assert png.headers["content-type"].startswith("image/png")
        assert png.content.startswith(b"\x89PNG")

        as_json = client.get("/api/devices/MOCK0001/screenshot", params={"format": "json"}).json()
        assert as_json["code"] == 0
        assert as_json["data"]["format"] == "png"
        assert as_json["data"]["base64"].startswith("iVBOR")


def test_diagnose_lists_checks() -> None:
    with _client() as client:
        _wait_devices(client)
        body = client.get("/api/devices/MOCK0001/diagnose").json()
        assert body["code"] == 0
        checks = body["data"]["checks"]
        ids = {check["id"] for check in checks}
        assert {"adb", "authorization", "inject_permission", "screen", "resolution"} <= ids
        summary = body["data"]["summary"]
        assert set(summary) == {"ok", "warn", "error"}
        assert sum(summary.values()) == len(checks)


def test_ws_monitor_snapshot() -> None:
    with _client() as client:
        _wait_devices(client)
        with client.websocket_connect("/ws/monitor") as websocket:
            message = websocket.receive_json()
            assert message["type"] == "snapshot"
            assert {device["serial"] for device in message["devices"]} == {"MOCK0001", "MOCK0002"}


def test_ws_stream_receives_protocol_frames() -> None:
    with _client() as client:
        _wait_devices(client)
        with client.websocket_connect("/ws/stream/MOCK0001") as websocket:
            seen_types: set[int] = set()
            for _ in range(6):
                payload = websocket.receive_bytes()
                assert len(payload) > FRAME_HEADER_SIZE
                msg_type, _flags, pts = decode_frame_header(payload[:FRAME_HEADER_SIZE])
                seen_types.add(msg_type)
                assert pts >= 0
                if 3 in seen_types and 1 in seen_types:
                    break
            assert 1 in seen_types  # 至少收到一次 JSON 配置帧
            assert seen_types & {2, 3}  # 至少收到一次视频/JPEG 帧


def test_ws_stream_accepts_120fps_and_original_size_query() -> None:
    with _client() as client:
        _wait_devices(client)
        with client.websocket_connect("/ws/stream/MOCK0001?maxFps=120&maxSize=0&bitRate=12000000") as websocket:
            payload = websocket.receive_bytes()
            assert len(payload) > FRAME_HEADER_SIZE


def test_static_hosting_and_shutdown_token(tmp_path) -> None:
    static_dir = tmp_path / "static"
    assets_dir = static_dir / "assets"
    assets_dir.mkdir(parents=True)
    (static_dir / "index.html").write_text("<html><body>desktop-ok</body></html>", encoding="utf-8")
    (assets_dir / "app.js").write_text("console.log('ok')", encoding="utf-8")

    settings = Settings(
        mock=True,
        adb_path=None,
        static_dir=static_dir,
        shutdown_token="secret-token-123",
    )
    app = create_app(settings)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        index_res = client.get("/")
        assert index_res.status_code == 200
        assert "desktop-ok" in index_res.text

        asset_res = client.get("/assets/app.js")
        assert asset_res.status_code == 200
        assert "console.log('ok')" in asset_res.text

        denied = client.post("/api/system/shutdown", headers={"X-Shutdown-Token": "wrong"})
        assert denied.status_code == 403

        class _FakeServer:
            should_exit = False

        fake_server = _FakeServer()
        app.state.uvicorn_server = fake_server
        allowed = client.post("/api/system/shutdown", headers={"X-Shutdown-Token": "secret-token-123"})
        assert allowed.status_code == 200
        assert allowed.json()["data"]["shuttingDown"] is True
        assert fake_server.should_exit is True


def test_devices_scan_and_multi_device_reconcile() -> None:
    from app.mock import MockDevice

    with _client() as client:
        devices = _wait_devices(client, expected=2)
        assert len(devices) == 2

        app = client.app
        ctx = app.state.ctx
        ctx.monitor.adb.devices["MOCK0003"] = MockDevice(serial="MOCK0003", model="Galaxy S24", brand="Samsung")
        scanned = client.get("/api/devices?scan=1").json()
        assert scanned["code"] == 0
        serials = {d["serial"] for d in scanned["data"]["devices"]}
        assert serials == {"MOCK0001", "MOCK0002", "MOCK0003"}

        # 拔掉 MOCK0002 后再次扫描应同步清除
        ctx.monitor.adb.devices.pop("MOCK0002")
        rescan = client.get("/api/devices?scan=1").json()
        assert {d["serial"] for d in rescan["data"]["devices"]} == {"MOCK0001", "MOCK0003"}


def test_ws_stream_unknown_device_reports_error() -> None:
    with _client() as client:
        _wait_devices(client)
        with client.websocket_connect("/ws/stream/NOPE") as websocket:
            message = websocket.receive_json()
            assert message["code"] == 1002
            assert message["code"] != 0


def test_ws_control_touch_and_error() -> None:
    with _client() as client:
        _wait_devices(client)
        with client.websocket_connect("/ws/control/MOCK0001") as websocket:
            websocket.send_json({"type": "touch", "action": "down", "x": 0.5, "y": 0.5, "pointerId": 1})
            ack = websocket.receive_json()
            assert ack["type"] == "ack"
            assert ack["code"] == 0

            websocket.send_json({"type": "unknown-op"})
            error = websocket.receive_json()
            assert error["type"] == "error"
            assert error["code"] == 1400