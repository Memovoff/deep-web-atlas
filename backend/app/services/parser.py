"""Tolerant HTML parsing with selectolax (DOM facts) and Trafilatura (main text).

All input is untrusted data: nothing is executed or interpreted as code. Links
and metadata come from the fast Lexbor-based selectolax tree; readable body text
comes from Trafilatura with a selectolax fallback for short or unusual pages.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import trafilatura
from selectolax.lexbor import LexborHTMLParser

from .urls import InvalidURL, normalize_url, site_domain

_BINARY_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".svg",
    ".ico",
    ".bmp",
    ".tif",
    ".tiff",
    ".avif",
    ".css",
    ".js",
    ".mjs",
    ".map",
    ".json",
    ".xml",
    ".rss",
    ".atom",
    ".zip",
    ".rar",
    ".7z",
    ".tar",
    ".gz",
    ".bz2",
    ".xz",
    ".exe",
    ".msi",
    ".dmg",
    ".apk",
    ".deb",
    ".rpm",
    ".mp3",
    ".wav",
    ".ogg",
    ".flac",
    ".mp4",
    ".webm",
    ".mkv",
    ".avi",
    ".mov",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".eot",
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
}

_BOILERPLATE_SELECTORS = ("script", "style", "noscript", "template", "svg", "canvas", "iframe")
_SPACE_RE = re.compile(r"[^\S\n]+")
_BLANK_LINES_RE = re.compile(r"\n{2,}")
MAX_TEXT_LENGTH = 30_000


@dataclass(frozen=True)
class ParsedLink:
    url: str
    anchor: str
    is_external: bool


@dataclass
class ParsedPage:
    title: str
    description: str
    text: str
    language: str | None = None
    canonical_url: str | None = None
    links: list[ParsedLink] = field(default_factory=list)
    meta: dict[str, str] = field(default_factory=dict)

    @property
    def excerpt(self) -> str:
        return self.text[:4000]

    @property
    def word_count(self) -> int:
        return len(self.text.split())

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


def clean_text(value: str | None, *, limit: int | None = None) -> str:
    """Collapse all whitespace; drop control characters."""
    if not value:
        return ""
    printable = "".join(ch for ch in value if ch == "\n" or ord(ch) >= 32)
    cleaned = _SPACE_RE.sub(" ", printable.replace("\r", "\n")).replace("\n", " ").strip()
    if limit is not None and len(cleaned) > limit:
        return cleaned[: limit - 1].rstrip() + "…"
    return cleaned


def _normalize_body_text(value: str | None) -> str:
    if not value:
        return ""
    printable = "".join(ch for ch in value if ch == "\n" or ord(ch) >= 32)
    lines = []
    for raw_line in printable.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = _SPACE_RE.sub(" ", raw_line).strip()
        if line:
            lines.append(line)
    return _BLANK_LINES_RE.sub("\n\n", "\n".join(lines)).strip()


def _path_has_binary_extension(path: str) -> bool:
    lowered = path.lower()
    last = lowered.rsplit("/", 1)[-1]
    if "." not in last:
        return False
    return any(last.endswith(ext) for ext in _BINARY_EXTENSIONS)


def _extract_links(tree: LexborHTMLParser, final_url: str, max_links: int) -> list[ParsedLink]:
    source_site = site_domain(final_url)
    seen: set[str] = set()
    links: list[ParsedLink] = []
    for anchor_node in tree.css("a"):
        href = anchor_node.attributes.get("href")
        if not isinstance(href, str):
            continue
        href = href.strip()
        if not href or href.startswith("#"):
            continue
        lowered = href.lower()
        if lowered.startswith(("mailto:", "tel:", "javascript:", "data:", "blob:", "about:")):
            continue
        try:
            normalized = normalize_url(href, base=final_url)
        except InvalidURL:
            continue
        if normalized == final_url or normalized in seen:
            continue
        if _path_has_binary_extension(normalized.split("?", 1)[0]):
            continue
        try:
            anchor = clean_text(anchor_node.text(separator=" ", strip=True), limit=200)
        except Exception:
            anchor = ""
        if not anchor:
            title_attr = anchor_node.attributes.get("title")
            if isinstance(title_attr, str):
                anchor = clean_text(title_attr, limit=200)
        if not anchor:
            anchor = normalized
        seen.add(normalized)
        try:
            external = site_domain(normalized) != source_site
        except InvalidURL:
            external = True
        links.append(ParsedLink(url=normalized, anchor=anchor, is_external=external))
        if len(links) >= max_links:
            break
    return links


def _extract_meta(tree: LexborHTMLParser) -> dict[str, str]:
    """Collect name/property meta tags, with first occurrence winning."""
    result: dict[str, str] = {}
    for node in tree.css("meta"):
        content = node.attributes.get("content")
        if not isinstance(content, str):
            continue
        name = (node.attributes.get("name") or "").strip().lower()
        prop = (node.attributes.get("property") or "").strip().lower()
        key = name or prop
        if key and key not in result:
            result[key] = clean_text(content)
    return result


def _extract_canonical(tree: LexborHTMLParser, final_url: str) -> str | None:
    for node in tree.css("link"):
        rel = (node.attributes.get("rel") or "").lower().split()
        if "canonical" not in rel:
            continue
        href = node.attributes.get("href")
        if isinstance(href, str):
            try:
                return normalize_url(href, base=final_url)
            except InvalidURL:
                return None
    return None


def _trafilatura_text(html: str, final_url: str) -> str:
    try:
        extracted = trafilatura.extract(
            html,
            url=final_url,
            include_comments=False,
            include_tables=True,
            include_links=False,
            include_images=False,
            output_format="txt",
            favor_recall=True,
            deduplicate=False,
        )
    except Exception:
        return ""
    return _normalize_body_text(extracted) if extracted else ""


def _selectolax_body_text(tree: LexborHTMLParser) -> str:
    for selector in _BOILERPLATE_SELECTORS:
        for node in tree.css(selector):
            node.decompose()
    candidates = tree.css("main") + tree.css("article")
    best_text = ""
    for node in candidates:
        candidate = _normalize_body_text(node.text(separator="\n", strip=True))
        if len(candidate) > len(best_text):
            best_text = candidate
    if len(best_text) < 200:
        body = tree.body
        if body is not None:
            body_text = _normalize_body_text(body.text(separator="\n", strip=True))
            if len(body_text) > len(best_text):
                best_text = body_text
    return best_text


def parse_html(html: str, final_url: str, *, max_links: int = 60) -> ParsedPage:
    """Extract factual page metadata, readable text and discoverable links."""
    source = html or ""
    tree = LexborHTMLParser(source)
    meta_tags = _extract_meta(tree)

    title = ""
    title_node = tree.css_first("title")
    if title_node is not None:
        title = clean_text(title_node.text(separator=" ", strip=True), limit=300)
    if not title:
        title = clean_text(meta_tags.get("og:title"), limit=300)
    if not title:
        h1 = tree.css_first("h1")
        if h1 is not None:
            title = clean_text(h1.text(separator=" ", strip=True), limit=300)

    description = clean_text(meta_tags.get("description"), limit=500)
    if not description:
        description = clean_text(meta_tags.get("og:description"), limit=500)

    language: str | None = None
    html_node = tree.css_first("html")
    if html_node is not None:
        lang = html_node.attributes.get("lang")
        if isinstance(lang, str) and lang.strip():
            language = clean_text(lang, limit=24)

    canonical_url = _extract_canonical(tree, final_url)
    links = _extract_links(tree, final_url, max_links)
    meta: dict[str, str] = {}
    for target, keys in (
        ("site_name", ("og:site_name",)),
        ("og_type", ("og:type",)),
        ("author", ("author",)),
        ("published_time", ("article:published_time",)),
        ("robots", ("robots",)),
    ):
        for key in keys:
            value = meta_tags.get(key)
            if value:
                meta[target] = clean_text(value, limit=200)
                break

    text = _trafilatura_text(source, final_url)
    if len(text) < 80:
        fallback = _selectolax_body_text(tree)
        if len(fallback) > len(text):
            text = fallback
    text = text[:MAX_TEXT_LENGTH]

    if not description and text:
        description = clean_text(text, limit=260)
    if not title:
        try:
            title = urlsplit(final_url).hostname or final_url
        except ValueError:
            title = final_url

    return ParsedPage(
        title=title,
        description=description,
        text=text,
        language=language,
        canonical_url=canonical_url,
        links=links,
        meta=meta,
    )
