"""v1.5.1 安全边界与稳定性回归单元测试。"""

from __future__ import annotations

import asyncio
import logging
import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import display_manager
from app.config import Settings
from app.display_manager import AUTO_VIRTUAL_MONITOR_ID, DisplaySessionConfig, ExtendDisplayManager
from app.errors import ApiError
from app.main import create_app
from app.security import SecretRedactingFilter, is_allowed_host, is_allowed_origin, redact_secrets


def _wait_devices(client: TestClient, headers: dict[str, str] | None = None) -> list[dict]:
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        resp = client.get("/api/devices", headers=headers or {})
        if resp.status_code == 200 and len(resp.json()["data"]["devices"]) >= 2:
            return resp.json()["data"]["devices"]
        time.sleep(0.05)
    return []


def test_cors_wildcard_rejected() -> None:
    with pytest.raises(ValueError, match="通配符"):
        Settings(mock=True, adb_path=None, cors_origins=("*",))


def test_host_and_origin_guards() -> None:
    assert is_allowed_host("127.0.0.1:18765") is True
    assert is_allowed_host("localhost:8765") is True
    assert is_allowed_host("[::1]:8765") is True
    assert is_allowed_host("evil.example.com:8765") is False

    assert is_allowed_origin(None) is True
    assert is_allowed_origin("http://127.0.0.1:18765") is True
    assert is_allowed_origin("http://localhost:5173") is True
    assert is_allowed_origin("https://evil.example.com") is False
    assert is_allowed_origin("http://localhost:80@evil.example.com") is False


def test_monitors_overview_omits_display_token_and_tablet_token_endpoint_works() -> None:
    app = create_app(Settings(mock=True, adb_path=None, port=18765))
    with TestClient(app) as client:
        inactive = client.post("/api/display/tablet-token")
        assert inactive.status_code == 400

        start_resp = client.post(
            "/api/display/start",
            json={"monitorId": "display-1", "serial": "MOCK0001", "fps": 60, "maxWidth": 1280},
        )
        assert start_resp.status_code == 200
        started = start_resp.json()["data"]
        assert started["token"]
        assert "/tablet?token=" in started["tabletUrl"]

        overview_resp = client.get("/api/display/monitors")
        assert overview_resp.status_code == 200
        session = overview_resp.json()["data"]["session"]
        assert session["active"] is True
        assert "token" not in session
        assert "tabletUrl" not in session

        creds_resp = client.post("/api/display/tablet-token")
        assert creds_resp.status_code == 200
        assert creds_resp.json()["data"]["token"] == started["token"]
        assert creds_resp.json()["data"]["tabletUrl"] == started["tabletUrl"]

        client.post("/api/display/stop")


def test_api_token_enforced_on_http_and_websockets_plus_dns_rebinding_blocked() -> None:
    secret = "unit-test-secret-token-42"
    app = create_app(Settings(mock=True, adb_path=None, api_token=secret))
    with TestClient(app) as client:
        # 健康探针无需密钥（供桌面启动探活）
        assert client.get("/api/system/health").status_code == 200

        # 非回环 Host 直接 403（防 DNS Rebinding）
        assert client.get("/api/system/health", headers={"Host": "rebind.evil.com:8765"}).status_code == 403

        # 外部 Origin 直接 403
        assert (
            client.get(
                "/api/devices",
                headers={"X-Uphone-Token": secret, "Origin": "https://evil.example.com"},
            ).status_code
            == 403
        )

        # 未携带密钥访问敏感 HTTP 接口 → 401
        assert client.get("/api/devices").status_code == 401
        assert client.get("/api/display/monitors").status_code == 401
        assert (
            client.post(
                "/api/devices/MOCK0001/unlock",
                json={"mode": "pin_or_password", "credential": "123456"},
            ).status_code
            == 401
        )

        # 携带正确密钥放行
        auth_headers = {"X-Uphone-Token": secret}
        devices = _wait_devices(client, headers=auth_headers)
        assert len(devices) == 2

        # 未携带密钥连控制 WS 应被拒绝
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/control/MOCK0001"):
                pass

        # 通过 Sec-WebSocket-Protocol 携带密钥成功连接
        with client.websocket_connect(
            "/ws/control/MOCK0001",
            subprotocols=[f"uphone-auth.{secret}"],
        ) as ws:
            ws.send_json({"type": "touch", "action": "down", "x": 0.5, "y": 0.5, "pointerId": 1})
            ack = ws.receive_json()
            assert ack["type"] == "ack"
            assert ack["code"] == 0

        # 外部 Origin 连副屏输入 WS 应被拒绝
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(
                "/ws/display/input?token=any",
                headers={"Origin": "https://evil.example.com"},
            ):
                pass


