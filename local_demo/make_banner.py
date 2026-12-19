"""Генератор баннера панели мастера: assets/telegram-banner.png.

Локальный инструмент, в проде не используется — бот отправляет готовый PNG.
Стиль: тёплый blush/beige/nude, предметная nail-care фотокомпозиция
(флакон лака, лепестки, мягкий естественный свет, боке), без текста,
геометок, мишеней, рук и мультяшных элементов.
"""

import math
import random

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

W, H = 1200, 675
SS = 2  # суперсемплинг для гладких краёв
OUT = Path(__file__).resolve().parent.parent / "assets" / "telegram-banner.png"

WALL_TOP = (236, 222, 210)
WALL_BOTTOM = (226, 199, 188)
TABLE = (222, 196, 184)
TABLE_DARK = (206, 178, 166)
GLASS = (196, 128, 124)
GLASS_DARK = (158, 96, 96)
GLASS_LIGHT = (228, 176, 168)
CAP = (46, 40, 38)
GOLD = (198, 163, 116)
PETAL = (232, 196, 186)
PETAL_DARK = (214, 168, 158)
PETAL_LIGHT = (244, 222, 212)
CREAM = (250, 244, 238)


def lerp(a, b, t):
    return tuple(int(x + (y - x) * t) for x, y in zip(a, b))


def vgrad(size, top, bottom):
    img = Image.new("RGB", size)
    draw = ImageDraw.Draw(img)
    for y in range(size[1]):
        draw.line([(0, y), (size[0], y)], fill=lerp(top, bottom, y / max(1, size[1] - 1)))
    return img


def bottle(scale=1.0):
    """Флакон лака на прозрачном слое: стекло, крышка, блики."""
    s = scale * SS
    w, h = int(300 * s), int(560 * s)
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    cap_w, cap_h = 104 * s, 170 * s
    neck_w, neck_h = 56 * s, 40 * s
    body_w, body_h = 232 * s, 300 * s
    cx = w // 2
    cap_top = 30 * s
    neck_top = cap_top + cap_h - 6 * s
    body_top = neck_top + neck_h - 4 * s

    # крышка — матовый графит с мягким вертикальным светом
    for i in range(int(cap_w)):
        t = i / cap_w
        shade = lerp((72, 62, 58), CAP, min(1.0, abs(t - 0.32) * 2.2))
        d.line([(cx - cap_w / 2 + i, cap_top), (cx - cap_w / 2 + i, cap_top + cap_h)], fill=shade)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [cx - cap_w / 2, cap_top, cx + cap_w / 2, cap_top + cap_h], radius=16 * s, fill=255)
    cap_img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    cap_img.paste(layer.crop(), (0, 0), mask)
    layer = cap_img
    d = ImageDraw.Draw(layer)

    # горлышко
    d.rounded_rectangle([cx - neck_w / 2, neck_top, cx + neck_w / 2, neck_top + neck_h + 8 * s],
                        radius=8 * s, fill=GLASS_DARK)

    # корпус — стекло с горизонтальным светом (свет слева)
    body = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    bd = ImageDraw.Draw(body)
    for i in range(int(body_w)):
        t = i / body_w
        if t < 0.30:
            color = lerp(GLASS_LIGHT, GLASS, t / 0.30)
        else:
            color = lerp(GLASS, GLASS_DARK, (t - 0.30) / 0.70)
        bd.line([(cx - body_w / 2 + i, body_top), (cx - body_w / 2 + i, body_top + body_h)],
                fill=color)
    bmask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(bmask).rounded_rectangle(
        [cx - body_w / 2, body_top, cx + body_w / 2, body_top + body_h], radius=34 * s, fill=255)
    body.putalpha(bmask)
    layer.alpha_composite(body)
    d = ImageDraw.Draw(layer)

    # лак внутри — более глубокий тон внизу
    lacquer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ld = ImageDraw.Draw(lacquer)
    for j in range(int(body_h * 0.86)):
        t = j / (body_h * 0.86)
        ld.line([(cx - body_w / 2 + 12 * s, body_top + body_h * 0.10 + j),
                 (cx + body_w / 2 - 12 * s, body_top + body_h * 0.10 + j)],
                fill=lerp(GLASS, (146, 84, 86), t))
    lmask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(lmask).rounded_rectangle(
        [cx - body_w / 2 + 12 * s, body_top + body_h * 0.10,
         cx + body_w / 2 - 12 * s, body_top + body_h - 10 * s], radius=24 * s, fill=110)
    lacquer.putalpha(lmask)
    layer.alpha_composite(lacquer)

    # главный блик — мягкая светлая полоса слева
    hl = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(hl).rounded_rectangle(
        [cx - body_w / 2 + 22 * s, body_top + 26 * s,
         cx - body_w / 2 + 48 * s, body_top + body_h - 40 * s],
        radius=13 * s, fill=(255, 252, 248, 150))
    layer.alpha_composite(hl.filter(ImageFilter.GaussianBlur(6 * s)))

    # кромочный свет справа
    rim = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(rim).rounded_rectangle(
        [cx + body_w / 2 - 22 * s, body_top + 20 * s,
         cx + body_w / 2 - 10 * s, body_top + body_h - 24 * s],
        radius=6 * s, fill=(255, 240, 230, 70))
    layer.alpha_composite(rim.filter(ImageFilter.GaussianBlur(3 * s)))

    return layer


