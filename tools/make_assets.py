"""Regenerate the README images in assets/.

  python tools/make_assets.py            hero.svg, line.svg and demo.gif
  python tools/make_assets.py --no-gif   SVGs only

line.svg is drawn from the built-in topology and the main_cut_p3 scenario, using the same code
that decides what is "downstream" of a fault. demo.gif is rendered from the real output of the
commands it shows. The GIF needs Pillow (pip install -r tools/requirements.txt) and the package
installed (pip install -e .). architecture.svg, ladder.svg, divider.svg and footer.svg are static.
"""

import argparse
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
sys.path.insert(0, str(ROOT / "src"))

from pole2page.faults import classify, downstream  # noqa: E402
from pole2page.sim import MAIN_CUT_P3, build_payload  # noqa: E402
from pole2page.telemetry import parse_telemetry  # noqa: E402
from pole2page.topology import load_topology  # noqa: E402

MONO = "Consolas, 'SFMono-Regular', Menlo, 'DejaVu Sans Mono', monospace"
SANS = "'Segoe UI', Ubuntu, 'Helvetica Neue', Arial, sans-serif"
GRADIENT = """
    <linearGradient id="flow" gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="700" y2="0" spreadMethod="reflect">
      <stop offset="0" stop-color="#a78bfa"/>
      <stop offset="0.5" stop-color="#22d3ee"/>
      <stop offset="1" stop-color="#ff9900"/>
      <animateTransform attributeName="gradientTransform" type="translate" from="0 0" to="1400 0" dur="9s" repeatCount="indefinite"/>
    </linearGradient>"""


def _pole(x: float, ground: float, height: float, label: str, *, live: bool, sensor: bool = False) -> str:
    top = ground - height
    color = "#8b949e" if live else "#484f58"
    out = [f'<line x1="{x}" y1="{ground}" x2="{x}" y2="{top}" stroke="{color}" stroke-width="5" stroke-linecap="round"/>',
           f'<line x1="{x - 14}" y1="{top + 8}" x2="{x + 14}" y2="{top + 8}" stroke="{color}" stroke-width="4" stroke-linecap="round"/>',
           f'<circle cx="{x}" cy="{top + 8}" r="4" fill="{"#22d3ee" if live else "#484f58"}"/>',
           f'<text x="{x}" y="{ground + 20}" text-anchor="middle" font-family="{MONO}" font-size="13" font-weight="700" '
           f'fill="{"#e6edf3" if live else "#6e7681"}">{label}</text>']
    if sensor:
        out.append(f'<rect x="{x - 9}" y="{top + 30}" width="18" height="14" rx="3" fill="#0d1117" stroke="#22d3ee" stroke-width="1.6"/>'
                   f'<circle cx="{x}" cy="{top + 37}" r="2.4" fill="#22d3ee"><animate attributeName="opacity" values="1;0.2;1" dur="1.2s" repeatCount="indefinite"/></circle>')
    return "".join(out)


def _wire(x1: float, x2: float, y: float, *, live: bool, dash: bool = True) -> str:
    sag = 12
    d = f"M{x1} {y}Q{(x1 + x2) / 2} {y + sag} {x2} {y}"
    if live:
        return (f'<path d="{d}" fill="none" stroke="#22d3ee" stroke-width="2.6" stroke-linecap="round" stroke-opacity="0.35"/>'
                f'<path d="{d}" fill="none" stroke="url(#flow)" stroke-width="2.6" stroke-linecap="round" stroke-dasharray="10 8">'
                f'<animate attributeName="stroke-dashoffset" from="0" to="-36" dur="1.4s" repeatCount="indefinite"/></path>')
    return f'<path d="{d}" fill="none" stroke="#484f58" stroke-width="2.4" stroke-linecap="round" stroke-dasharray="3 7"/>'


