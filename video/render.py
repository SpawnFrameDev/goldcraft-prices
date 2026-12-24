"""Render a story into a vertical MP4 (1080x1920, 30 fps) with the SpawnFrame music loop.

  python render.py STORY.json OUT.mp4 [--stills | --check]

The template animates with CSS; this steps every animation's clock to each frame's time and takes a JPEG, then
FFmpeg encodes the frames and the music (the track's last LENGTH seconds, so it ends naturally).
--stills writes one PNG per scene; --check measures every visible text box against the platform safe area.
Needs: pip install playwright && playwright install chromium; ffmpeg.

The music file isn't in this public repo (Pixabay's licence doesn't allow sharing the track on its own): the
workflow fetches it from Cloudflare KV ("asset:music") into $MUSIC, or pass it with MUSIC=path.
"""
import json, os, shutil, subprocess, sys, tempfile
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
MUSIC = Path(os.environ.get("MUSIC", ROOT / "music" / "armonicamente-game-setting-fantasy-142092.mp3"))
FPS = 30
MUSIC_LEN = 45.035  # the track is played from MUSIC_LEN - length so the video ends on its real ending
LENGTHS = {"three-houses": 34.0, "mystery": 26.0, "watch": 27.0}
STILLS = {"three-houses": [1.0, 3.0, 9.5, 15.5, 20.5, 26.0, 33.0], "mystery": [0.5, 2.5, 6.0, 8.8, 10.5, 16.0, 23.5],
          "watch": [0.6, 2.0, 7.5, 13.0, 18.5, 24.0, 26.5]}
LENGTH = LENGTHS["three-houses"]   # kept for callers that record the default length


def length(story):
    return LENGTHS[story["format"]]
# YouTube Shorts and Instagram Reels cover the bottom and the right edge with their buttons and captions
SAFE = {"left": 60, "right": 910, "top": 100, "content_top": 280, "bottom": 1450}

SEEK = "t => document.getAnimations().forEach(a => { a.pause(); a.currentTime = t; })"
# every visible text box: its rectangle, whether it's in the header (wordmark, market line) and its text
MEASURE = """() => {
  const out = [];
  const seen = el => { for (let e = el; e && e !== document.body; e = e.parentElement) {
      const cs = getComputedStyle(e); if (cs.display === 'none' || cs.visibility === 'hidden' || +cs.opacity < 0.5) return false; }
    return true; };
  const walker = document.createTreeWalker(document.getElementById('frame'), NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    if (!n.textContent.trim() || !seen(n.parentElement)) continue;
    const r = document.createRange(); r.selectNodeContents(n);
    for (const b of r.getClientRects()) out.push({ x: b.left, y: b.top, r: b.right, b: b.bottom,
      header: !!n.parentElement.closest('.mark, .top, .series'), text: n.textContent.trim().slice(0, 40) });
  }
  return out;
}"""


def page_for(story):
    tpl = (ROOT / "templates" / f'{story["format"]}.html').read_text()
    html = tpl.replace("<script>\n// window.STORY", f"<script>window.STORY = {json.dumps(story)};</script>\n<script>\n// window.STORY", 1)
    out = ROOT / "templates" / "_render.html"   # beside the template so the font paths resolve
    out.write_text(html)
    return out


def _browser(p):
    try:
        return p.chromium.launch()
    except Exception:   # no bundled Chromium: use the installed Chrome
        return p.chromium.launch(channel="chrome")


def check(story):
    """Problems with the layout: text outside the safe area at any scene, at ~0.25 s steps."""
    html = page_for(story)
    problems = []
    try:
        with sync_playwright() as p:
            b = _browser(p)
            pg = b.new_page(viewport={"width": 1080, "height": 1920})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(html.as_uri())
            pg.evaluate("document.fonts.ready")
            if errors:
                problems.append("script error: " + errors[0])
            pg.evaluate(SEEK, 1000)
            if len(pg.evaluate(MEASURE)) < 5:
                problems.append("almost nothing on screen at 1 s")
            t = 0.0
            while t < length(story):
                pg.evaluate(SEEK, t * 1000)
                for box in pg.evaluate(MEASURE):
                    top = SAFE["top"] if box["header"] else SAFE["content_top"]
                    if box["x"] < SAFE["left"] - 1 or box["r"] > SAFE["right"] + 1 or box["y"] < top - 1 or box["b"] > SAFE["bottom"] + 1:
                        problems.append(f'{t:.2f}s "{box["text"]}" at x {box["x"]:.0f}-{box["r"]:.0f}, y {box["y"]:.0f}-{box["b"]:.0f}')
                t += 0.25
            b.close()
    finally:
        html.unlink(missing_ok=True)
    # one line per text is enough
    seen, out = set(), []
    for pr in problems:
        k = pr.split('"')[1] if '"' in pr else pr
        if k not in seen:
            seen.add(k); out.append(pr)
    return out


def images(story, card_out, cover_out):
    """The Instagram market card (1080x1350, card.html) and the Reel/Short cover (the video's opening frame)."""
    with sync_playwright() as p:
        b = _browser(p)
        html = page_for(story | {"format": "card"})
        try:
            pg = b.new_page(viewport={"width": 1080, "height": 1350})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(html.as_uri())
            pg.evaluate("document.fonts.ready")
            if errors:
                raise ValueError("card script error: " + errors[0])
            fit = pg.evaluate("() => { const f = document.getElementById('frame'); return f.scrollHeight <= 1350 && f.scrollWidth <= 1080; }")
            if not fit:
                raise ValueError("card content doesn't fit 1080x1350")
            pg.screenshot(path=str(card_out))
        finally:
            html.unlink(missing_ok=True)
        html = page_for(story)
        try:
            pg = b.new_page(viewport={"width": 1080, "height": 1920})
            pg.goto(html.as_uri())
            pg.evaluate("document.fonts.ready")
            pg.evaluate(SEEK, STILLS[story["format"]][0] * 1000)
            pg.screenshot(path=str(cover_out), type="jpeg", quality=90)
        finally:
            html.unlink(missing_ok=True)
        b.close()


def render(story, out, stills=False):
    html = page_for(story)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="frames-"))
    try:
        with sync_playwright() as p:
            b = _browser(p)
            pg = b.new_page(viewport={"width": 1080, "height": 1920})
            pg.goto(html.as_uri())
            pg.evaluate("document.fonts.ready")
            if stills:
                for i, t in enumerate(STILLS[story["format"]]):
                    pg.evaluate(SEEK, t * 1000)
                    pg.screenshot(path=str(out.with_name(f"{out.stem}-{i + 1}.png")))
                return
            for f in range(int(length(story) * FPS)):
                pg.evaluate(SEEK, f * 1000 / FPS)
                pg.screenshot(path=str(tmp / f"f{f:05d}.jpg"), type="jpeg", quality=92)
            b.close()
        if not MUSIC.exists():
            raise SystemExit(f"music file not found: {MUSIC}")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(FPS), "-i", str(tmp / "f%05d.jpg"),
                        "-ss", f"{MUSIC_LEN - length(story):.3f}", "-i", str(MUSIC), "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-af", "afade=t=in:d=0.4",
                        "-t", str(length(story)), "-movflags", "+faststart", str(out)], check=True)
        print("wrote", out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        html.unlink(missing_ok=True)


def main():
    story = json.loads(Path(sys.argv[1]).read_text())
    if "--check" in sys.argv:
        probs = check(story)
        print("\n".join(probs) or "layout OK")
        sys.exit(1 if probs else 0)
    render(story, sys.argv[2], stills="--stills" in sys.argv)


if __name__ == "__main__":
    main()
