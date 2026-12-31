"""Probe trafilatura image handling (throwaway)."""
import trafilatura

HTML = """
<html><head><title>T</title></head><body>
<header><img src="https://site/logo.png"></header>
<nav><img src="https://site/icon.svg"></nav>
<article>
  <h1>Real headline about something important</h1>
  <p>First paragraph of the real article body that is long enough to be content and pass thresholds without trouble at all here.</p>
  <figure><img src="data:image/gif;base64,AAAA" data-src="https://cdn/real-photo-1.jpg" width="1200" height="800"></figure>
  <p>Second paragraph continues the story with more detail and context so the extractor keeps it in the main body region.</p>
  <figure><img src="https://cdn/thumb_w/200/real-photo-2.jpg" data-original="https://cdn/real-photo-2.jpg"></figure>
  <p>Third and final paragraph wraps up the article nicely with a conclusion sentence for good measure indeed.</p>
</article>
<aside class="related"><img src="https://cdn/related-other-article.jpg"><img src="https://cdn/sidebar-ad.jpg"></aside>
<footer><img src="https://site/footer-badge.png"></footer>
</body></html>
"""

print("=== output_format=html, include_images=True ===")
out = trafilatura.extract(
    HTML, output_format="html", include_images=True, favor_recall=True
)
print(out)

print("\n=== bare_extraction with_metadata image field ===")
doc = trafilatura.bare_extraction(HTML, with_metadata=True, favor_recall=True)
print("type:", type(doc))
print("image:", getattr(doc, "image", None))
print("text snippet:", (getattr(doc, "text", "") or "")[:120])
