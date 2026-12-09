#!/usr/bin/env python3
"""Generate blitz-adblock logo/banner assets (PIL, no AI generation needed).

Outputs (relative to this file):
  logo.svg / logo.png            primary shield+bolt mark
  candidates/logo-2-hex-bolt.png alt hex-bolt mark
  candidates/banner-1.png        1280x640 banner (emblem + title text)
Supersampled 2x-4x then downscaled for smooth edges.
"""
import math, os
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "candidates")
os.makedirs(OUT, exist_ok=True)

# ---------- geometry helpers (512-space) ----------
def cubic(p0, p1, p2, p3, n=24):
    pts = []
    for i in range(n + 1):
        t = i / n
        x = (1-t)**3*p0[0] + 3*(1-t)**2*t*p1[0] + 3*(1-t)*t*t*p2[0] + t**3*p3[0]
        y = (1-t)**3*p0[1] + 3*(1-t)**2*t*p1[1] + 3*(1-t)*t*t*p2[1] + t**3*p3[1]
        pts.append((x, y))
    return pts

def shield_points():
    pts = []
    pts += cubic((84, 96), (170, 54), (342, 54), (428, 96))          # top arc
    pts += cubic((428, 96), (428, 190), (428, 250), (428, 254))       # right upper
    pts += cubic((428, 254), (424, 366), (352, 436), (256, 474))      # right curve to bottom
    pts += cubic((256, 474), (160, 436), (88, 366), (84, 254))        # left curve
    pts += cubic((84, 254), (84, 190), (84, 140), (84, 96))           # left upper
    return pts

BOLT = [(292, 92), (168, 286), (240, 286), (208, 420), (344, 220), (264, 220)]

def scale(pts, box, space=512):
    x0, y0, x1, y1 = box
    s = (x1 - x0) / space
    return [(x0 + x*s, y0 + y*s) for x, y in pts]

def lerp_color(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))

def vgradient(size, top, bottom):
    w, h = size
    img = Image.new("RGB", (1, h))
    for y in range(h):
        img.putpixel((0, y), lerp_color(top, bottom, y / max(h - 1, 1)))
    return img.resize((w, h))

