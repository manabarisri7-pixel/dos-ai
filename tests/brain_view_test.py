"""Brain view: the /team page links the new assets, keeps the office markup, and every agent has a brain region."""
import re
import sys
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "static"
html = (STATIC / "index.html").read_text(encoding="utf-8")
js = (STATIC / "brain.js").read_text(encoding="utf-8")
css = (STATIC / "brain.css").read_text(encoding="utf-8")
app = (STATIC / "app.js").read_text(encoding="utf-8")
failed = 0


def check(name: str, ok: bool) -> None:
    global failed
    print(("PASS " if ok else "FAIL ") + name)
    failed += 0 if ok else 1


check("index links brain.css and brain.js", "/static/brain.css" in html and "/static/brain.js" in html)
check("brain.js loads before app.js", html.index("/static/brain.js") < html.index("/static/app.js"))
check("toggle has office and brain buttons", 'data-view="office"' in html and 'data-view="brain"' in html)
check("office desks still present (6)", len(re.findall(r'class="desk" data-agent="', html)) == 6)
check("brain is the default view (office starts hidden)", 'id="brain-view"></div>' in html and 'id="office" hidden' in html)
check("title is about one brain", "สมองของ Dos AI" in html and "ออฟฟิศเล็ก ๆ ของทีม AI" not in html)
check("office desks are named after brain functions", all(f"<b>{n}</b>" in html for n in ("คิด/วางแผน", "ความจำ", "ลงมือทำ", "ตรวจทาน", "เฝ้าระวัง", "สร้างภาพ")))
check("brain regions use function names", all(n in js for n in ("คิด/วางแผน", "ความจำ", "ลงมือทำ", "ตรวจทาน", "เฝ้าระวัง", "สร้างภาพ")))
check("memory chip shows the active knowledge domain", "state.brain" in js and "domains" in js and "จป." in js)
check("app.js publishes state and health events", "dosai:state" in app and "dosai:health" in app)
for agent in ("manager", "researcher", "developer", "reviewer", "security", "artist"):
    check(f"brain region for {agent}", f'{agent}:' in js and f'data-agent="{agent}"' in html)
check("choice remembered in localStorage", "localStorage.setItem" in js and "dosai.teamView" in js)
check("respects prefers-reduced-motion", "prefers-reduced-motion" in js and "prefers-reduced-motion" in css)
check("pauses when tab hidden", "visibilitychange" in js and "document.hidden" in js)
check("caption text present", "สมองคนมีเซลล์ประสาท ~8.6 หมื่นล้านเซลล์ — ภาพนี้จำลองแบบย่อ" in js)
check("no external URLs in brain assets", not re.search(r"https?://(?!www\.w3\.org)", js + css))
print("RESULT: ALL PASS" if not failed else f"RESULT: {failed} FAILED")
sys.exit(1 if failed else 0)
