import re, urllib.request, ssl, gzip, zlib
from bs4 import BeautifulSoup
from app_newsflow_legacy.services.feed_catalog import FEED_CATALOG
from app_newsflow_legacy.services.extraction_service import (
    extract_images, extract_videos, _article_body_node, _normalize_image_url,
)
from app_newsflow_legacy.services.image_filter import is_content_image

ctx=ssl.create_default_context(); ctx.check_hostname=False; ctx.verify_mode=ssl.CERT_NONE
UA={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36","Accept-Encoding":"gzip, deflate","Accept-Language":"vi,en;q=0.9"}
def fetch(u,t=30):
    r=urllib.request.urlopen(urllib.request.Request(u,headers=UA),timeout=t,context=ctx)
    d=r.read(); enc=r.headers.get("Content-Encoding","")
    if enc=="gzip": d=gzip.decompress(d)
    elif enc=="deflate":
        try: d=zlib.decompress(d)
        except: d=zlib.decompress(d,-zlib.MAX_WBITS)
    return d.decode("utf-8","ignore")
def items(rss):
    out=[]
    for it in re.findall(r"<item[ >].*?</item>", rss, re.DOTALL|re.I):
        m=re.search(r"<link>\s*(?:<!\[CDATA\[)?\s*(https?://[^<\]\s]+)", it, re.I) or re.search(r"<guid[^>]*>\s*(?:<!\[CDATA\[)?\s*(https?://[^<\]\s]+)", it, re.I)
        if m: out.append(m.group(1))
    return out

report=[]
for src in FEED_CATALOG:
    picked=[]
    for cat in src.categories[:3]:
        try: links=items(fetch(cat.rss_url))
        except Exception as e: continue
        for u in links:
            if re.search(r"-\d{6,}\.(htm|html|chn|epi)|/\d{6,}", u) or u.rstrip("/").count("/")>=4:
                picked.append(u)
        if picked: break
    report.append("#### "+src.name)
    seen=set()
    for art in picked[:3]:
        if art in seen: continue
        seen.add(art)
        try: html=fetch(art)
        except Exception as e:
            report.append("   FAIL %s %r"%(art[:70],e)); continue
        soup=BeautifulSoup(html,"lxml"); body=_article_body_node(soup)
        imgs=extract_images(html,art); vids=extract_videos(html,art)
        scope=body or soup
        raw=[ (im.get("data-src") or im.get("src") or "") for im in scope.find_all("img")]
        raw=[r for r in raw if r and not r.startswith("data:")]
        bn=(body.name+"."+".".join(body.get("class") or [])) if body else "NONE"
        report.append("   url=%s"%art[:90])
        report.append("     body=%s imgs=%d vids=%d raw_body_imgs=%d"%(bn,len(imgs),len(vids),len(raw)))
        # flag suspicious extracted imgs
        for u in imgs:
            tag=""
            if re.search(r"/zoom/\d{1,3}[x_]\d{1,3}/",u): tag="SMALL_ZOOM"
            elif u.rstrip("/").count("/")<=3: tag="SHORT_URL"
            elif any(k in u.lower() for k in ("avatar","logo","icon","/image/","banner")): tag="CHROME?"
            if tag: report.append("       SUSPECT[%s] %s"%(tag,u[:90]))
open("_audit.txt","w",encoding="utf-8").write("\n".join(report))
print("audit done", len(report))
