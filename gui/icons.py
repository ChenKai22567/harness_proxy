"""Shared, scale-independent line icons for launcher navigation and window headings."""
import customtkinter as ctk
from math import ceil, sqrt
from PIL import Image, ImageChops, ImageDraw
from core.config_manager import get_resource_path

from gui.theme import COLOR_ACCENT, COLOR_ACCENT_SOFT


def application_icon(app_id):
    with Image.open(get_resource_path("assets", f"{app_id}.png")) as source:
        image = source.convert("RGBA")
    # Antigravity ships on a white tile. Its coloured mark, and the ink of
    # Codex's monochrome mark, are the two shapes the eye actually compares.
    ink = image.getchannel("A")
    if app_id == "antigravity":
        ink = ImageChops.multiply(ink, image.convert("HSV").getchannel("S"))
    left, top, right, bottom = ink.point(lambda value: 255 if value > 20 else 0).getbbox()
    # Equal visible bounding-box area (32 x 32 logical pixels), same optical
    # centre and the original aspect ratio. The square canvas is 36 x 36.
    side = ceil(sqrt((right - left) * (bottom - top)) * 36 / 32)
    x, y = (left + right - side) // 2, (top + bottom - side) // 2
    framed = image.crop((x, y, x + side, y + side))
    return ctk.CTkImage(light_image=framed, dark_image=framed, size=(36, 36))


def glyph(name, size=32, color=COLOR_ACCENT, background=COLOR_ACCENT_SOFT):
    scale = 4
    edge = 32 * scale
    image = Image.new("RGBA", (edge, edge))
    draw = ImageDraw.Draw(image)
    if background:
        draw.rounded_rectangle((0, 0, edge - 1, edge - 1), radius=7 * scale, fill=background)
    def line(points):
        coords = [(round(x * scale), round(y * scale)) for x, y in points]
        draw.line(coords, fill=color, width=round(1.65 * scale), joint="curve")
    def circle(x, y, r):
        box = [(round((x-r)*scale), round((y-r)*scale)), (round((x+r)*scale), round((y+r)*scale))]
        draw.ellipse(box, fill=background or (0, 0, 0, 0), outline=color, width=round(1.65*scale))
    if name == "network":
        line([(9,16),(21,9)]); line([(9,16),(21,23)])
        for x,y in ((9,16),(22,9),(22,23)):
            circle(x,y,2.6)
    elif name == "settings":
        for y,x in ((10,13),(16,20),(22,11)):
            line([(7,y),(25,y)]); circle(x,y,2.2)
    elif name == "layers":
        line([(6,12),(16,7),(26,12),(16,17),(6,12)])
        for y in (17,22):
            line([(7,y),(16,y+4.5),(25,y)])
    elif name == "pulse":
        line([(5,17),(10,17),(13,10),(17,23),(20,14),(22,17),(27,17)])
    elif name == "notice":
        circle(16,16,9); line([(16,14.5),(16,21)]); circle(16,11,0.7)
    return ctk.CTkImage(light_image=image, dark_image=image, size=(size, size))
