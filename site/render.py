#!/usr/bin/env python3
"""Rewrite the generated regions of index.html and og.html from real statusline.py output.

    python site/render.py         # renders, install lines, env table, og:url / og:image
    python site/render.py --og    # also recapture og.png (needs Chrome, Edge or Chromium)
"""

import argparse
import html
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SITE = Path(__file__).resolve().parent
ROOT = SITE.parent
# og:url and og:image must be absolute, so the deployed address lives here and only here.
BASE_URL = "https://claude-usage-monitor-site.vercel.app"

WIDE = 120
NARROW = 42  # phones get the tool's own narrow-terminal output
SEP = " \u2502 "
CLASSES = {"36": "cy", "32": "gr", "33": "ye", "31": "re", "2": "dim"}
SGR = re.compile(r"\x1b\[([0-9;]*)m")
DECOR = re.compile("[\u25b0\u25b1]+|\u2502")


def session(ctx_used, tokens_in, tokens_out, minutes, size=200_000, cost=0.0):
    return {
        "model": {"display_name": "Opus"},
        "context_window": {
            "used_percentage": ctx_used,
            "context_window_size": size,
            "total_input_tokens": tokens_in,
            "total_output_tokens": tokens_out,
        },
        "cost": {"total_cost_usd": cost, "total_duration_ms": minutes * 60_000},
    }


def usage(used_5h, reset_5h, used_7d, reset_7d):
    return {
        "five_hour_used": used_5h,
        "five_hour_reset_min": reset_5h,
        "seven_day_used": used_7d,
        "seven_day_reset_min": reset_7d,
        "extra_enabled": False,
        "extra_used": 0,
        "extra_limit": 0,
    }


# One session draining from green to yellow to red, as in the README.
HERO = {
    "healthy": (session(6, 24_000, 6_000, 12), usage(8, 288, 52, 6120)),
    "moderate": (session(72, 410_000, 96_000, 222), usage(75, 78, 66, 5910)),
    "critical": (session(92, 780_000, 150_000, 292), usage(94, 8, 74, 5840)),
}
# The README's own example line, split into the segments it documents.
REFERENCE = (session(25, 50_000, 12_000, 2), usage(20, 115, 66, 3180))
LEGEND = {"green": 25, "yellow": 80, "red": 95}
PRESET = (session(25, 50_000, 12_000, 2, size=1_000_000, cost=0.05), usage(22, 78, 34, 4200))
PRESETS = {
    "maximal": {"CQB_PACE": "1", "CQB_CONTEXT_SIZE": "1", "CQB_COST": "1"},
    "minimal": {"CQB_TOKENS": "0", "CQB_RESET": "0", "CQB_DURATION": "0"},
}
OG_STATE = "moderate"


class Renderer:
    def __init__(self, work):
        self.work = work
        self.project = work / "my-project"
        config = work / "config"
        hooks = work / "hooks"
        config.mkdir()
        hooks.mkdir()
        git = ["git", "-c", "user.name=site", "-c", "user.email=site@localhost",
               "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={hooks}"]
        subprocess.run(git + ["init", "-q", "-b", "main", str(self.project)], check=True)
        # rev-parse fails on an unborn branch, so the branch needs one commit.
        subprocess.run(git + ["-C", str(self.project), "commit", "-q", "--allow-empty",
                              "--no-verify", "-m", "init"], check=True)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith("CQB_") and k not in ("COLUMNS", "CLAUDE_CODE_OAUTH_TOKEN")}
        self.env.update({
            "CLAUDE_CONFIG_DIR": str(config),  # empty: never the real token, email or account
            "PYTHONIOENCODING": "utf-8",
            # Dead proxy: even a stale fixture cache could not reach the usage API.
            "HTTPS_PROXY": "http://127.0.0.1:9",
            "https_proxy": "http://127.0.0.1:9",
            "NO_PROXY": "",
            "no_proxy": "",
        })

    def run(self, fixture, width, extra=None):
        payload, cached = fixture
        cache_file = self.work / "cache.json"
        cache_file.write_text(json.dumps({**cached, "fetched_at": time.time() + 30}), encoding="utf-8")
        env = {**self.env, "CQB_CACHE_PATH": str(cache_file), "CQB_MAX_WIDTH": str(width), **(extra or {})}
        proc = subprocess.run(
            [sys.executable, str(ROOT / "statusline.py")],
            input=json.dumps({**payload, "workspace": {"project_dir": str(self.project)}}),
            capture_output=True, text=True, encoding="utf-8", cwd=self.project, env=env, timeout=20,
        )
        lines = proc.stdout.splitlines()
        if proc.returncode or len(lines) != 2 or "no token" in proc.stdout or "--" in strip(lines[1]):
            raise SystemExit(f"statusline.py did not render from the fixture:\n{proc.stdout}{proc.stderr}")
        return lines


def strip(text):
    return SGR.sub("", text)


def to_html(ansi):
    out, cls, pos = [], None, 0
    for m in SGR.finditer(ansi):
        out.append(span(ansi[pos:m.start()], cls))
        cls = None if m.group(1) in ("", "0") else CLASSES[m.group(1)]
        pos = m.end()
    out.append(span(ansi[pos:], cls))
    return "".join(out)


