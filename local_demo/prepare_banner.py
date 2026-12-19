"""Кадрирование готового фото Unsplash под баннер 16:9 (1200x675).

Источник: Kelly Sikkema, unsplash.com/photos/sggvubXCOQ0 (Unsplash License).
PIL используется только для ресайза, кадрирования и лёгкой тонировки.
"""
from PIL import Image, ImageEnhance

SRC = r"C:\Users\egord\Downloads\kelly-sikkema-sggvubXCOQ0-unsplash.jpg"
DST = r"C:\salon-booking-bot\assets\telegram-banner.png"

img = Image.open(SRC).convert("RGB")
w, h = img.size

# Кадр 16:9 полной ширины, окно смещено к флакону (центр ~ y=1800 в исходнике).
crop_h = int(w * 9 / 16)
bottle_cy = 1800
y0 = max(0, min(bottle_cy - crop_h // 2, h - crop_h))
img = img.crop((0, y0, w, y0 + crop_h))

# Лёгкий тёплый тон: чуть теплее и мягче, без перерисовки.
r, g, b = img.split()
r = r.point(lambda v: min(255, int(v * 1.04 + 4)))
b = b.point(lambda v: int(v * 0.97))
img = Image.merge("RGB", (r, g, b))
img = ImageEnhance.Color(img).enhance(1.05)

img = img.resize((1200, 675), Image.LANCZOS)
img.save(DST, "PNG", optimize=True)
print(DST, img.size)
