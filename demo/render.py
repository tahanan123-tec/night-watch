"""Record demo/demo.sh in a pty, emulate the terminal with pyte, draw frames with
PIL and encode an MP4 with ffmpeg. Also saves a 3:2 PNG screenshot at the end of
every scene.

Run: PYTHONPATH=~/.local/share/hackathon-tools/pylib .venv/bin/python demo/render.py
"""
import os
import pty
import select
import subprocess
import sys
import time

import pyte
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "demo", "out")
COLS, ROWS, FPS = 110, 40, 10
W, H = 1500, 1000
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
FONT_B = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"
BG = (13, 17, 23)
FG = (220, 225, 230)
PALETTE = {"black": (90, 90, 90), "red": (255, 110, 110), "green": (120, 220, 120),
           "yellow": (240, 200, 90), "blue": (110, 160, 255), "magenta": (220, 130, 255),
           "cyan": (100, 210, 230), "white": (235, 235, 235), "default": FG}


def record():
    screen = pyte.Screen(COLS, ROWS)
    stream = pyte.ByteStream(screen)
    pid, fd = pty.fork()
    if pid == 0:
        os.environ.update(TERM="xterm", COLUMNS=str(COLS), LINES=str(ROWS))
        os.execvp("bash", ["bash", os.path.join(ROOT, "demo", "demo.sh")])
    import fcntl, struct, termios  # noqa: E401
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))
    snaps = []
    start = time.monotonic()
    next_t = start
    alive = True
    while alive:
        timeout = max(0, next_t - time.monotonic())
        r, _, _ = select.select([fd], [], [], timeout)
        if r:
            try:
                data = os.read(fd, 65536)
                if not data:
                    alive = False
                stream.feed(data)
            except OSError:
                alive = False
        if time.monotonic() >= next_t:
            grid = tuple(
                tuple((ch.data, ch.fg, ch.bold) for ch in (screen.buffer[y][x] for x in range(COLS)))
                for y in range(ROWS))
            snaps.append(grid)
            next_t += 1.0 / FPS
    os.waitpid(pid, 0)
    return snaps


def draw(grid, font, font_b, cw, lh, x0, y0):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, 34], fill=(30, 36, 46))
    for i, col in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        d.ellipse([16 + i * 24, 10, 30 + i * 24, 24], fill=col)
    d.text((W // 2 - 120, 8), "night-watch - bash", font=font, fill=(160, 170, 180))
    for y, row in enumerate(grid):
        for x, (ch, fg, bold) in enumerate(row):
            if ch.strip():
                color = PALETTE.get(fg, FG)
                d.text((x0 + x * cw, y0 + y * lh), ch, font=font_b if bold else font, fill=color)
    return img


def main():
    os.makedirs(OUT, exist_ok=True)
    print("recording...", file=sys.stderr)
    snaps = record()
    print(f"{len(snaps)} frames ({len(snaps) / FPS:.0f}s)", file=sys.stderr)
    font = ImageFont.truetype(FONT, 20)
    font_b = ImageFont.truetype(FONT_B, 20)
    cw = font.getlength("M")
    lh = 23
    x0 = int((W - cw * COLS) / 2)
    y0 = 50
    mp4 = os.path.join(OUT, "night_watch_demo.mp4")
    ff = subprocess.Popen(
        [os.path.expanduser("~/.local/bin/ffmpeg"), "-y", "-loglevel", "error", "-f", "rawvideo",
         "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", "-movflags", "+faststart", mp4],
        stdin=subprocess.PIPE)
    cache = {}
    shots = 0

    def filled(g):
        return sum(1 for row in g for c in row if c[0].strip())

    for i, g in enumerate(snaps):
        if g not in cache:
            cache.clear()
            cache[g] = draw(g, font, font_b, cw, lh, x0, y0)
        img = cache[g]
        ff.stdin.write(img.tobytes())
        nxt = snaps[i + 1] if i + 1 < len(snaps) else None
        if filled(g) > 150 and (nxt is None or filled(nxt) < filled(g) * 0.3):
            shots += 1
            img.save(os.path.join(OUT, f"screenshot_{shots:02d}.png"))
    ff.stdin.close()
    ff.wait()
    print(f"wrote {mp4} and {shots} screenshots", file=sys.stderr)


if __name__ == "__main__":
    main()