def hero_svg() -> str:
    xs = [70, 205, 340, 475, 610]
    ground, h, wire_y = 372, 112, 372 - 112 + 8
    poles = "".join(_pole(x, ground, h, f"P{i + 1}", live=i < 2, sensor=i == 0) for i, x in enumerate(xs[:2]))
    poles += "".join(_pole(x, ground, h, f"P{i + 3}", live=False) for i, x in enumerate(xs[2:]))
    wires = _wire(xs[0], xs[1], wire_y, live=True)
    cut_x = xs[2]
    wires += f'<path d="M{xs[1]} {wire_y}Q{(xs[1] + cut_x) / 2 - 20} {wire_y + 14} {cut_x - 26} {wire_y + 30}" fill="none" stroke="#22d3ee" stroke-width="2.6" stroke-linecap="round"/>'
    wires += f'<path d="M{cut_x + 26} {wire_y + 30}Q{cut_x + 70} {wire_y + 24} {xs[3]} {wire_y}" fill="none" stroke="#484f58" stroke-width="2.4" stroke-linecap="round" stroke-dasharray="3 7"/>'
    wires += _wire(xs[3], xs[4], wire_y, live=False)
    spark = (f'<g transform="translate({cut_x} {wire_y + 30})"><g stroke="#ffb347" stroke-width="2.2" stroke-linecap="round">'
             f'<path d="M-14 -6L-4 0M14 -8L5 -1M0 -16L0 -7M-10 10L-3 4M11 10L4 4"/>'
             f'<animate attributeName="opacity" values="1;0.1;1;0.6;1" dur="1.1s" repeatCount="indefinite"/></g>'
             f'<circle r="5" fill="#ff9900"><animate attributeName="r" values="3;7;3" dur="1.1s" repeatCount="indefinite"/></circle></g>')
    flag = (f'<g transform="translate({cut_x + 95} {wire_y + 66})"><rect x="-58" y="-14" width="116" height="28" rx="14" fill="#3d1418" stroke="#f85149"/>'
            f'<text x="0" y="5" text-anchor="middle" font-family="{SANS}" font-size="13" font-weight="700" fill="#ff7b72">main line cut</text></g>')
    branch = (f'<path d="M{xs[3]} {wire_y}Q{xs[3] + 40} {wire_y + 40} {xs[3] + 105} {wire_y + 78}" fill="none" stroke="#484f58" stroke-width="2.2" stroke-dasharray="3 7"/>'
              f'<text x="{xs[3] + 112}" y="{wire_y + 92}" font-family="{MONO}" font-size="12" font-weight="700" fill="#6e7681">B1</text>')

    cloud = """
    <g transform="translate(712 282)">
      <rect x="0" y="0" width="150" height="92" rx="16" fill="#161b22" stroke="#30363d"/>
      <rect x="14" y="14" width="30" height="30" rx="7" fill="#8c4fff"/><path d="M29 20l-7 12h6l-3 9 9-13h-6z" fill="#fff"/>
      <rect x="60" y="14" width="30" height="30" rx="7" fill="#ed7100"/><text x="75" y="37" text-anchor="middle" font-family="Arial" font-size="20" font-weight="800" fill="#fff">λ</text>
      <rect x="106" y="14" width="30" height="30" rx="7" fill="#e7157b"/><path d="M114 29h14m-7-7v14" stroke="#fff" stroke-width="2.4" stroke-linecap="round"/>
      <text x="75" y="66" text-anchor="middle" font-family="SANS_" font-size="12.5" font-weight="700" fill="#e6edf3">IoT Core · Lambda · SNS</text>
      <text x="75" y="82" text-anchor="middle" font-family="SANS_" font-size="11" fill="#8b949e">rules first, model second</text>
    </g>""".replace("SANS_", SANS.replace("'", ""))
    phone = f"""
    <g transform="translate(910 250)">
      <rect x="0" y="0" width="270" height="124" rx="18" fill="#0d1117" stroke="#30363d" stroke-width="1.5"/>
      <rect x="14" y="14" width="242" height="34" rx="10" fill="#3d1418" stroke="#f85149" stroke-opacity="0.8"/>
      <circle cx="30" cy="31" r="6" fill="#f85149"><animate attributeName="r" values="5;8;5" dur="1.4s" repeatCount="indefinite"/></circle>
      <text x="46" y="36" font-family="{SANS}" font-size="12" font-weight="700" fill="#ff7b72">[CRITICAL] F1: main line cut at P3</text>
      <text x="16" y="70" font-family="{MONO}" font-size="11.5" fill="#c9d1d9">Likely without supply: P4, P5, B1.</text>
      <text x="16" y="88" font-family="{MONO}" font-size="11.5" fill="#c9d1d9">Actions: dispatch_crew P3</text>
      <text x="16" y="110" font-family="{MONO}" font-size="10.5" fill="#ffb347">SAFETY: treat every conductor as live</text>
    </g>"""
    path_a = f"M{cut_x} {wire_y + 30}C{cut_x + 120} {wire_y - 52} 640 {wire_y - 52} 712 300"
    path_b = "M862 328C880 328 890 316 910 316"
    packets = (f'<circle r="5" fill="#22d3ee"><animateMotion dur="2.6s" repeatCount="indefinite" path="{path_a}"/></circle>'
               f'<circle r="5" fill="#a78bfa"><animateMotion dur="2.6s" begin="1.3s" repeatCount="indefinite" path="{path_a}"/></circle>'
               f'<circle r="5" fill="#ff9900"><animateMotion dur="1.2s" repeatCount="indefinite" path="{path_b}"/></circle>')
    trace = (f'<path d="{path_a}" fill="none" stroke="#30363d" stroke-width="1.6" stroke-dasharray="4 6"/>'
             f'<path d="{path_b}" fill="none" stroke="#30363d" stroke-width="1.6" stroke-dasharray="4 6"/>')

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="420" viewBox="0 0 1200 420" role="img" aria-labelledby="title desc">
  <title id="title">Pole2Page</title>
  <desc id="desc">A cut on a power line is detected by a sensor on a pole, travels through AWS IoT Core to a triage function, and reaches the crew as a page</desc>
  <defs>{GRADIENT}
    <clipPath id="card"><rect width="1200" height="420" rx="28"/></clipPath>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#090d1c"/><stop offset="1" stop-color="#10172f"/></linearGradient>
    <pattern id="grid" width="32" height="32" patternUnits="userSpaceOnUse"><path d="M32 0H0V32" fill="none" stroke="#ffffff" stroke-opacity="0.045"/></pattern>
    <radialGradient id="glowP"><stop offset="0" stop-color="#7c3aed" stop-opacity="0.5"/><stop offset="1" stop-color="#7c3aed" stop-opacity="0"/></radialGradient>
    <radialGradient id="glowC"><stop offset="0" stop-color="#06b6d4" stop-opacity="0.35"/><stop offset="1" stop-color="#06b6d4" stop-opacity="0"/></radialGradient>
    <radialGradient id="glowO"><stop offset="0" stop-color="#ff9900" stop-opacity="0.32"/><stop offset="1" stop-color="#ff9900" stop-opacity="0"/></radialGradient>
  </defs>
  <g clip-path="url(#card)">
    <rect width="1200" height="420" fill="url(#bg)"/><rect width="1200" height="420" fill="url(#grid)"/>
    <circle cx="180" cy="60" r="250" fill="url(#glowP)"><animate attributeName="cx" values="180;320;180" dur="14s" repeatCount="indefinite"/></circle>
    <circle cx="620" cy="440" r="240" fill="url(#glowC)"><animate attributeName="cy" values="440;380;440" dur="11s" repeatCount="indefinite"/></circle>
    <circle cx="1050" cy="70" r="230" fill="url(#glowO)"><animate attributeName="cx" values="1050;930;1050" dur="16s" repeatCount="indefinite"/></circle>
    <rect width="1200" height="5" fill="url(#flow)"/>

    <text x="600" y="108" text-anchor="middle" font-family="{SANS}" font-size="88" font-weight="800" letter-spacing="-1" fill="url(#flow)">Pole2Page</text>
    <text x="600" y="156" text-anchor="middle" font-family="{SANS}" font-size="26" font-weight="600" fill="#e6edf3">From a cut line to a crew's pager. Rules first. The model only when needed.</text>
    <text x="600" y="190" text-anchor="middle" font-family="{SANS}" font-size="14" font-weight="600" letter-spacing="3" fill="#8b949e">AWS IOT CORE  ·  LAMBDA  ·  DYNAMODB  ·  AMAZON BEDROCK  ·  SNS</text>

    <line x1="30" y1="{ground}" x2="700" y2="{ground}" stroke="#30363d" stroke-width="2"/>
    {poles}{wires}{branch}{trace}{spark}{flag}{cloud}{phone}{packets}
  </g>
