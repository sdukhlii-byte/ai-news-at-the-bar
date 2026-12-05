"""Render a rough Telegram-like preview of a payload: python render_preview.py <dir with payload.json + cover.png> <out.png> <channel title> <avatar.png>"""
import sys, json, base64, subprocess, html, tempfile
from pathlib import Path
d, out, title, avatar = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
p = json.load(open(d / "payload.json")); pr = p["params"]
body = pr.get("text") or pr.get("caption")
b64 = lambda f: base64.b64encode(open(f, "rb").read()).decode()
body_html = body.replace("</blockquote>\n","</blockquote>").replace("\n<blockquote>","<blockquote>").replace("\n", "<br>")
css = """
body{margin:0;background:#0e1621 url() ;font-family:'Inter','Noto Sans',sans-serif;color:#fff}
.wrap{width:560px;padding:0 0 24px}
.top{background:#17212b;height:56px;display:flex;align-items:center;padding:0 16px;gap:12px;border-bottom:1px solid #0b121a}
.top img{width:40px;height:40px;border-radius:50%}.top b{font-size:16px}.top small{display:block;color:#6d7f8f;font-size:12px}
.bg{padding:18px 16px 4px;background:#0e1621}
.bubble{background:#182533;border-radius:14px;max-width:440px;overflow:hidden;font-size:15px;line-height:1.38}
.bubble img.cover{display:block;width:100%}
.txt{padding:8px 12px 6px}
b{font-weight:700}
blockquote{margin:6px 0;padding:4px 10px;border-left:3px solid #6ab3f3;background:rgba(106,179,243,.12);border-radius:0 6px 6px 0}
a{color:#6ab3f3;text-decoration:none}
.meta{text-align:right;color:#6d7f8f;font-size:12px;padding:0 12px 8px}
.prev{margin:0}
"""
bubble = f'<img class="cover" src="data:image/png;base64,{b64(d/"cover.png")}">'
page = f'''<html><head><meta charset="utf-8"><style>{css}</style></head><body><div class="wrap">
<div class="top"><img src="data:image/png;base64,{b64(avatar)}"><div><b>{html.escape(title)}</b><small>channel preview (approximate, not real Telegram)</small></div></div>
<div class="bg"><div class="bubble">{bubble}<div class="txt">{body_html}</div><div class="meta">👁 1.2K &nbsp; 11:00</div></div></div></div></body></html>'''
f = Path(tempfile.mkdtemp()) / "p.html"; f.write_text(page, encoding="utf-8")
subprocess.run(["google-chrome", "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=2",
                "--window-size=560,1700", f"--screenshot={out}", f.as_uri()], check=True, capture_output=True)
# trim bottom empty area
from PIL import Image
im = Image.open(out).convert("RGB"); w, h = im.size; bg = im.getpixel((5, h - 5))
y = h - 1
while y > 0 and all(im.getpixel((x, y)) == bg for x in range(0, w, 20)): y -= 1
im.crop((0, 0, w, min(h, y + 40))).save(out)
