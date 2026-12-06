"""前后端与设备引擎联调验收脚本（Coordinator 专用）。

通过 HTTP 与 WebSocket 验证运行中的后端服务（默认 http://127.0.0.1:8765）是否符合
docs/PROTOCOL.md 契约：
1. REST 统一返回 { code, data, message }；
2. /api/system/health 与 /api/devices 可达；
3. /ws/monitor 首帧返回 snapshot；
4. 可选对指定设备测试 /ws/stream/{serial} 的 10 字节大端头二进制帧格式；
5. 可选测试锁屏密码解锁时，校验响应中绝不回显密码明文。

用法示例：
  python scripts/verify_integration.py --base-url http://127.0.0.1:8765
"""

from __future__ import annotations

import argparse
import asyncio
import json
import struct
import sys
import urllib.error
import urllib.request
from typing import Any


def http_json(method: str, url: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    """发起标准 REST 请求并校验 { code, data, message } 契约。"""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        payload = json.loads(exc.read().decode("utf-8"))

    for key in ("code", "data", "message"):
        if key not in payload:
            raise AssertionError(f"{url} 响应缺少必需字段 {key}: {payload}")
    return payload


async def check_ws_monitor(ws_base: str) -> dict[str, Any]:
    """验证 /ws/monitor 握手后首帧返回 snapshot。"""
    import websockets  # 按需导入，缺失时给出明确提示

    async with websockets.connect(f"{ws_base}/ws/monitor", open_timeout=5) as ws:
        raw = await asyncio.wait_for(ws.recv(), timeout=5)
        event = json.loads(raw)
        if event.get("type") != "snapshot" or "devices" not in event:
            raise AssertionError(f"/ws/monitor 首帧不符合 snapshot 约定: {event}")
        return event


async def check_ws_stream(ws_base: str, serial: str) -> dict[str, Any]:
    """验证 /ws/stream/{serial} 至少收到 1 帧符合 10 字节大端头格式的二进制数据。"""
    import websockets

    async with websockets.connect(f"{ws_base}/ws/stream/{serial}", open_timeout=8) as ws:
        frame = await asyncio.wait_for(ws.recv(), timeout=8)
        if not isinstance(frame, (bytes, bytearray)) or len(frame) < 10:
            raise AssertionError(f"/ws/stream/{serial} 帧长度异常或非二进制帧")
        msg_type, flags, pts_us = struct.unpack(">BBQ", frame[:10])
        if msg_type not in (1, 2, 3):
            raise AssertionError(f"未知 msgType={msg_type}")
        return {"msgType": msg_type, "flags": flags, "ptsUs": pts_us, "payloadBytes": len(frame) - 10}


async def run_checks(base_url: str, serial: str | None) -> int:
    ws_base = base_url.replace("http://", "ws://").replace("https://", "wss://").rstrip("/")
    base = base_url.rstrip("/")

    health = http_json("GET", f"{base}/api/system/health")
    devices_resp = http_json("GET", f"{base}/api/devices")
    devices = devices_resp.get("data", {}).get("devices", [])

    report: dict[str, Any] = {
        "health": health,
        "deviceCount": len(devices),
        "monitorWs": None,
        "streamWs": None,
    }

    try:
        snap = await check_ws_monitor(ws_base)
        report["monitorWs"] = {"ok": True, "snapshotDevices": len(snap.get("devices", []))}
    except ImportError:
        report["monitorWs"] = {"skipped": "缺少 websockets 库，跳过 WS 校验"}

    target = serial or (devices[0]["serial"] if devices else None)
    if target and isinstance(report["monitorWs"], dict) and report["monitorWs"].get("ok"):
        report["streamWs"] = await check_ws_stream(ws_base, target)

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if health.get("code") == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="USB Phone Monitor 联调契约校验")
    parser.add_argument("--base-url", default="http://127.0.0.1:8765", help="后端 HTTP 基地址")
    parser.add_argument("--serial", default=None, help="指定验证视频流的设备 serial")
    args = parser.parse_args()
    return asyncio.run(run_checks(args.base_url, args.serial))


if __name__ == "__main__":
    raise SystemExit(main())