</svg>
"""


def line_svg() -> str:
    """The feeder, drawn from topology.json, with the cut from the main_cut_p3 scenario."""
    topo = load_topology()
    feeder = topo.feeders["F1"]
    reading = parse_telemetry(build_payload(MAIN_CUT_P3, 1), thing="gridguard-node-1", received_ms=1)
    primary = classify(reading, feeder).primary
    dead = set(downstream(feeder, primary.location))
    n = len(feeder.poles)
    x0, step, ground, h = 150, (1200 - 300) / (n - 1), 250, 120
    wire_y = ground - h + 8
    xs = {p: x0 + i * step for i, p in enumerate(feeder.poles)}

    parts = []
    for i, p in enumerate(feeder.poles):
        parts.append(_pole(xs[p], ground, h, p, live=p not in dead, sensor=i == 0))
    for a, b in zip(feeder.poles, feeder.poles[1:]):
        if b == primary.location:
            gap = (xs[a] + xs[b]) / 2
            parts.append(_wire(xs[a], xs[b], wire_y, live=True))
        elif b in dead or (primary.location in feeder.poles and feeder.poles.index(a) >= feeder.poles.index(primary.location)):
            parts.append(_wire(xs[a], xs[b], wire_y, live=False))
        else:
            parts.append(_wire(xs[a], xs[b], wire_y, live=True))
    cut_x = xs[primary.location]
    parts.append(f'<g transform="translate({cut_x} {wire_y})"><circle r="16" fill="#3d1418" stroke="#f85149" stroke-width="2"/>'
                 f'<path d="M-7 -7l14 14m0 -14l-14 14" stroke="#f85149" stroke-width="3" stroke-linecap="round"/>'
                 f'<circle r="16" fill="none" stroke="#f85149" stroke-width="2"><animate attributeName="r" values="16;30;16" dur="1.8s" repeatCount="indefinite"/>'
                 f'<animate attributeName="opacity" values="0.8;0;0.8" dur="1.8s" repeatCount="indefinite"/></circle></g>')
    for b, at in feeder.branches.items():
        bx, by = xs[at] + 70, ground + 60
        live = at not in dead and feeder.poles.index(at) < feeder.poles.index(primary.location)
        parts.append(f'<path d="M{xs[at]} {wire_y}Q{xs[at] + 20} {by - 30} {bx} {by - 40}" fill="none" stroke="{"#22d3ee" if live else "#484f58"}" stroke-width="2.4" stroke-dasharray="{"" if live else "3 7"}"/>')
        parts.append(f'<rect x="{bx - 16}" y="{by - 40}" width="32" height="22" rx="5" fill="#161b22" stroke="{"#22d3ee" if live else "#484f58"}"/>'
                     f'<text x="{bx}" y="{by - 25}" text-anchor="middle" font-family="{MONO}" font-size="12" font-weight="700" fill="{"#e6edf3" if live else "#6e7681"}">{escape(b)}</text>')
    sections = "".join(
        f'<text x="{(xs[a] + xs[b]) / 2}" y="{wire_y - 18}" text-anchor="middle" font-family="{MONO}" font-size="11" fill="#6e7681">{s}</text>'
        for s, a, b in zip(feeder.sections, feeder.poles, feeder.poles[1:]))
    legend = (f'<g font-family="{SANS}" font-size="12.5" fill="#8b949e" transform="translate(48 {ground + 62})">'
              f'<line x1="0" y1="0" x2="30" y2="0" stroke="#22d3ee" stroke-width="2.6"/><text x="40" y="4">live, reported by the sensor node</text>'
              f'<line x1="270" y1="0" x2="300" y2="0" stroke="#484f58" stroke-width="2.4" stroke-dasharray="3 7"/><text x="310" y="4">likely without supply: {escape(", ".join(sorted(dead, key=lambda s: (s[0] != "P", s))))}</text></g>')
    caption = (f'<text x="48" y="64" font-family="{SANS}" font-size="22" font-weight="700" fill="#e6edf3">Feeder {feeder.id}: {escape(primary.summary)}</text>'
               f'<text x="48" y="90" font-family="{SANS}" font-size="13.5" fill="#8b949e">Drawn from topology.json and the main_cut_p3 scenario. The "likely without supply" list is what the page says, computed by the same function.</text>')
    height = ground + 100
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="{height}" viewBox="0 0 1200 {height}" role="img" aria-labelledby="title">
  <title id="title">Feeder F1 with a main line cut at P3</title>
  <defs>{GRADIENT}<clipPath id="card"><rect width="1200" height="{height}" rx="24"/></clipPath></defs>
  <g clip-path="url(#card)"><rect width="1200" height="{height}" fill="#0d1117"/><rect width="1200" height="4" fill="url(#flow)"/>
    {caption}<line x1="48" y1="{ground}" x2="1152" y2="{ground}" stroke="#30363d" stroke-width="2"/>
    {sections}{"".join(parts)}{legend}</g>
  <rect x="0.5" y="0.5" width="1199" height="{height - 1}" rx="24" fill="none" stroke="#30363d"/>
</svg>
"""


