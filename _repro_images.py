"""Reproduction: see what images extraction returns for a real VnExpress article."""
from __future__ import annotations

import asyncio

import httpx
import trafilatura
from app.services.extraction_service import extract_images
from bs4 import BeautifulSoup

URL = "https://vnexpress.net/nen-quan-he-bao-nhieu-lan-mot-tuan-5079485.html"


async def main() -> None:
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    async with httpx.AsyncClient(timeout=30.0, headers=headers, follow_redirects=True) as client:
        resp = await client.get(URL)
        resp.raise_for_status()
        html = resp.text
        print("final URL:", resp.url)

    soup = BeautifulSoup(html, "lxml")
    # Page title
    t = soup.find("title")
    print("page <title>:", t.get_text() if t else None)
    og = soup.find("meta", property="og:image")
    print("og:image:", og.get("content") if og else None)
    print("=" * 60)

    # Whole-page extract_images (current behaviour)
    imgs = extract_images(html, base_url=str(URL))
    print(f"WHOLE PAGE extract_images -> {len(imgs)} urls")
    for u in imgs:
        print("   ", u[:110])
    print("=" * 60)

    # Article body region (VnExpress uses <article class="fck_detail"> for body)
    body = soup.select_one("article.fck_detail") or soup.select_one(".fck_detail")
    print("found fck_detail body:", body is not None)
    if body is not None:
        body_imgs = extract_images(str(body), base_url=str(URL))
        print(f"BODY-ONLY extract_images -> {len(body_imgs)} urls")
        for u in body_imgs:
            print("   ", u[:110])
    print("=" * 60)

    # What does trafilatura return as html (with images)?
    extracted_html = trafilatura.extract(
        html, url=str(URL), output_format="html", include_images=True, favor_recall=True
    )
    if extracted_html:
        traf_imgs = extract_images(extracted_html, base_url=str(URL))
        print(f"TRAFILATURA include_images html -> {len(traf_imgs)} urls")
        for u in traf_imgs:
            print("   ", u[:110])


if __name__ == "__main__":
    asyncio.run(main())