def span(text, cls):
    if not text:
        return ""
    # Bars and separators are hidden from screen readers; the numbers carry the meaning.
    body = DECOR.sub(lambda m: f'<span aria-hidden="true">{m.group(0)}</span>', html.escape(text, quote=False))
    return f'<span class="{cls}">{body}</span>' if cls else body


def pre(lines, cls="term-out", **data):
    attrs = "".join(f' data-{k}="{v}"' for k, v in data.items())
    return f'<pre class="{cls}"{attrs}>' + "\n".join(to_html(line) for line in lines) + "</pre>"


def segments(line, count):
    parts = line.split(SEP)
    if len(parts) != count:
        raise SystemExit(f"expected {count} segments, got {len(parts)}: {strip(line)!r}")
    return [to_html(part) for part in parts]


def readme_install_lines():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    found = [re.search(pattern, readme, re.M) for pattern in
             (r"^irm https://\S+/install\.ps1 \| iex$", r"^curl -fsSL https://\S+/install\.sh \| bash$")]
    if not all(found):
        raise SystemExit("README.md quickstart one-liners not found")
    return [m.group(0) for m in found]


def breakable(command):
    # <wbr> after each path slash lets the line wrap on narrow screens without changing the copied text.
    head, _, rest = html.escape(command, quote=False).partition("://")
    return head + "://" + rest.replace("/", "/<wbr>")


def env_rows():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    table = readme.split("| Variable | Default | Description |", 1)[1].splitlines()[2:]
    rows = []
    for line in table:
        if not line.startswith("|"):
            break
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        rows.append("<tr>" + "".join(f"<td>{inline_md(cell)}</td>" for cell in cells) + "</tr>")
    return "\n".join(rows)


def inline_md(text):
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", html.escape(text, quote=False))


def stamp(path, regions):
    text = path.read_text(encoding="utf-8")
    for name, body in regions.items():
        pattern = re.compile(rf"(<!-- render:{name} -->).*?(<!-- /render:{name} -->)", re.S)
        text, count = pattern.subn(lambda m: m.group(1) + body + m.group(2), text)
        if count != 1:
            raise SystemExit(f"{path.name}: expected one render:{name} region, found {count}")
    path.write_text(text, encoding="utf-8", newline="\n")


def find_browser():
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge"):
        if shutil.which(name):
            return shutil.which(name)
    for base in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"), os.environ.get("LOCALAPPDATA")):
        for rel in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"):
            if base and Path(base, rel).exists():
                return str(Path(base, rel))
    mac = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    if mac.exists():
        return str(mac)
    raise SystemExit("--og needs Chrome, Edge or Chromium; pass --browser PATH")


def capture_og(browser):
    out = SITE / "og.png"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        subprocess.run([
            browser or find_browser(), "--headless", "--disable-gpu", "--hide-scrollbars", "--mute-audio",
            "--no-first-run", "--no-default-browser-check", f"--user-data-dir={profile}",
            "--allow-file-access-from-files", "--force-device-scale-factor=1", "--window-size=1200,630",
            "--virtual-time-budget=5000", f"--screenshot={out}", (SITE / "og.html").as_uri(),
        ], check=True, capture_output=True, timeout=120)
    with open(out, "rb") as f:
        size = struct.unpack(">II", f.read(24)[16:24])
    if size != (1200, 630):
        raise SystemExit(f"og.png is {size[0]}x{size[1]}, expected 1200x630")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--og", action="store_true", help="also recapture og.png from og.html")
    parser.add_argument("--browser", help="Chrome, Edge or Chromium binary for --og")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        r = Renderer(Path(tmp))
        hero = []
        for i, (state, fixture) in enumerate(HERO.items()):
            cls = "term-out is-active" if i == 0 else "term-out"
            hero.append(pre(r.run(fixture, WIDE), cls, state=state, width="wide"))
            hero.append(pre(r.run(fixture, NARROW), cls, state=state, width="narrow"))
        line1, line2 = r.run(REFERENCE, WIDE)
        names = ["model", "project", "context", "tokens", "5h", "7d", "duration"]
        regions = dict(zip((f"seg-{n}" for n in names), segments(line1, 2) + segments(line2, 5)))
        for color, used in LEGEND.items():
            regions[f"legend-{color}"] = segments(r.run((session(used, 0, 0, 2), REFERENCE[1]), WIDE)[1], 4)[0]
        for name, env in PRESETS.items():
            regions[f"preset-{name}"] = pre(r.run(PRESET, WIDE, env), "term-out is-active")
        og = pre(r.run(HERO[OG_STATE], WIDE), "term-out is-active")

    win, unix = readme_install_lines()
    regions.update({
        "hero": "\n" + "\n".join(hero) + "\n",
        "install-win": breakable(win),
        "install-unix": breakable(unix),
        "env-table": "\n" + env_rows() + "\n",
        "meta": (f'\n<meta property="og:url" content="{BASE_URL}/">'
                 f'\n<meta property="og:image" content="{BASE_URL}/og.png">\n'),
    })
    stamp(SITE / "index.html", regions)
    stamp(SITE / "og.html", {"og-term": og})
    if args.og:
        capture_og(args.browser)


if __name__ == "__main__":
    main()