# --------------------------------------------------------------------------- GIF

GIF_W, GIF_H = 1000, 620
FRAME_PAD, BAR_H, TEXT_PAD, FONT_SIZE, LINE_H = 18, 38, 20, 15, 21
PROMPT = "PS Pole2Page> "
C_BG, C_BAR, C_TEXT, C_DIM = (13, 17, 23), (22, 27, 34), (230, 237, 243), (139, 148, 158)
C_PROMPT, C_CMD, C_FLAG = (126, 231, 135), (121, 192, 255), (210, 168, 255)
C_GREEN, C_RED, C_YELLOW, C_CYAN, C_ORANGE = (63, 185, 80), (255, 123, 114), (227, 179, 65), (86, 212, 221), (255, 153, 0)

SCENES = [
    ("# Rules first: a main-line cut needs no model", "p2p simulate main_cut_p3"),
    ("# Two cuts at once are unclear. A scripted stand-in for the model drafts, the gate checks", "p2p simulate storm --model scripted --quiet-pages"),
    ("# The stand-in claims the line is safe: rejected, the rules' message goes out", "p2p simulate storm --model scripted:unsafe --quiet-pages"),
    (None, "python -m pytest -q"),
]


def _run(command: str) -> str:
    args = command.split()
    if args[0] == "p2p":
        args = [sys.executable, "-m", "pole2page", *args[1:]]
    elif args[0] == "python":
        args = [sys.executable, *args[1:]]
    run = subprocess.run(args, cwd=ROOT, capture_output=True, text=True)
    return (run.stdout + run.stderr).rstrip("\n")


