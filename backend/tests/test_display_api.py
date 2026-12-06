"""有线扩展副屏 REST 与 WebSocket 端到端集成测试（Mock 模式，无真机依赖）。"""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.scrcpy_protocol import FRAME_HEADER_SIZE, MSG_CONFIG, MSG_JPEG, MSG_VIDEO, decode_frame_header


def _client() -> TestClient:
    settings = Settings(mock=True, adb_path=None, port=18765)
    return TestClient(create_app(settings))


def test_display_monitors_and_vdd_config() -> None:
    with _client() as client:
        resp = client.get("/api/display/monitors")
        assert resp.status_code == 200
        body = resp.json()
        assert body["code"] == 0
        data = body["data"]
        assert len(data["monitors"]) == 2
        assert any(m["isVirtual"] for m in data["monitors"])
        assert data["virtualDisplay"]["hasActiveVirtualMonitor"] is True
        assert data["ffmpegAvailable"] is True
        assert data["session"]["active"] is False

        vdd_resp = client.get("/api/display/vdd-config?width=2560&height=1600&refreshHz=120")
        assert vdd_resp.status_code == 200
        vdd_data = vdd_resp.json()["data"]
        assert vdd_data["width"] == 2560
        assert vdd_data["height"] == 1600
        assert vdd_data["refreshHz"] == 120
        assert "2560" in vdd_data["xmlSnippet"]
        assert len(vdd_data["guideSteps"]) >= 3


def test_display_lifecycle_ws_stream_and_input() -> None:
    with _client() as client:
        start_resp = client.post(
            "/api/display/start",
            json={
                "monitorId": "display-1",
                "serial": "MOCK0001",
                "fps": 60,
                "maxWidth": 1280,
                "bitRate": 12000000,
                "encoder": "auto",
                "captureMode": "auto",
                "touchEnabled": True,
            },
        )
        assert start_resp.status_code == 200
        session = start_resp.json()["data"]
        assert session["active"] is True
        assert session["reverseActive"] is True
        token = session["token"]
        assert token and f"/tablet?token={token}" in session["tabletUrl"]

        # 无效 token 应被拒绝并关闭
        with client.websocket_connect("/ws/display/stream?token=invalid-token") as ws_bad:
            err = ws_bad.receive_json()
            assert err["code"] == 1400

        # 有效 token 应收到 0x01 配置帧与 0x03/0x02 图像帧
        with client.websocket_connect(f"/ws/display/stream?token={token}") as ws_stream:
            seen_types: set[int] = set()
            config_payload: dict | None = None
            for _ in range(8):
                raw = ws_stream.receive_bytes()
                assert len(raw) > FRAME_HEADER_SIZE
                msg_type, _flags, _pts = decode_frame_header(raw[:FRAME_HEADER_SIZE])
                seen_types.add(msg_type)
                if msg_type == MSG_CONFIG:
                    config_payload = json.loads(raw[FRAME_HEADER_SIZE:].decode("utf-8"))
                if MSG_CONFIG in seen_types and (seen_types & {MSG_VIDEO, MSG_JPEG}):
                    break
            assert MSG_CONFIG in seen_types
            assert seen_types & {MSG_VIDEO, MSG_JPEG}
            assert config_payload is not None
            assert config_payload["monitorId"] == "display-1"
            assert config_payload["touchEnabled"] is True

        # 输入通道：ping/pong + pointer + wheel + 触控总开关切换
        with client.websocket_connect(f"/ws/display/input?token={token}") as ws_in:
            init_status = ws_in.receive_json()
            assert init_status["type"] == "status"
            assert init_status["touchEnabled"] is True

            ws_in.send_json({"type": "ping", "ts": 123456})
            pong = ws_in.receive_json()
            assert pong == {"type": "pong", "ts": 123456}

            ws_in.send_json({"type": "pointer", "action": "click", "x": 0.5, "y": 0.5, "button": "left"})
            ack = ws_in.receive_json()
            assert ack["type"] == "ack"
            assert ack["ok"] is True
            assert ack["data"]["dryRun"] is True

            # 关闭触控后应忽略输入
            toggle_resp = client.post("/api/display/touch", json={"enabled": False})
            assert toggle_resp.status_code == 200
            assert toggle_resp.json()["data"]["touchEnabled"] is False

            ws_in.send_json({"type": "wheel", "x": 0.5, "y": 0.5, "deltaY": -120})
            ignored = ws_in.receive_json()
            assert ignored["type"] == "ack"
            assert ignored["ok"] is False
            assert ignored["data"]["ignored"] is True

        # 一键在平板打开
        open_resp = client.post("/api/display/open-tablet", json={"serial": "MOCK0001"})
        assert open_resp.status_code == 200
        assert open_resp.json()["data"]["launched"] is True

        # 停止会话
        stop_resp = client.post("/api/display/stop")
        assert stop_resp.status_code == 200
        assert stop_resp.json()["data"]["active"] is False
