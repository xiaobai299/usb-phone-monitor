"""生成 Electron 桌面应用图标（assets/icon.png、icon.ico、tray-icon.png）。"""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw

DESKTOP_DIR = Path(__file__).resolve().parents[1]
ASSETS_DIR = DESKTOP_DIR / "assets"


def draw_icon(size: int = 512) -> Image.Image:
    """绘制深色科技感手机监控台矢量风格图标。"""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pad = int(size * 0.04)
    radius = int(size * 0.22)

    # 外底圆角方框（深海蓝背景 + 青色细描边）
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=radius,
        fill=(8, 15, 28, 255),
        outline=(34, 211, 238, 150),
        width=max(2, int(size * 0.022)),
    )

    # 内层光晕衬底
    glow_pad = int(size * 0.12)
    draw.rounded_rectangle(
        [glow_pad, glow_pad, size - glow_pad, size - glow_pad],
        radius=int(size * 0.16),
        fill=(12, 26, 46, 255),
    )

    # 居中手机外框
    pw = int(size * 0.44)
    ph = int(size * 0.68)
    px0 = (size - pw) // 2
    py0 = (size - ph) // 2
    px1 = px0 + pw
    py1 = py0 + ph
    draw.rounded_rectangle(
        [px0, py0, px1, py1],
        radius=int(size * 0.075),
        fill=(15, 23, 42, 255),
        outline=(34, 211, 238, 255),
        width=max(2, int(size * 0.032)),
    )

    # 手机听筒
    sp_w = int(pw * 0.34)
    sp_h = max(2, int(size * 0.018))
    sp_x0 = (size - sp_w) // 2
    sp_y0 = py0 + int(ph * 0.09)
    draw.rounded_rectangle(
        [sp_x0, sp_y0, sp_x0 + sp_w, sp_y0 + sp_h],
        radius=sp_h,
        fill=(148, 163, 184, 210),
    )

    # 屏幕脉冲波形（监控实时信号）
    mid_y = size // 2 + int(size * 0.01)
    sx = px0 + int(pw * 0.16)
    ex = px1 - int(pw * 0.16)
    span = ex - sx
    pts = [
        (sx, mid_y),
        (sx + int(span * 0.24), mid_y),
        (sx + int(span * 0.38), mid_y - int(ph * 0.11)),
        (sx + int(span * 0.56), mid_y + int(ph * 0.12)),
        (sx + int(span * 0.72), mid_y - int(ph * 0.05)),
        (sx + int(span * 0.84), mid_y),
        (ex, mid_y),
    ]
    draw.line(pts, fill=(52, 211, 153, 255), width=max(2, int(size * 0.034)), joint="curve")

    # 底部 Home 指示点
    dot_r = max(2, int(size * 0.024))
    dot_cy = py1 - int(ph * 0.10)
    draw.ellipse(
        [size // 2 - dot_r, dot_cy - dot_r, size // 2 + dot_r, dot_cy + dot_r],
        fill=(34, 211, 238, 230),
    )
    return img


def main() -> int:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    master = draw_icon(512)

    icon_256 = master.resize((256, 256), Image.Resampling.LANCZOS)
    icon_256.save(ASSETS_DIR / "icon.png", format="PNG")

    tray_32 = master.resize((32, 32), Image.Resampling.LANCZOS)
    tray_32.save(ASSETS_DIR / "tray-icon.png", format="PNG")

    master.save(
        ASSETS_DIR / "icon.ico",
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"Generated icons in {ASSETS_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
