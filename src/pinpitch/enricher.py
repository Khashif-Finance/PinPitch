"""SSRF-safe website crawler and contact/offerings extractor.

Fetches homepage + up to 2 high-signal internal pages (About, Products/Services, Contact)
over TLS-verified HTTPX, with an optional shared Playwright browser fallback for JS-only sites.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
import threading
from html.parser import HTMLParser
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

import httpx

logger = logging.getLogger(__name__)

MAX_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MB cap per page

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")

JUNK_EXTENSIONS = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".css",
    ".js",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
    ".ico",
    ".pdf",
    ".mp4",
    ".zip",
)

JUNK_EMAIL_DOMAINS = (
    "sentry.io",
    "wixpress.com",
    "example.com",
    "domain.com",
    "yourdomain.com",
    "email.com",
    "w3.org",
    "schema.org",
    "wordpress.org",
    "cloudflare.com",
    "jquery.com",
    "gstatic.com",
)

SOCIAL_PATTERNS = {
    "LinkedIn": re.compile(r"https?://(?:www\.)?linkedin\.com/(?:company|in)/[a-zA-Z0-9._/-]+", re.IGNORECASE),
    "Instagram": re.compile(r"https?://(?:www\.)?instagram\.com/[a-zA-Z0-9._/-]+", re.IGNORECASE),
    "Facebook": re.compile(r"https?://(?:www\.)?facebook\.com/[a-zA-Z0-9._/-]+", re.IGNORECASE),
    "X": re.compile(r"https?://(?:www\.)?(?:twitter|x)\.com/[a-zA-Z0-9._/-]+", re.IGNORECASE),
    "YouTube": re.compile(r"https?://(?:www\.)?youtube\.com/(?:@|channel/|c/)[a-zA-Z0-9._/-]+", re.IGNORECASE),
    "GitHub": re.compile(r"https?://(?:www\.)?github\.com/[a-zA-Z0-9._-]+", re.IGNORECASE),
}

TRUST_SIGNAL_PATTERNS = {
    "ISO 9001": re.compile(r"\bISO[\s:-]*9001\b", re.IGNORECASE),
    "ISO 13485": re.compile(r"\bISO[\s:-]*13485\b", re.IGNORECASE),
    "ISO 27001": re.compile(r"\bISO[\s:-]*27001\b", re.IGNORECASE),
    "SOC 2": re.compile(r"\bSOC\s*2\b", re.IGNORECASE),
    "CE Certified": re.compile(r"\bCE\s+(?:Mark(?:ed|ing)?|Certif(?:ied|icate))\b", re.IGNORECASE),
    "FDA Registered": re.compile(r"\bFDA(?:\s+Registered|\s+Approved|\s+Cleared)?\b", re.IGNORECASE),
    "HIPAA": re.compile(r"\bHIPAA\b", re.IGNORECASE),
    "GMP": re.compile(r"\bc?GMP\b", re.IGNORECASE),
    "B Corp": re.compile(r"\bB\s*Corp\b", re.IGNORECASE),
}

SKIP_HEADING_TERMS = (
    "welcome",
    "contact",
    "about",
    "home",
    "menu",
    "links",
    "newsletter",
    "subscribe",
    "copyright",
    "all rights",
    "follow us",
    "privacy",
    "terms",
    "cookie",
    "get in touch",
    "testimonial",
)


class _PageParser(HTMLParser):
    """Zero-dependency HTML text & link extractor."""

    def __init__(self) -> None:
        super().__init__()
        self._in_title = False
        self._in_heading = False
        self._skip_depth = 0
        self.title_parts: list[str] = []
        self.meta_desc: str = ""
        self.headings: list[str] = []
        self.links: list[str] = []
        self.mailto_emails: list[str] = []
        self.text_chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t in ("script", "style", "noscript", "svg", "path", "iframe", "template"):
            self._skip_depth += 1
            return
        if t == "title":
            self._in_title = True
        elif t in ("h1", "h2", "h3"):
            self._in_heading = True
        elif t == "meta":
            name = (attr_map.get("name") or attr_map.get("property") or "").lower()
            if name in ("description", "og:description", "twitter:description") and not self.meta_desc:
                self.meta_desc = attr_map.get("content", "").strip()
        elif t == "a":
            href = attr_map.get("href", "").strip()
            if href:
                if href.lower().startswith("mailto:"):
                    email = unquote(href[7:].split("?")[0]).strip()
                    if email:
                        self.mailto_emails.append(email)
                else:
                    self.links.append(href)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript", "svg", "path", "iframe", "template") and self._skip_depth > 0:
            self._skip_depth -= 1
        elif t == "title":
            self._in_title = False
        elif t in ("h1", "h2", "h3"):
            self._in_heading = False

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        cleaned = re.sub(r"\s+", " ", data).strip()
        if not cleaned:
            return
        if self._in_title:
            self.title_parts.append(cleaned)
        if self._in_heading and len(cleaned) <= 90:
            self.headings.append(cleaned)
        if len(cleaned) > 2:
            self.text_chunks.append(cleaned)


def normalize_url(raw_url: str) -> str:
    url = (raw_url or "").strip()
    if not url:
        return ""
    if not re.match(r"^https?://", url, re.IGNORECASE):
        url = "https://" + url
    return url


def is_safe_public_url(url: str) -> bool:
    """Validate that a URL uses http(s) and resolves only to public, non-internal IPs (SSRF guard)."""
    try:
        parsed = urlparse(url)
        if parsed.scheme.lower() not in ("http", "https"):
            return False
        host = (parsed.hostname or "").strip().lower()
        if not host or host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
            return False

        # Direct IP literal check
        try:
            ip_obj = ipaddress.ip_address(host)
            return ip_obj.is_global
        except ValueError:
            pass

        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        if not infos:
            return False
        for info in infos:
            ip_str = info[4][0]
            ip_obj = ipaddress.ip_address(ip_str)
            if not ip_obj.is_global:
                return False
        return True
    except Exception:
        return False


class SharedPlaywrightRenderer:
    """Thread-safe shared headless browser used only as a fallback for JS-rendered sites."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pw: Any = None
        self._browser: Any = None
        self._unavailable = False

    def fetch_html(self, url: str) -> str:
        if self._unavailable or not is_safe_public_url(url):
            return ""
        with self._lock:
            if self._browser is None:
                try:
                    from playwright.sync_api import sync_playwright

                    self._pw = sync_playwright().start()
                    self._browser = self._pw.chromium.launch(
                        headless=True,
                        args=["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"],
                    )
                except Exception as exc:
                    logger.debug("Playwright fallback unavailable: %s", exc)
                    self._unavailable = True
                    return ""

            context = None
            try:
                context = self._browser.new_context(
                    user_agent="PinPitchBot/0.1 (Compatible; +https://github.com/pinpitch)"
                )
                page = context.new_page()
                page.goto(url, timeout=14000, wait_until="domcontentloaded")
                page.wait_for_timeout(1800)
                return page.content() or ""
            except Exception as exc:
                logger.debug("Playwright fallback failed for %s: %s", url, exc)
                return ""
            finally:
                if context is not None:
                    try:
                        context.close()
                    except Exception:
                        pass

    def close(self) -> None:
        with self._lock:
            if self._browser is not None:
                try:
                    self._browser.close()
                except Exception:
                    pass
                self._browser = None
            if self._pw is not None:
                try:
                    self._pw.stop()
                except Exception:
                    pass
                self._pw = None