def test_diagnose_succeeds_while_mock_stream_is_running() -> None:
    app = create_app(Settings(mock=True, adb_path=None))
    with TestClient(app) as client:
        _wait_devices(client)
        with client.websocket_connect("/ws/stream/MOCK0002") as ws:
            _ = ws.receive_bytes()
            resp = client.get("/api/devices/MOCK0002/diagnose")
            assert resp.status_code == 200
            body = resp.json()
            assert body["code"] == 0
            stream_check = next(c for c in body["data"]["checks"] if c["id"] == "stream")
            assert stream_check["status"] == "ok"
            assert "Mock" in stream_check["detail"]


def test_pause_streams_force_single_serial_does_not_stop_others() -> None:
    app = create_app(Settings(mock=True, adb_path=None))
    with TestClient(app) as client:
        _wait_devices(client)
        with client.websocket_connect("/ws/stream/MOCK0001") as ws1, client.websocket_connect(
            "/ws/stream/MOCK0002"
        ) as ws2:
            _ = ws1.receive_bytes()
            _ = ws2.receive_bytes()
            resp = client.post("/api/streams/pause", json={"force": True, "serial": "MOCK0001"})
            assert resp.status_code == 200
            assert resp.json()["data"]["paused"] == ["MOCK0001"]
            assert app.state.ctx.scrcpy.status("MOCK0001")["mode"] == "none"
            assert app.state.ctx.scrcpy.status("MOCK0002")["mode"] == "mock"


def test_start_session_rolls_back_virtual_display_on_timeout(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    calls: list[bool] = []

    def fake_enumerate(*, mock: bool = False):  # noqa: ARG001
        return []

    def fake_set_virtual(active: bool, *, mock: bool = False):  # noqa: ARG001
        calls.append(active)
        return {"active": active, "changed": True}

    async def fake_wait_virtual(_self, timeout: float = 0.0):  # noqa: ARG001
        return None

    monkeypatch.setattr(display_manager, "_enumerate_monitors", fake_enumerate)
    monkeypatch.setattr(display_manager, "_set_virtual_display_active", fake_set_virtual)
    monkeypatch.setattr(ExtendDisplayManager, "_wait_for_virtual_monitor", fake_wait_virtual)

    mgr = ExtendDisplayManager(
        Settings(mock=True, adb_path=None),
        adb=None,  # type: ignore[arg-type]
        prefs_path=tmp_path / "prefs.json",
    )

    with pytest.raises(ApiError):
        asyncio.run(
            mgr.start_session(
                DisplaySessionConfig(monitor_id=AUTO_VIRTUAL_MONITOR_ID, serial=None, fps=60),
                server_port=18765,
            )
        )

    assert calls == [True, False]
    assert mgr._virtual_display_auto_activated is False


def test_secret_redaction_and_log_filter() -> None:
    assert redact_secrets("GET /tablet?token=SecretTok123&apiToken=ApiKey999") == "GET /tablet?token=***&apiToken=***"
    assert (
        redact_secrets("adb -s MOCK0001 shell input text MyPin987654")
        == "adb -s MOCK0001 shell input text ***"
    )

    flt = SecretRedactingFilter()
    rec = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="am start http://127.0.0.1:8765/tablet?token=%s",
        args=("TopSecretTokenValue",),
        exc_info=None,
    )
    assert flt.filter(rec) is True
    assert "TopSecretTokenValue" not in rec.getMessage()
    assert "token=***" in rec.getMessage()
