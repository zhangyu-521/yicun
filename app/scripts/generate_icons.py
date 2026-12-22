from pathlib import Path
from PIL import Image, ImageDraw

SIZE = 512
BACKGROUND = "#24503F"
FOREGROUND = "#F5F6F1"
ACCENT = "#A8CE86"


def cubic(start, first, second, end, steps=32):
    points = []
    for index in range(steps + 1):
        t = index / steps
        u = 1 - t
        points.append((
            u**3 * start[0] + 3 * u**2 * t * first[0] + 3 * u * t**2 * second[0] + t**3 * end[0],
            u**3 * start[1] + 3 * u**2 * t * first[1] + 3 * u * t**2 * second[1] + t**3 * end[1],
        ))
    return points


image = Image.new("RGB", (SIZE, SIZE), BACKGROUND)
draw = ImageDraw.Draw(image)
draw.rounded_rectangle((18, 18, 494, 494), radius=116, fill=BACKGROUND)

right_leaf = cubic((252, 282), (258, 178), (330, 112), (400, 122))
right_leaf += cubic((400, 122), (398, 214), (340, 282), (252, 282))
draw.polygon(right_leaf, fill=FOREGROUND)

left_leaf = cubic((242, 334), (164, 330), (112, 268), (122, 202))
left_leaf += cubic((122, 202), (196, 202), (242, 256), (242, 334))
draw.polygon(left_leaf, fill=ACCENT)

stem = cubic((224, 386), (230, 302), (264, 224), (316, 166), steps=48)
draw.line(stem, fill=FOREGROUND, width=18, joint="curve")
draw.ellipse((210, 372, 238, 400), fill=FOREGROUND)

output = Path(__file__).resolve().parents[1] / "public" / "icons"
output.mkdir(parents=True, exist_ok=True)
image.save(output / "icon-512.png", optimize=True)
image.resize((192, 192), Image.Resampling.LANCZOS).save(output / "icon-192.png", optimize=True)
print(f"Generated icons in {output}")