class WebsiteEnricher:
    """Crawls a public business website safely to extract emails, socials, and a clean text digest."""

    def __init__(
        self,
        domain_terms: list[str] | None = None,
        renderer: SharedPlaywrightRenderer | None = None,
        http_client: httpx.Client | None = None,
        skip_dns_guard: bool = False,
    ):
        self.domain_terms = domain_terms or []
        self.renderer = renderer
        self._injected_client = http_client
        self._skip_dns_guard = skip_dns_guard

    def _safe_get(self, client: httpx.Client, url: str) -> str:
        if not self._skip_dns_guard and not is_safe_public_url(url):
            logger.debug("Blocked non-public URL: %s", url)
            return ""
        try:
            with client.stream("GET", url) as resp:
                if resp.status_code != 200:
                    return ""
                ctype = (resp.headers.get("content-type") or "").lower()
                if ctype and "html" not in ctype and "text/" not in ctype:
                    return ""
                if not self._skip_dns_guard and not is_safe_public_url(str(resp.url)):
                    return ""
                chunks: list[bytes] = []
                total = 0
                for chunk in resp.iter_bytes():
                    total += len(chunk)
                    if total > MAX_RESPONSE_BYTES:
                        break
                    chunks.append(chunk)
                return b"".join(chunks).decode(resp.encoding or "utf-8", errors="replace")
        except Exception as exc:
            logger.debug("HTTP fetch failed for %s: %s", url, exc)
            return ""

    def crawl(self, raw_url: str) -> dict[str, Any]:
        result: dict[str, Any] = {
            "email": "",
            "socials": "",
            "site_title": "",
            "site_summary": "",
            "offerings": "",
            "signals": "",
            "site_crawled": 1,
        }
        url = normalize_url(raw_url)
        if not url or "google.com" in urlparse(url).netloc.lower():
            return result

        client = self._injected_client or httpx.Client(
            timeout=httpx.Timeout(connect=5.0, read=10.0, write=5.0, pool=5.0),
            follow_redirects=True,
            max_redirects=5,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; PinPitch/0.1; +https://github.com/pinpitch)",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        should_close = self._injected_client is None

        raw_pages: list[str] = []
        titles: list[str] = []
        metas: list[str] = []
        headings: list[str] = []
        texts: list[str] = []
        mailto_emails: list[str] = []
        internal_links: list[str] = []

        def _parse(html_str: str) -> None:
            parser = _PageParser()
            try:
                parser.feed(html_str)
            except Exception:
                return
            if parser.title_parts:
                titles.append(" ".join(parser.title_parts))
            if parser.meta_desc:
                metas.append(parser.meta_desc)
            headings.extend(parser.headings[:25])
            mailto_emails.extend(parser.mailto_emails)
            internal_links.extend(parser.links)
            joined = " ".join(parser.text_chunks)
            if joined:
                texts.append(joined[:3500])

        try:
            home_html = self._safe_get(client, url)
            if home_html:
                raw_pages.append(home_html)
                _parse(home_html)

            # Optional shared-browser fallback for JS-only sites
            if self.renderer and sum(len(t) for t in texts) < 160:
                pw_html = self.renderer.fetch_html(url)
                if pw_html:
                    raw_pages.append(pw_html)
                    _parse(pw_html)

            # Follow up to 2 high-value internal pages
            base_host = urlparse(url).netloc.lower().removeprefix("www.")
            seen = {url.rstrip("/")}
            subpages: list[str] = []

            for href in internal_links:
                full = urljoin(url, href).split("#")[0].rstrip("/")
                parsed_sub = urlparse(full)
                if parsed_sub.netloc.lower().removeprefix("www.") != base_host or full in seen:
                    continue
                if any(full.lower().endswith(ext) for ext in JUNK_EXTENSIONS):
                    continue
                path_l = parsed_sub.path.lower()
                if any(
                    k in path_l
                    for k in ("about", "product", "service", "solution", "catalog", "contact", "company")
                ):
                    seen.add(full)
                    subpages.append(full)
                    if len(subpages) >= 2:
                        break

            for sub_url in subpages:
                sub_html = self._safe_get(client, sub_url)
                if sub_html:
                    raw_pages.append(sub_html)
                    _parse(sub_html)
        finally:
            if should_close:
                client.close()

        full_html = "\n".join(raw_pages)
        full_text = " ".join(titles + metas + headings + texts)

        # 1. Emails (prioritized)
        result["email"] = self._extract_emails(mailto_emails, full_html)

        # 2. Socials
        socials = [name for name, pat in SOCIAL_PATTERNS.items() if pat.search(full_html)]
        result["socials"] = ", ".join(socials)

        # 3. Trust / quality signals
        signals = [
            name
            for name, pat in TRUST_SIGNAL_PATTERNS.items()
            if pat.search(full_text) or pat.search(full_html)
        ]
        result["signals"] = ", ".join(signals)

        # 4. Offerings / Products (preset terms + clean headings)
        offerings: list[str] = []
        for term in self.domain_terms:
            if re.search(r"\b" + re.escape(term) + r"\b", full_text, re.IGNORECASE):
                if term not in offerings:
                    offerings.append(term)
        if len(offerings) < 5:
            for h in headings:
                h_clean = h.strip()
                if 4 <= len(h_clean) <= 48 and not any(s in h_clean.lower() for s in SKIP_HEADING_TERMS):
                    if h_clean not in offerings:
                        offerings.append(h_clean)
                        if len(offerings) >= 6:
                            break
        result["offerings"] = ", ".join(offerings[:6])

        # 5. Clean site title & AI digest
        if titles:
            result["site_title"] = titles[0][:140]

        digest_parts: list[str] = []
        if result["site_title"]:
            digest_parts.append(f"Title: {result['site_title']}")
        if metas:
            digest_parts.append(f"Description: {metas[0]}")
        if headings:
            uniq_headings = list(dict.fromkeys(headings))[:10]
            digest_parts.append("Headings: " + " | ".join(uniq_headings))
        if texts:
            excerpt = re.sub(r"\s+", " ", " ".join(texts)).strip()[:1400]
            digest_parts.append(f"Excerpt: {excerpt}")

        result["site_summary"] = "\n".join(digest_parts)[:2200]
        return result

    @staticmethod
    def _extract_emails(mailto_candidates: list[str], html_corpus: str) -> str:
        raw = set(mailto_candidates + EMAIL_RE.findall(html_corpus))
        cleaned: list[str] = []
        for em in raw:
            e = em.strip().lower().rstrip(".")
            if len(e) < 6 or len(e) > 65:
                continue
            if any(e.endswith(ext) for ext in JUNK_EXTENSIONS):
                continue
            if any(dom in e for dom in JUNK_EMAIL_DOMAINS):
                continue
            cleaned.append(e)

        def _priority(addr: str) -> int:
            prefix = addr.split("@")[0]
            if any(k in prefix for k in ("sales", "export", "business", "hello", "growth")):
                return 0
            if any(k in prefix for k in ("info", "contact", "team", "office")):
                return 1
            if any(k in prefix for k in ("founder", "ceo", "director", "owner")):
                return 2
            return 3

        ordered = sorted(set(cleaned), key=_priority)
        return ", ".join(ordered[:3])
