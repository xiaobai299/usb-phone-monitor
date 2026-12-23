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


def test_secret_redacting_filter_preserves_uvicorn_access_formatter() -> None:
    from uvicorn.logging import AccessFormatter

    flt = SecretRedactingFilter()
    formatter = AccessFormatter(fmt='%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False)
    rec = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("127.0.0.1:54321", "GET", "/tablet?token=TopSecretToken999&app=1", "1.1", 200),
        exc_info=None,
    )
    assert flt.filter(rec) is True
    assert isinstance(rec.args, tuple) and len(rec.args) == 5
    formatted = formatter.format(rec)
    assert "TopSecretToken999" not in formatted
    assert "/tablet?token=***&app=1" in formatted
    assert "200" in formatted


def test_extended_desktop_shortcuts_whitelist() -> None:
    from app.display_input import DESKTOP_SHORTCUTS, DesktopInputInjector
    from app.display_monitors import enumerate_monitors

    expected_keys = {
        "desktop",
        "task_view",
        "screenshot",
        "copy",
        "paste",
        "undo",
        "redo",
        "select_all",
        "save",
        "find",
        "alt_tab",
        "close_tab",
        "reopen_tab",
        "refresh",
        "fullscreen",
        "media_play",
        "vol_mute",
        "vol_up",
        "vol_down",
        "lock_pc",
        "esc",
        "enter",
        "backspace",
    }
    assert set(DESKTOP_SHORTCUTS.keys()) == expected_keys
    assert all(isinstance(vks, tuple) and len(vks) >= 1 and all(isinstance(vk, int) for vk in vks) for vks in DESKTOP_SHORTCUTS.values())

    monitor = enumerate_monitors(mock=True)[0]
    injector = DesktopInputInjector(dry_run=True)
    # 夹带伪造的 wVk / wScan / flags 字段必须被完全忽略，严格按白名单 VK 下发
    res = injector.inject_event(
        monitor,
        {"type": "shortcut", "name": "media_play", "wVk": 0x41, "wScan": 30, "flags": 99},
    )
    assert res["ok"] is True
    assert res["name"] == "media_play"
    assert res["dryRun"] is True
    assert [(rec["wVk"], rec["flags"]) for rec in injector.recorded_events] == [(0xB3, 0), (0xB3, 2)]

    for bad_name in ("not_a_real_shortcut", "", "constructor", "__proto__", "copy;del"):
        with pytest.raises(ApiError):
            injector.inject_event(monitor, {"type": "shortcut", "name": bad_name})


def test_display_ws_get_telemetry_and_ping_unchanged() -> None:
    app = create_app(Settings(mock=True, adb_path=None, port=18765))
    with TestClient(app) as client:
        start_resp = client.post(
            "/api/display/start",
            json={"monitorId": "display-1", "serial": "MOCK0001", "fps": 60, "maxWidth": 1280},
        )
        assert start_resp.status_code == 200
        token = start_resp.json()["data"]["token"]

        with client.websocket_connect(f"/ws/display/input?token={token}") as ws_in:
            init = ws_in.receive_json()
            assert init["type"] == "status"

            ws_in.send_json({"type": "ping", "ts": 999})
            assert ws_in.receive_json() == {"type": "pong", "ts": 999}

            ws_in.send_json({"type": "get_telemetry"})
            tele = ws_in.receive_json()
            assert tele["type"] == "telemetry"
            assert isinstance(tele["bitrateMbps"], (int, float))
            assert isinstance(tele["fps"], (int, float))
            assert "cpuPercent" in tele
            assert "memPercent" in tele

        client.post("/api/display/stop")


