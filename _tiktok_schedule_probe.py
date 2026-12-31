"""Probe current TikTok schedule DOM after enabling Schedule; does not submit post."""
from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stdout,
)

from app.services.auto_publish.publishers import TikTokPublisher
import tiktok_uploader.upload as upload_module

VIDEO = Path(r"C:\Users\truon\Downloads\CV\project14_AInews\output\videos\6444b8a7_20260619_150606.mp4")
ACCOUNT_ID = "user1579812674530"
VN_TZ = timezone(timedelta(hours=7))
DUMP = Path(".tmp/tiktok_schedule_dom.json")


def _probe_date_picker(page, month, day):
    DUMP.parent.mkdir(parents=True, exist_ok=True)
    data = page.evaluate(
        r"""
(() => {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const pickAttrs = (node) => {
    const attrs = {};
    for (const name of ['data-e2e','data-testid','role','aria-label','aria-haspopup','aria-expanded','aria-controls','placeholder','value','type','name','id','class']) {
      const v = node.getAttribute && node.getAttribute(name);
      if (v) attrs[name] = v;
    }
    return attrs;
  };
  const scheduleRoot = document.querySelector('[data-e2e="schedule_container"]');
  const root = scheduleRoot || document.body;
  const scheduleNodes = Array.from(root.querySelectorAll('*')).map((node, index) => ({
    index,
    tag: node.tagName,
    attrs: pickAttrs(node),
    text: norm(node.innerText || node.textContent).slice(0, 220),
    rect: (() => { const r = node.getBoundingClientRect(); return {x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height)}; })(),
    visible: (() => { const r = node.getBoundingClientRect(); const st = getComputedStyle(node); return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none'; })(),
  }));
  const interesting = Array.from(document.querySelectorAll('input,button,[role="button"],[role="combobox"],[aria-haspopup],label,div,span'))
    .map((node, index) => ({
      index,
      tag: node.tagName,
      attrs: pickAttrs(node),
      text: norm(node.innerText || node.textContent).slice(0, 180),
      rect: (() => { const r = node.getBoundingClientRect(); return {x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height)}; })(),
      visible: (() => { const r = node.getBoundingClientRect(); const st = getComputedStyle(node); return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none'; })(),
    }))
    .filter((item) => item.visible)
    .slice(0, 600);
  return {
    url: location.href,
    title: document.title,
    bodyText: norm(document.body.innerText).slice(0, 5000),
    scheduleText: scheduleRoot ? norm(scheduleRoot.innerText || scheduleRoot.textContent).slice(0, 3000) : '',
    scheduleHTML: scheduleRoot ? scheduleRoot.innerHTML.slice(0, 30000) : '',
    scheduleNodes,
    interesting,
  };
})()
"""
    )
    DUMP.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"DUMPED {DUMP.resolve()} month={month} day={day}")
    raise RuntimeError("probe complete before date picker")


def main() -> int:
    upload_module.__date_picker = _probe_date_picker
    publisher = TikTokPublisher(account_id=ACCOUNT_ID)
    schedule_time = datetime.now(VN_TZ) + timedelta(minutes=90)
    result = publisher.publish(
        VIDEO,
        "Probe TikTok schedule DOM - NewsFlow",
        ["test", "newsflow"],
        title="Probe TikTok schedule DOM - NewsFlow",
        schedule_time=schedule_time,
    )
    print(f"result success={result.success} message={result.message} url={result.url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())