def _color(line: str):
    s = line.strip()
    if s.startswith(("PAGE", "safety gate: draft accepted")) or "passed" in s:
        return C_GREEN if "passed" in s or "accepted" in s else C_ORANGE
    if s.startswith(("safety gate: draft REJECTED", "- safety claim", "- number", "- switching", "error:")):
        return C_RED
    if s.startswith(("agent:", "model error")):
        return C_CYAN
    if "[agent]" in s or "[rules" in s or s.startswith(("main_cut", "storm")):
        return C_YELLOW if s.startswith(("main_cut", "storm")) else C_TEXT
    if "readings ->" in s:
        return C_GREEN
    return C_TEXT


def _segments(command: str) -> list:
    if command.startswith("#"):
        return [(command, C_DIM)]
    out = []
    for i, word in enumerate(command.split(" ")):
        color = C_CMD if i == 0 else C_FLAG if word.startswith("-") else C_TEXT
        out.append(((" " if i else "") + word, color))
    return out


class Terminal:
    def __init__(self, font):
        from PIL import Image, ImageDraw

        self.Image, self.ImageDraw, self.font = Image, ImageDraw, font
        self.char_w = font.getlength("M")
        self.cols = int((GIF_W - 2 * FRAME_PAD - 2 * TEXT_PAD) // self.char_w)
        self.top = FRAME_PAD + BAR_H + 14
        self.rows = (GIF_H - FRAME_PAD - 12 - self.top) // LINE_H
        self.lines: list[list] = [[]]
        self.frames, self.durations = [], []
        self.base = self._base()

    def _base(self):
        img = self.Image.new("RGB", (GIF_W, GIF_H))
        stops = [(167, 139, 250), (34, 211, 238), (255, 153, 0)]
        px = img.load()
        for x in range(GIF_W):
            t = x / (GIF_W - 1) * 2
            a, b = (stops[0], stops[1]) if t < 1 else (stops[1], stops[2])
            f = t if t < 1 else t - 1
            color = tuple(int(a[i] + (b[i] - a[i]) * f) for i in range(3))
            for y in range(GIF_H):
                px[x, y] = color
        draw = self.ImageDraw.Draw(img)
        box = (FRAME_PAD, FRAME_PAD, GIF_W - FRAME_PAD, GIF_H - FRAME_PAD)
        draw.rounded_rectangle(box, radius=14, fill=C_BG)
        draw.rounded_rectangle((box[0], box[1], box[2], box[1] + BAR_H), radius=14, fill=C_BAR)
        draw.rectangle((box[0], box[1] + BAR_H - 14, box[2], box[1] + BAR_H), fill=C_BAR)
        for i, color in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
            cx, cy = box[0] + 22 + i * 20, box[1] + BAR_H // 2
            draw.ellipse((cx - 6, cy - 6, cx + 6, cy + 6), fill=color)
        title = "Pole2Page  ·  p2p"
        draw.text((GIF_W / 2 - self.font.getlength(title) / 2, box[1] + 10), title, font=self.font, fill=C_DIM)
        return img

    def write(self, text: str, color) -> None:
        for ch in text:
            if ch == "\n":
                self.lines.append([])
                continue
            if sum(len(t) for t, _ in self.lines[-1]) >= self.cols:
                self.lines.append([])
            line = self.lines[-1]
            if line and line[-1][1] == color:
                line[-1] = (line[-1][0] + ch, color)
            else:
                line.append((ch, color))

    def render(self, cursor: bool):
        img = self.base.copy()
        draw = self.ImageDraw.Draw(img)
        visible = self.lines[-self.rows:]
        for row, line in enumerate(visible):
            x, y = FRAME_PAD + TEXT_PAD, self.top + row * LINE_H
            for text, color in line:
                draw.text((x, y), text, font=self.font, fill=color)
                x += self.font.getlength(text)
            if cursor and row == len(visible) - 1:
                draw.rectangle((x + 1, y + 2, x + self.char_w - 1, y + LINE_H - 3), fill=C_TEXT)
        return img

    def snap(self, ms: int, cursor: bool = True) -> None:
        self.frames.append(self.render(cursor))
        self.durations.append(ms)

    def type(self, segments, per_frame: int, ms: int) -> None:
        for text, color in segments:
            for i in range(0, len(text), per_frame):
                self.write(text[i:i + per_frame], color)
                self.snap(ms)

    def output(self, text: str, skip_blank: bool = True) -> None:
        self.write("\n", C_TEXT)
        for line in text.splitlines():
            if skip_blank and not line.strip():
                continue
            self.write(line + "\n", _color(line))
            self.snap(55, cursor=False)


def _font():
    from PIL import ImageFont

    for path in ["C:/Windows/Fonts/consola.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
                 "/System/Library/Fonts/Menlo.ttc"]:
        if Path(path).exists():
            return ImageFont.truetype(path, FONT_SIZE)
    return ImageFont.load_default(size=FONT_SIZE)


def _condense(command: str, text: str) -> str:
    """Keep what the demo is about: the page headline and the agent and gate lines."""
    keep = []
    for line in text.splitlines():
        s = line.strip()
        if command.startswith("p2p simulate main_cut_p3"):
            if s.startswith(("main_cut_p3:", "t+")) or s.startswith(("PAGE", "[CRITICAL]", "INC-", "Feeder F1", "Location", "Source", "SAFETY", "Suggested")) or "pages," in s:
                keep.append(line)
        elif s and not s.startswith("t+ 21s"):
            keep.append(line)
    return "\n".join(keep)


def demo_gif(path: Path) -> None:
    from PIL import Image

    outputs = [_condense(cmd, _run(cmd)) for _, cmd in SCENES]
    term = Terminal(_font())
    term.write(PROMPT, C_PROMPT)
    term.snap(700)
    for (comment, command), output in zip(SCENES, outputs):
        if comment:
            term.type(_segments(comment), 5, 22)
            term.write("\n", C_TEXT)
            term.lines[-1] = [(PROMPT, C_PROMPT)]
            term.snap(250)
        term.type(_segments(command), 5, 22)
        term.snap(300)
        term.output(output)
        term.write(PROMPT, C_PROMPT)
        term.snap(3200)
        if command.startswith("p2p"):
            term.lines = [[(PROMPT, C_PROMPT)]]  # a clean screen for the next scene
            term.snap(150)
    term.durations[-1] = 4500

    sample = Image.new("RGB", (GIF_W, GIF_H * 2))
    sample.paste(term.frames[len(term.frames) // 2], (0, 0))
    sample.paste(term.frames[-1], (0, GIF_H))
    palette = sample.quantize(colors=200, method=Image.Quantize.MEDIANCUT)
    frames = [f.quantize(palette=palette, dither=Image.Dither.NONE) for f in term.frames]
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=term.durations, loop=0, optimize=False,
                   disposal=1)
    print(f"{path.name}: {len(frames)} frames, {path.stat().st_size / 1024:.0f} KB")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--no-gif", action="store_true", help="skip demo.gif")
    args = parser.parse_args()
    ASSETS.mkdir(exist_ok=True)
    (ASSETS / "hero.svg").write_text(hero_svg(), encoding="utf-8", newline="\n")
    (ASSETS / "line.svg").write_text(line_svg(), encoding="utf-8", newline="\n")
    print("hero.svg, line.svg written")
    if not args.no_gif:
        demo_gif(ASSETS / "demo.gif")


if __name__ == "__main__":
    main()
