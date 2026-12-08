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


def test_display_v13_tablet_toolbar_ws_and_stream_pause_routes() -> None:
    """全面端到端测试：平板侧边工具条 WS 指令（快捷键/文本/触控双向同步/断开收屏）、
    虚拟屏开关 REST、即插即用偏好 REST 以及后台手机流即时暂停。
    """
    with _client() as client:
        # 1) 虚拟屏无弹窗开关与即插即用偏好 REST
        r_am = client.post("/api/display/auto-manage", json={"enabled": True})
        assert r_am.status_code == 200
        assert r_am.json()["data"]["autoManageVirtualDisplay"] is True

        r_as = client.post(
            "/api/display/auto-start",
            json={"enabled": True, "serial": "MOCK0001", "fps": 144, "maxWidth": 0, "bitRate": 20_000_000},
        )
        assert r_as.status_code == 200
        assert r_as.json()["data"]["enabled"] is True
        assert r_as.json()["data"]["serial"] == "MOCK0001"
        assert r_as.json()["data"]["fps"] == 144

        r_voff = client.post("/api/display/virtual-display", json={"active": False})
        assert r_voff.status_code == 200
        assert r_voff.json()["data"]["result"]["active"] is False
        assert len(r_voff.json()["data"]["overview"]["monitors"]) == 1

        # 2) 使用 auto-virtual 启动副屏 -> 自动展开并开始推流
        start_resp = client.post(
            "/api/display/start",
            json={"monitorId": "auto-virtual", "serial": "MOCK0001", "fps": 144, "maxWidth": 0, "bitRate": 20_000_000},
        )
        assert start_resp.status_code == 200
        session = start_resp.json()["data"]
        assert session["active"] is True
        assert session["monitor"]["id"] == "display-1"
        token = session["token"]

        # 3) 平板侧边悬浮工具条 WS 全链路：快捷键、Unicode 文本、双向触控锁、一键断开收屏
        with client.websocket_connect(f"/ws/display/input?token={token}") as ws_in:
            init_status = ws_in.receive_json()
            assert init_status["type"] == "status"

            ws_in.send_json({"type": "shortcut", "name": "desktop"})
            ack_sc = ws_in.receive_json()
            assert ack_sc["type"] == "ack" and ack_sc["ok"] is True

            ws_in.send_json({"type": "text", "value": "测试123"})
            ack_txt = ws_in.receive_json()
            assert ack_txt["type"] == "ack" and ack_txt["ok"] is True

            ws_in.send_json({"type": "set_touch", "enabled": False})
            st_off = ws_in.receive_json()
            assert st_off["type"] == "status" and st_off["touchEnabled"] is False

            # 触控锁定后指针被忽略，但工具条快捷键仍放行
            ws_in.send_json({"type": "pointer", "action": "click", "x": 0.5, "y": 0.5})
            ack_ign = ws_in.receive_json()
            assert ack_ign["ok"] is False and ack_ign["data"]["reason"] == "touch_disabled"

            ws_in.send_json({"type": "shortcut", "name": "esc"})
            ack_esc = ws_in.receive_json()
            assert ack_esc["ok"] is True

            # 一键断开并收起电脑副屏
            ws_in.send_json({"type": "disconnect_session"})
            stopping = ws_in.receive_json()
            assert stopping["type"] == "session_stopping" and stopping["ok"] is True

        # 确认副屏已停止并自动收起虚拟屏
        mon_after = client.get("/api/display/monitors").json()["data"]
        assert mon_after["session"]["active"] is False

        # 恢复 Mock 虚拟屏默认展开态，不影响其他测试
        client.post("/api/display/virtual-display", json={"active": True})

        # 4) 手机推流 WS 断开后立刻被 /api/streams/pause 回收
        devices = client.get("/api/devices").json()["data"]["devices"]
        assert devices
        serial = devices[0]["serial"]
        with client.websocket_connect(f"/ws/stream/{serial}") as ws_phone:
            raw = ws_phone.receive_bytes()
            assert len(raw) > FRAME_HEADER_SIZE
        pause_resp = client.post("/api/streams/pause", json={"force": False})
        assert pause_resp.status_code == 200
        assert serial in pause_resp.json()["data"]["paused"]


def test_display_hevc_chroma_and_live_sharpen_api() -> None:
    app = create_app(Settings(mock=True))
    with TestClient(app) as client:
        monitors = client.get("/api/display/monitors").json()["data"]["monitors"]
        target_id = monitors[0]["id"]

        start_resp = client.post(
            "/api/display/start",
            json={
                "monitorId": target_id,
                "fps": 120,
                "maxWidth": 0,
                "bitRate": 30_000_000,
                "videoCodec": "hevc",
                "chroma": "444",
                "sharpen": "mild",
            },
        )
        assert start_resp.status_code == 200
        sess = start_resp.json()["data"]
        assert sess["videoCodec"] == "hevc"
        assert sess["chroma"] == "444"
        assert sess["sharpen"] == "mild"
        token = sess["token"]

        # 实时切换锐化（REST + WS 双向同步，无需重启）
        sh_resp = client.post("/api/display/sharpen", json={"sharpen": "strong"})
        assert sh_resp.status_code == 200
        assert sh_resp.json()["data"]["sharpen"] == "strong"

        with client.websocket_connect(f"/ws/display/input?token={token}") as ws_in:
            init_st = ws_in.receive_json()
            assert init_st["type"] == "status" and init_st["sharpen"] == "strong"
            ws_in.send_json({"type": "set_sharpen", "sharpen": "off"})
            updated = ws_in.receive_json()
            assert updated["type"] == "status" and updated["sharpen"] == "off"

        # 校验配置帧中包含 videoCodec / chroma / sharpen
        with client.websocket_connect(f"/ws/display/stream?token={token}") as ws_stream:
            raw_cfg = ws_stream.receive_bytes()
            msg_type, _, _ = decode_frame_header(raw_cfg[:FRAME_HEADER_SIZE])
            assert msg_type == MSG_CONFIG
            cfg = json.loads(raw_cfg[FRAME_HEADER_SIZE:].decode("utf-8"))
            assert cfg["videoCodec"] == "hevc"
            assert cfg["chroma"] == "444"
            assert cfg["sharpen"] == "off"

        assert client.post("/api/display/stop").json()["code"] == 0