def shield_bolt_layer(size, box, shield_top, shield_bot, bolt_col, bolt_end=None):
    """RGBA layer with shield+bolt drawn inside box."""
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    grad = vgradient((size, size), shield_top, shield_bot).convert("RGBA")
    mask = Image.new("L", (size, size), 0)
    md = ImageDraw.Draw(mask)
    md.polygon(scale(shield_points(), box), fill=255)
    layer.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(layer)
    # inner rim light
    d.line(scale(shield_points(), box) + [scale(shield_points(), box)[0]], fill=(255, 255, 255, 60), width=max(3, size // 160), joint="curve")
    bolt = scale(BOLT, box)
    if bolt_col is None:
        pass  # shield-only variant: no bolt drawn
    elif bolt_end:
        bgrad = vgradient((size, size), bolt_col, bolt_end).convert("RGBA")
        bmask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(bmask).polygon(bolt, fill=255)
        layer.paste(bgrad, (0, 0), bmask)
    else:
        d.polygon(bolt, fill=bolt_col + (255,))
    return layer

def compose_emblem(size, box, shield_top, shield_bot, bolt_col, bolt_end=None, glow=True):
    layer = shield_bolt_layer(size, box, shield_top, shield_bot, bolt_col, bolt_end)
    if not glow:
        return layer
    glow_layer = layer.filter(ImageFilter.GaussianBlur(size // 28))
    alpha = glow_layer.split()[3].point(lambda a: int(a * 0.55))
    glow_layer.putalpha(alpha)
    base = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    base.alpha_composite(glow_layer)
    base.alpha_composite(layer)
    return base

def hex_points(cx, cy, r):
    return [(cx + r * math.cos(math.radians(60 * i)), cy + r * math.sin(math.radians(60 * i))) for i in range(6)]

def hex_logo(size=1024):
    SS = 2
    S = size * SS
    img = Image.new("RGBA", (S, S), (7, 9, 18, 255))
    layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx = cy = S / 2
    r = S * 0.36
    pts = hex_points(cx, cy, r)
    wdt = S // 48
    cols = [(34, 211, 238), (167, 139, 250), (232, 121, 249)]
    for i in range(6):
        t = i / 5
        seg = cols[0] if t < 0.5 else cols[1]
        seg2 = cols[1] if t < 0.5 else cols[2]
        col = lerp_color(seg, seg2, (t % 0.5) * 2)
        d.line([pts[i], pts[(i + 1) % 6]], fill=col + (255,), width=wdt, joint="curve")
    bolt = scale(BOLT, (cx - r * 1.05, cy - r * 0.95, cx + r * 1.05, cy + r * 0.95))
    d.polygon(bolt, fill=(34, 211, 238, 255))
    glow = layer.filter(ImageFilter.GaussianBlur(S // 40))
    a = glow.split()[3].point(lambda v: int(v * 0.6))
    glow.putalpha(a)
    img.alpha_composite(glow)
    img.alpha_composite(layer)
    return img.resize((size, size), Image.LANCZOS)

def banner(w=2560, h=1280):
    img = Image.new("RGBA", (w, h))
    px = img.load()
    top, bot = (8, 11, 26), (42, 16, 82)
    for y in range(h):
        col = lerp_color(top, bot, y / h)
        for x in range(0, w, 16):
            for dx in range(16):
                if x + dx < w:
                    px[x + dx, y] = col + (255,)
    d = ImageDraw.Draw(img, "RGBA")
    # faint grid dots
    for gx in range(0, w, 96):
        for gy in range(0, h, 96):
            d.ellipse([gx - 3, gy - 3, gx + 3, gy + 3], fill=(255, 255, 255, 26))
    # diagonal accent line
    # emblem left
    es = int(h * 0.72)
    emblem = compose_emblem(es, (int(es*0.08), int(es*0.08), int(es*0.92), int(es*0.92)),
                             (124, 58, 237), (37, 99, 235), (255, 198, 26), (255, 159, 28))
    img.alpha_composite(emblem, (int(w * 0.045), (h - es) // 2))
    # text right
    tx = int(w * 0.40)
    try:
        fb = ImageFont.truetype(r"C:\Windows\Fonts\arialbd.ttf", int(h * 0.105))
        fs = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", int(h * 0.052))
        fp = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", int(h * 0.040))
    except OSError:
        fb = fs = fp = ImageFont.load_default()
    d.text((tx, h * 0.30), "BLITZ-ADBLOCK", font=fb, fill=(255, 255, 255, 255))
    d.text((tx, h * 0.475), "Block Blitz.gg in-app ads —", font=fs, fill=(203, 213, 225, 255))
    d.text((tx, h * 0.555), "scoped to Blitz only", font=fs, fill=(203, 213, 225, 255))
    pill = "PAC  ·  LOCAL PROXY  ·  INSTALLER"
    d.rounded_rectangle([tx, h * 0.68, tx + d.textlength(pill, font=fp) + 48, h * 0.68 + int(h * 0.075)], radius=28,
                        outline=(167, 139, 250, 200), width=3)
    d.text((tx + 24, h * 0.695), pill, font=fp, fill=(196, 181, 253, 255))
    return img.resize((1280, 640), Image.LANCZOS)

def blurred_blitz_bg(w, h):
    """Blitz.gg favicon bolt as a heavily blurred, darkened cover background.
    Source: assets/source/blitz-favicon.png (from blitz.gg; Blitz trademark)."""
    src_path = os.path.join(HERE, "source", "blitz-favicon.png")
    src = Image.open(src_path).convert("RGBA")
    scale = max(w / src.width, h / src.height)
    nw, nh = int(src.width * scale + 1), int(src.height * scale + 1)
    big = src.resize((nw, nh), Image.LANCZOS)
    x0, y0 = (nw - w) // 2, (nh - h) // 2
    bg = big.crop((x0, y0, x0 + w, y0 + h)).filter(ImageFilter.GaussianBlur(max(w, h) // 42))
    overlay = Image.new("RGBA", (w, h), (8, 11, 26, 168))
    bg.alpha_composite(overlay)
    return bg

def red_shield_emblem(size):
    return compose_emblem(size, (int(size*0.08), int(size*0.08), int(size*0.92), int(size*0.92)),
                          (193, 18, 31), (120, 0, 0), (255, 198, 26), (255, 159, 28))

def banner2(w=2560, h=1280):
    img = blurred_blitz_bg(w, h)
    d = ImageDraw.Draw(img, "RGBA")
    es = int(h * 0.66)
    img.alpha_composite(red_shield_emblem(es), (int(w * 0.055), (h - es) // 2))
    tx = int(w * 0.38)
    try:
        fb = ImageFont.truetype(r"C:\Windows\Fonts\arialbd.ttf", int(h * 0.105))
        fs = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", int(h * 0.052))
        fp = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", int(h * 0.040))
    except OSError:
        fb = fs = fp = ImageFont.load_default()
    d.text((tx, h * 0.30), "BLITZ-ADBLOCK", font=fb, fill=(255, 255, 255, 255))
    d.text((tx, h * 0.475), "Block Blitz.gg in-app ads —", font=fs, fill=(226, 232, 240, 255))
    d.text((tx, h * 0.555), "scoped to Blitz only", font=fs, fill=(226, 232, 240, 255))
    pill = "PAC  ·  LOCAL PROXY  ·  INSTALLER"
    d.rounded_rectangle([tx, h * 0.68, tx + d.textlength(pill, font=fp) + 48, h * 0.68 + int(h * 0.075)], radius=28,
                        outline=(255, 255, 255, 170), width=3)
    d.text((tx + 24, h * 0.695), pill, font=fp, fill=(255, 255, 255, 235))
    return img.resize((1280, 640), Image.LANCZOS)

def logo3(size=1024):
    img = blurred_blitz_bg(size, size)
    es = int(size * 0.84)
    img.alpha_composite(red_shield_emblem(es), ((size - es) // 2, (size - es) // 2))
    return img.convert("RGB")

def shield_only_emblem(size):
    layer = compose_emblem(size, (int(size*0.08), int(size*0.08), int(size*0.92), int(size*0.92)),
                          (193, 18, 31), (120, 0, 0), None, None)
    d = ImageDraw.Draw(layer)
    # black outer outline around the shield (~2px at final size)
    box = (int(size*0.08), int(size*0.08), int(size*0.92), int(size*0.92))
    pts = scale(shield_points(), box)
    d.line(pts + [pts[0]], fill=(0, 0, 0, 255), width=max(2, int(size * 0.004)), joint="curve")
    # "imNOTpayingUbro" on ONE line, shrunk to fit the shield width
    line = "imNOTpayingUbro"
    fs = int(size * 0.075)
    def font_at(px):
        try:
            return ImageFont.truetype(r"C:\Windows\Fonts\arialbd.ttf", px)
        except OSError:
            return ImageFont.load_default()
    font = font_at(fs)
    while fs > 8 and d.textlength(line, font=font) > size * 0.48:
        fs -= 2
        font = font_at(fs)
    w = d.textlength(line, font=font)
    x, y = size / 2 - w / 2, size * 0.40 - fs / 2
    d.text((x + 2, y + 2), line, font=font, fill=(0, 0, 0, 110))
    d.text((x, y), line, font=font, fill=(255, 255, 255, 255))
    # wilted rose (🥀) emoji under the text, centered in the shield
    apple_path = os.path.join(HERE, "source", "wilted-rose-apple.png")
    noto_path = os.path.join(HERE, "source", "wilted-rose-noto.png")
    emoji_path = apple_path if os.path.exists(apple_path) else noto_path
    esz = int(size * 0.17)
    if os.path.exists(emoji_path):
        emo = Image.open(emoji_path).convert("RGBA").resize((esz, esz), Image.LANCZOS)
        # soft black shadow directly behind the emoji (silhouette, slight offset)
        shadow = Image.new("RGBA", (esz, esz), (0, 0, 0, 255))
        shadow.putalpha(emo.split()[3].point(lambda a: 0 if a < 110 else min(230, int((a - 110) * 1.1))))
        shadow = shadow.filter(ImageFilter.GaussianBlur(max(3, esz // 16)))
        ex, ey = int(size / 2 - esz / 2), int(size * 0.47)
        layer.alpha_composite(shadow, (ex + max(3, esz // 24), ey + max(4, esz // 20)))
        layer.alpha_composite(emo, (ex, ey))
    else:
        try:
            efont = ImageFont.truetype(r"C:\Windows\Fonts\seguiemj.ttf", esz)
            bb = d.textbbox((0, 0), "\U0001F940", font=efont)
            ew, eh = bb[2] - bb[0], bb[3] - bb[1]
            d.text((size / 2 - ew / 2 - bb[0], size * 0.47 - bb[1]), "\U0001F940", font=efont, embedded_color=True)
        except Exception:
            pass
    return layer

def logo4(size=1024):
    img = blurred_blitz_bg(size, size)
    es = int(size * 0.84)
    img.alpha_composite(shield_only_emblem(es), ((size - es) // 2, (size - es) // 2))
    return img.convert("RGB")

def banner3(w=2560, h=1280):
    img = blurred_blitz_bg(w, h)
    d = ImageDraw.Draw(img, "RGBA")
    es = int(h * 0.66)
    img.alpha_composite(shield_only_emblem(es), (int(w * 0.055), (h - es) // 2))
    tx = int(w * 0.38)
    try:
        fb = ImageFont.truetype(r"C:\Windows\Fonts\arialbd.ttf", int(h * 0.105))
        fs = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", int(h * 0.052))
        fp = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", int(h * 0.040))
    except OSError:
        fb = fs = fp = ImageFont.load_default()
    d.text((tx, h * 0.30), "BLITZ-ADBLOCK", font=fb, fill=(255, 255, 255, 255))
    d.text((tx, h * 0.475), "Block Blitz.gg in-app ads —", font=fs, fill=(226, 232, 240, 255))
    d.text((tx, h * 0.555), "scoped to Blitz only", font=fs, fill=(226, 232, 240, 255))
    pill = "PAC  ·  LOCAL PROXY  ·  INSTALLER"
    d.rounded_rectangle([tx, h * 0.68, tx + d.textlength(pill, font=fp) + 48, h * 0.68 + int(h * 0.075)], radius=28,
                        outline=(255, 255, 255, 170), width=3)
    d.text((tx + 24, h * 0.695), pill, font=fp, fill=(255, 255, 255, 235))
    return img.resize((1280, 640), Image.LANCZOS)

def main():
    S = 2048
    box = (int(S*0.07), int(S*0.07), int(S*0.93), int(S*0.93))
    bg = Image.new("RGBA", (S, S), (8, 11, 26, 255))
    emb = compose_emblem(S, box, (124, 58, 237), (37, 99, 235), (255, 198, 26), (255, 159, 28))
    bg.alpha_composite(emb)
    bg.convert("RGB").resize((1024, 1024), Image.LANCZOS).save(os.path.join(HERE, "logo.png"))
    bg.convert("RGB").resize((1024, 1024), Image.LANCZOS).save(os.path.join(OUT, "logo-1-bolt-shield.png"))
    hex_logo(1024).convert("RGB").save(os.path.join(OUT, "logo-2-hex-bolt.png"))
    banner().convert("RGB").save(os.path.join(OUT, "banner-1.png"))
    if os.path.exists(os.path.join(HERE, "source", "blitz-favicon.png")):
        banner2().convert("RGB").save(os.path.join(OUT, "banner-2-blurred-blitz.png"))
        logo3(1024).save(os.path.join(OUT, "logo-3-blurred-blitz.png"))
        logo4(1024).save(os.path.join(OUT, "logo-4-shield-only.png"))
        banner3().convert("RGB").save(os.path.join(OUT, "banner-3-shield-only.png"))
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
  <defs>
    <linearGradient id="shield" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#7C3AED"/><stop offset="1" stop-color="#2563EB"/>
    </linearGradient>
    <linearGradient id="bolt" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#FFC61A"/><stop offset="1" stop-color="#FF9F1C"/>
    </linearGradient>
  </defs>
  <rect width="512" height="512" rx="96" fill="#080B1A"/>
  <path d="M84 96 C170 54 342 54 428 96 L428 254 C424 366 352 436 256 474 C160 436 88 366 84 254 Z" fill="url(#shield)"/>
  <polygon points="292,92 168,286 240,286 208,420 344,220 264,220" fill="url(#bolt)"/>
</svg>'''
    open(os.path.join(HERE, "logo.svg"), "w", encoding="utf-8").write(svg)
    print("written: logo.svg logo.png candidates/logo-1-bolt-shield.png candidates/logo-2-hex-bolt.png candidates/banner-1.png")

if __name__ == "__main__":
    main()
