from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urlsplit

_SPACE_RE = re.compile(r"\s+")
_URL_ATTRS = {
    "script": ("src",),
    "link": ("href",),
    "img": ("src", "srcset"),
    "iframe": ("src",),
    "form": ("action",),
    "source": ("src", "srcset"),
    "video": ("src", "poster"),
    "audio": ("src",),
}


@dataclass
class HtmlAnalysis:
    title: str = ""
    title_length: int = 0
    meta_description: str = ""
    meta_description_length: int = 0
    viewport: str | None = None
    lang: str | None = None
    h1_count: int = 0
    h1_texts: list[str] = field(default_factory=list)
    h2_count: int = 0
    images: int = 0
    images_missing_alt: int = 0
    images_empty_alt: int = 0
    links: int = 0
    external_links: int = 0
    inline_scripts: int = 0
    external_scripts: int = 0
    json_ld_blocks: int = 0
    forms: int = 0
    insecure_forms: int = 0
    canonical: str | None = None
    meta_robots: str | None = None
    og_tags: int = 0
    has_doctype: bool = False
    mixed_content: list[str] = field(default_factory=list)
    charset: str | None = None
    has_favicon: bool = False


class _Analyzer(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.result = HtmlAnalysis()
        self._in_title = False
        self._in_h1 = False
        self._title_parts: list[str] = []
        self._h1_parts: list[str] = []
        self._all_urls: list[str] = []

    def handle_decl(self, decl: str) -> None:
        if decl.strip().lower().startswith("doctype html"):
            self.result.has_doctype = True

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key.lower(): (value or "") for key, value in attrs}
        result = self.result

        if tag == "html":
            result.lang = attributes.get("lang") or None
        elif tag == "title":
            self._in_title = True
        elif tag == "meta":
            if attributes.get("charset"):
                result.charset = attributes["charset"]
            name = (attributes.get("name") or attributes.get("property") or "").lower()
            content = attributes.get("content") or ""
            if attributes.get("http-equiv", "").lower() == "content-type" and "charset=" in content:
                result.charset = content.split("charset=", 1)[1].split(";", 1)[0].strip()
            if name == "description":
                result.meta_description = content
            elif name == "viewport":
                result.viewport = content or None
            elif name == "robots":
                result.meta_robots = content or None
            elif name.startswith("og:"):
                result.og_tags += 1
        elif tag == "h1":
            result.h1_count += 1
            self._in_h1 = True
            self._h1_parts = []
        elif tag == "h2":
            result.h2_count += 1
        elif tag == "img":
            result.images += 1
            if "alt" not in attributes:
                result.images_missing_alt += 1
            elif not attributes["alt"].strip():
                result.images_empty_alt += 1
        elif tag == "a":
            result.links += 1
            href = attributes.get("href", "")
            if href.startswith(("http://", "https://")):
                host = urlsplit(href).hostname
                result.external_links += 1
        elif tag == "form":
            result.forms += 1
            action = attributes.get("action", "")
            if action.startswith("http://"):
                result.insecure_forms += 1
        elif tag == "link":
            rel = attributes.get("rel", "").lower()
            if "canonical" in rel:
                result.canonical = attributes.get("href") or None
            if "icon" in rel:
                result.has_favicon = True
        elif tag == "script":
            script_type = attributes.get("type", "").lower()
            if script_type == "application/ld+json":
                result.json_ld_blocks += 1
            if attributes.get("src"):
                result.external_scripts += 1
            else:
                result.inline_scripts += 1

        for attr in _URL_ATTRS.get(tag, ()):
            value = attributes.get(attr, "")
            if not value:
                continue
            for part in value.split(","):
                url = part.strip().split(" ", 1)[0]
                if url.startswith(("http://", "https://")):
                    self._all_urls.append(url)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title" and self._in_title:
            self._in_title = False
            self.result.title = _SPACE_RE.sub(" ", "".join(self._title_parts)).strip()[:300]
            self.result.title_length = len(self.result.title)
        elif tag == "h1" and self._in_h1:
            self._in_h1 = False
            text = _SPACE_RE.sub(" ", "".join(self._h1_parts)).strip()
            if text and len(self.result.h1_texts) < 5:
                self.result.h1_texts.append(text[:160])

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)
        if self._in_h1:
            self._h1_parts.append(data)


def analyze_html(body: bytes | None, encoding: str = "utf-8", *, page_is_https: bool = True) -> HtmlAnalysis:
    if not body:
        return HtmlAnalysis()
    try:
        text = body.decode(encoding or "utf-8", errors="replace")
    except LookupError:
        text = body.decode("utf-8", errors="replace")

    parser = _Analyzer()
    try:
        parser.feed(text)
        parser.close()
    except Exception:  # noqa: BLE001 - malformed HTML must not fail the diagnostic
        pass

    result = parser.result
    result.meta_description = _SPACE_RE.sub(" ", result.meta_description).strip()[:500]
    result.meta_description_length = len(result.meta_description)
    if page_is_https:
        seen: set[str] = set()
        for url in parser._all_urls:
            if url.startswith("http://") and url not in seen:
                seen.add(url)
                if len(result.mixed_content) < 10:
                    result.mixed_content.append(url[:300])
    return result