def petal(size, angle, tone):
    """Лепесток: мягкий овал с градиентом и подкрученным краем."""
    s = size * SS
    layer = Image.new("RGBA", (int(2.2 * s), int(1.6 * s)), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    w, h = layer.size
    for j in range(h):
        t = j / h
        d.line([(0, j), (w, j)], fill=lerp(tone, PETAL_LIGHT, t))
    mask = Image.new("L", (w, h), 0)
    md = ImageDraw.Draw(mask)
    md.ellipse([w * 0.08, h * 0.10, w * 0.92, h * 0.94], fill=255)
    md.ellipse([w * 0.62, -h * 0.12, w * 1.02, h * 0.30], fill=0)  # лёгкая выемка края
    layer.putalpha(mask)
    layer = layer.rotate(angle, expand=True, resample=Image.BICUBIC)
    return layer


def soft_shadow(width, height, alpha=70):
    sh = Image.new("RGBA", (int(width), int(height)), (0, 0, 0, 0))
    ImageDraw.Draw(sh).ellipse([width * 0.08, 0, width * 0.92, height],
                               fill=(110, 74, 68, alpha))
    return sh.filter(ImageFilter.GaussianBlur(max(4, height / 1.5)))


def main() -> None:
    random.seed(7)
    w, h = W * SS, H * SS

    # фон: стена + стол с мягким горизонтом
    img = vgrad((w, h), WALL_TOP, WALL_BOTTOM).convert("RGBA")
    horizon = int(h * 0.66)
    table = vgrad((w, h - horizon), TABLE, TABLE_DARK).convert("RGBA")
    table = table.filter(ImageFilter.GaussianBlur(2 * SS))
    img.alpha_composite(table, (0, horizon))

    # естественный свет: тёплое световое пятно слева вверху
    light = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(light).ellipse([-w * 0.25, -h * 0.45, w * 0.55, h * 0.55],
                                  fill=(255, 246, 236, 110))
    img.alpha_composite(light.filter(ImageFilter.GaussianBlur(120 * SS)))

    # боке на стене
    bokeh = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    bd = ImageDraw.Draw(bokeh)
    for _ in range(9):
        bx = random.uniform(w * 0.45, w * 1.02)
        by = random.uniform(-h * 0.05, h * 0.55)
        r = random.uniform(26, 90) * SS
        tone = random.choice([(*PETAL_LIGHT, 60), (*CREAM, 55), (*GOLD, 38), (*PETAL, 50)])
        bd.ellipse([bx - r, by - r, bx + r, by + r], fill=tone)
    img.alpha_composite(bokeh.filter(ImageFilter.GaussianBlur(18 * SS)))

    # флакон с отражением и контактной тенью
    main_bottle = bottle()
    bx, by = int(w * 0.24), int(h * 0.075)
    bw = main_bottle.width
    floor_y = by + int(main_bottle.height * 0.965)

    refl = main_bottle.transpose(Image.FLIP_TOP_BOTTOM).crop(
        (0, 0, bw, int(main_bottle.height * 0.35)))
    refl = refl.filter(ImageFilter.GaussianBlur(3 * SS))
    alpha = refl.getchannel("A").point(lambda a: int(a * 0.22))
    refl.putalpha(alpha)
    img.alpha_composite(refl, (bx, floor_y))

    shadow = soft_shadow(bw * 1.05, 22 * SS, 80)
    img.alpha_composite(shadow, (bx - int(bw * 0.025), floor_y - 6 * SS))
    img.alpha_composite(main_bottle, (bx, by))

    # второй маленький флакон глубже в кадре (расфокус)
    small = bottle(0.55).filter(ImageFilter.GaussianBlur(2.4 * SS))
    sx, sy = int(w * 0.60), int(h * 0.33)
    sshadow = soft_shadow(small.width * 1.0, 14 * SS, 55)
    img.alpha_composite(sshadow, (sx, sy + small.height - 8 * SS))
    img.alpha_composite(small, (sx, sy))

    # лепестки на столе
    petals = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    spots = [
        (0.48, 0.86, 64, -24, PETAL), (0.55, 0.92, 46, 40, PETAL_DARK),
        (0.68, 0.84, 58, 12, PETAL), (0.80, 0.90, 50, -50, PETAL_DARK),
        (0.90, 0.80, 62, 30, PETAL), (0.40, 0.94, 40, 70, PETAL_LIGHT),
    ]
    for fx, fy, size, angle, tone in spots:
        p = petal(size, angle, tone)
        ps = soft_shadow(p.width * 0.7, 8 * SS, 50)
        petals.alpha_composite(ps, (int(w * fx + p.width * 0.15), int(h * fy + p.height * 0.55)))
        petals.alpha_composite(p, (int(w * fx), int(h * fy)))
    img.alpha_composite(petals.filter(ImageFilter.GaussianBlur(1.2 * SS)))

    # лёгкое зерно и виньетка — «фотографичность»
    img = img.resize((W, H), Image.LANCZOS)
    noise = Image.effect_noise((W, H), 6).convert("L")
    grain = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    grain.putalpha(noise.point(lambda a: int(abs(a - 128) * 0.10)))
    img.alpha_composite(grain)

    vignette = Image.new("L", (W, H), 0)
    vd = ImageDraw.Draw(vignette)
    for i in range(60):
        alpha = int(34 * (i / 60) ** 2)
        vd.rounded_rectangle([i * 4, i * 3, W - i * 4, H - i * 3], radius=40,
                             outline=alpha, width=5)
    dark = Image.new("RGBA", (W, H), (60, 38, 34, 255))
    dark.putalpha(vignette.filter(ImageFilter.GaussianBlur(30)))
    img.alpha_composite(dark)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(OUT, "PNG", optimize=True)
    print(f"{OUT} · {OUT.stat().st_size // 1024} КБ")


if __name__ == "__main__":
    main()