def test_strict_semver_and_update_fetch_security_and_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    import json
    import urllib.error
    import urllib.request
    from app import system_info

    # 严格 SemVer 2.0 边界表驱动断言
    assert system_info.parse_semver_strict("v1.6.0") == (1, 6, 0, None)
    assert system_info.parse_semver_strict("1.6.0-beta.1+build.9") == (1, 6, 0, ("beta", "1"))
    assert system_info.parse_semver_strict("release-2027.1.1") is None
    assert system_info.parse_semver_strict("1.6.0.1") is None
    assert system_info.parse_semver_strict("v01.2.3") is None

    assert system_info.is_newer_version("v1.6.0", "1.5.2") is True
    assert system_info.is_newer_version("1.6.0", "1.6.0-beta.1") is True
    assert system_info.is_newer_version("1.6.0-beta.1", "1.6.0") is False
    assert system_info.is_newer_version("1.6.0-beta.2", "1.6.0-beta.1") is True
    assert system_info.is_newer_version("release-2027.1.1", "1.5.2") is False
    assert system_info.is_newer_version("1.6.0.1", "1.6.0") is False

    # 覆盖 _fetch_latest_release_sync 的 urlopen、timeout=5.0、恶意 html_url 替换与缓存生命周期
    system_info.clear_update_cache()
    fetch_calls: list[dict[str, object]] = []
    mock_payload: dict[str, object] = {
        "tag_name": "v1.6.0",
        "html_url": "https://evil.example.com/phish",
        "name": "v1.6.0",
        "published_at": "2026-12-23T00:00:00Z",
    }

    class _FakeResp:
        def __init__(self, payload: dict[str, object]) -> None:
            self._raw = json.dumps(payload).encode("utf-8")

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: object) -> bool:
            return False

        def read(self, _limit: int = -1) -> bytes:
            return self._raw

    def fake_urlopen(req: urllib.request.Request, timeout: float = 0.0):
        fetch_calls.append({"url": req.full_url, "timeout": timeout})
        if mock_payload.get("_raise"):
            raise urllib.error.URLError("offline")
        return _FakeResp(mock_payload)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    app = create_app(Settings(mock=True, adb_path=None, app_version="1.5.2"))
    with TestClient(app) as client:
        # 1) 首次请求：恶意 html_url 必须被替换为官方 releases/latest，且 timeout=5.0
        r1 = client.get("/api/system/check-update").json()["data"]
        assert len(fetch_calls) == 1
        assert fetch_calls[0]["timeout"] == 5.0
        assert r1["hasUpdate"] is True
        assert r1["releaseUrl"] == f"{system_info.ALLOWED_RELEASE_URL_PREFIX}latest"

        # 2) 6 小时内再次请求命中缓存，不再发外部请求
        r2 = client.get("/api/system/check-update").json()["data"]
        assert len(fetch_calls) == 1
        assert r2["latestVersion"] == "1.6.0"

        # 3) force=1 绕过缓存，且合法官方 URL 被保留
        mock_payload["html_url"] = f"{system_info.ALLOWED_RELEASE_URL_PREFIX}tag/v1.6.0"
        r3 = client.get("/api/system/check-update?force=1").json()["data"]
        assert len(fetch_calls) == 2
        assert r3["releaseUrl"] == f"{system_info.ALLOWED_RELEASE_URL_PREFIX}tag/v1.6.0"

        # 4) 恶意协议 javascript: / 非法 tag_name 均被拦截
        mock_payload["tag_name"] = "release-2027.1.1"
        mock_payload["html_url"] = "javascript:alert(1)"
        r4 = client.get("/api/system/check-update?force=1").json()["data"]
        assert r4["hasUpdate"] is False
        assert r4["releaseUrl"] == f"{system_info.ALLOWED_RELEASE_URL_PREFIX}latest"
        assert r4["error"]

        # 5) 离线 URLError 静默降级为 hasUpdate=False + 中文提示
        mock_payload["_raise"] = True
        r5 = client.get("/api/system/check-update?force=1").json()["data"]
        assert r5["hasUpdate"] is False
        assert "无法连接 GitHub" in r5["error"]

    system_info.clear_update_cache()

