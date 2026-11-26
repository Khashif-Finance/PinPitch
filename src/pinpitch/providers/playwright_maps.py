"""Keyless Google Maps scraper powered by Playwright (optional extra).

Install via:
    pip install "pinpitch[browser]"
    playwright install chromium
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Iterator
from urllib.parse import quote_plus, unquote

from pinpitch.providers.base import BaseMapProvider, MapPlace, ProviderError

logger = logging.getLogger(__name__)

PHONE_FALLBACK_RE = re.compile(r"(\+?\d[\d\s().-]{7,18}\d)")


class PlaywrightMapsProvider(BaseMapProvider):
    """Extracts business listings directly from Google Maps via headless Chromium."""

    name = "playwright"

    def __init__(self, headless: bool = True):
        self.headless = headless

    @staticmethod
    def is_available() -> bool:
        try:
            import playwright.sync_api  # noqa: F401

            return True
        except ImportError:
            return False

    def search(
        self,
        query: str,
        location: str = "",
        lat: float | None = None,
        lng: float | None = None,
        radius_km: float = 10.0,
        limit: int = 20,
        stop_event: threading.Event | None = None,
        on_status: Callable[[str], None] | None = None,
    ) -> Iterator[MapPlace]:
        try:
            from playwright.sync_api import TimeoutError as PlaywrightTimeout
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise ProviderError(
                "Playwright is not installed. Run `pip install \"pinpitch[browser]\" && playwright install chromium`, "
                "or switch source to Google Places API."
            ) from exc

        search_query = query.strip()
        if location.strip() and location.strip().lower() not in search_query.lower():
            search_query = f"{search_query} {location.strip()}"

        zoom = self._radius_to_zoom(radius_km)
        encoded_q = quote_plus(search_query)
        if lat is not None and lng is not None:
            search_url = f"https://www.google.com/maps/search/{encoded_q}/@{lat},{lng},{zoom}z?hl=en"
        else:
            search_url = f"https://www.google.com/maps/search/{encoded_q}?hl=en"

        if on_status:
            on_status(f"Launching Playwright browser for '{search_query}'...")

        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(
                    headless=self.headless,
                    args=[
                        "--disable-blink-features=AutomationControlled",
                        "--no-sandbox",
                        "--disable-gpu",
                        "--disable-dev-shm-usage",
                    ],
                )
            except Exception as exc:
                raise ProviderError(
                    f"Failed to launch Chromium ({exc}). Run `playwright install chromium`."
                ) from exc

            context = browser.new_context(
                viewport={"width": 1400, "height": 900},
                locale="en-US",
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
                ),
            )
            page = context.new_page()

            try:
                page.goto(search_url, timeout=60000, wait_until="domcontentloaded")
                self._dismiss_consent(page)
                page.wait_for_timeout(2200)

                # Direct single-result page
                if page.locator("div[role='main']").count() > 0 and page.locator("div[role='feed']").count() == 0:
                    single = self._extract_side_panel(page, fallback_lat=lat or 0.0, fallback_lng=lng or 0.0)
                    if single:
                        yield single
                    return

                feed_sel = "div[role='feed']"
                try:
                    page.wait_for_selector(feed_sel, timeout=12000)
                except PlaywrightTimeout:
                    sbox = page.locator("input#searchboxinput")
                    if sbox.count() > 0 and sbox.is_visible():
                        sbox.fill(search_query)
                        sbox.press("Enter")
                        page.wait_for_selector(feed_sel, timeout=10000)
                    else:
                        if on_status:
                            on_status("No listings found on Google Maps for this search.")
                        return

                seen_cards: set[str] = set()
                collected = 0
                stagnant_scrolls = 0

                while collected < limit:
                    if stop_event and stop_event.is_set():
                        break

                    cards = page.locator("div[role='feed'] div.Nv2PK").all()
                    target_card = None
                    card_title = ""

                    for card in cards:
                        try:
                            name_el = card.locator(".qBF1Pd").first
                            title = (
                                name_el.inner_text().strip()
                                if name_el.count() > 0
                                else (card.locator("a.hfpxzc").first.get_attribute("aria-label") or "").strip()
                            )
                            anchor = card.locator("a.hfpxzc").first
                            href = anchor.get_attribute("href") if anchor.count() > 0 else ""
                            card_id = href or title
                            if card_id and card_id not in seen_cards and title.lower() not in {"", "results", "search"}:
                                seen_cards.add(card_id)
                                target_card = card
                                card_title = title
                                break
                        except Exception:
                            continue

                    if target_card is None:
                        try:
                            page.locator(feed_sel).evaluate("el => el.scrollBy(0, 3200)")
                        except Exception:
                            page.mouse.move(250, 400)
                            page.mouse.wheel(0, 3200)
                        page.wait_for_timeout(1500)

                        try:
                            if page.get_by_text("You've reached the end of the list").is_visible():
                                break
                        except Exception:
                            pass

                        stagnant_scrolls += 1
                        if stagnant_scrolls >= 6:
                            break
                        continue

                    stagnant_scrolls = 0
                    card_hints = self._extract_card_hints(target_card)

                    try:
                        anchor = target_card.locator("a.hfpxzc").first
                        if anchor.count() > 0:
                            anchor.scroll_into_view_if_needed(timeout=2000)
                            anchor.click(force=True, timeout=2500)
                        else:
                            target_card.click(force=True, timeout=2500)
                        page.wait_for_selector("div[role='main']", timeout=4000)
                        page.wait_for_timeout(950)
                    except Exception:
                        page.wait_for_timeout(1100)

                    place = self._extract_side_panel(
                        page,
                        default_name=card_title,
                        hints=card_hints,
                        fallback_lat=lat or 0.0,
                        fallback_lng=lng or 0.0,
                    )
                    if place:
                        collected += 1
                        yield place
            finally:
                browser.close()

    @staticmethod
    def _radius_to_zoom(radius_km: float) -> int:
        if radius_km <= 2.5:
            return 15
        if radius_km <= 6.0:
            return 14
        if radius_km <= 15.0:
            return 13
        if radius_km <= 35.0:
            return 12
        return 10

    @staticmethod
    def _dismiss_consent(page) -> None:
        for label in ("Accept all", "Agree", "I agree", "Accept"):
            try:
                btn = page.get_by_role("button", name=label)
                if btn.is_visible(timeout=1000):
                    btn.click()
                    time.sleep(0.6)
                    return
            except Exception:
                pass

    @staticmethod
    def _extract_card_hints(card) -> dict[str, str | int]:
        hints: dict[str, str | int] = {}
        try:
            web_btn = card.locator("a[data-value='Website'], a[aria-label*='website' i]").first
            if web_btn.count() > 0:
                href = web_btn.get_attribute("href") or ""
                if href and "google.com" not in href:
                    hints["website"] = href.strip()

            rating_el = card.locator("span.MW4etd").first
            if rating_el.count() > 0:
                hints["rating"] = rating_el.inner_text().strip()

            rev_el = card.locator("span.UY7F9").first
            if rev_el.count() > 0:
                digits = re.sub(r"\D", "", rev_el.inner_text())
                if digits:
                    hints["reviews_count"] = int(digits)
        except Exception:
            pass
        return hints

    @staticmethod
    def _extract_side_panel(
        page,
        default_name: str = "",
        hints: dict[str, str | int] | None = None,
        fallback_lat: float = 0.0,
        fallback_lng: float = 0.0,
    ) -> MapPlace | None:
        hints = hints or {}
        panel = page.locator("div[role='main']").first
        if panel.count() == 0:
            return None

        name = default_name.strip()
        if not name or name.lower() in {"results", "search"}:
            try:
                h1 = panel.locator("h1").first
                if h1.count() > 0:
                    name = h1.inner_text().strip()
            except Exception:
                pass
        if not name or name.lower() in {"results", "search"}:
            return None

        category = ""
        try:
            cat_btn = panel.locator("button.DkEaL").first
            if cat_btn.count() > 0:
                category = cat_btn.inner_text().strip()
        except Exception:
            pass

        website = str(hints.get("website") or "")
        if not website:
            try:
                web_btn = panel.locator(
                    "a[data-item-id='authority'], a[data-tooltip*='website' i], a[aria-label*='website' i]"
                ).first
                if web_btn.count() > 0:
                    website = (web_btn.get_attribute("href") or "").strip()
            except Exception:
                pass
        if website and "google.com/url?q=" in website:
            m = re.search(r"url\?q=([^&]+)", website)
            if m:
                website = unquote(m.group(1))

        phone = ""
        try:
            phone_btn = panel.locator(
                "button[data-item-id^='phone'], button[aria-label*='Phone:' i]"
            ).first
            if phone_btn.count() > 0:
                lbl = phone_btn.get_attribute("aria-label") or ""
                phone = re.sub(r"^Phone:\s*", "", lbl, flags=re.IGNORECASE).strip()
        except Exception:
            pass

        address = ""
        try:
            addr_btn = panel.locator(
                "button[data-item-id='address'], button[aria-label*='Address:' i]"
            ).first
            if addr_btn.count() > 0:
                lbl = addr_btn.get_attribute("aria-label") or ""
                address = re.sub(r"^Address:\s*", "", lbl, flags=re.IGNORECASE).strip()
        except Exception:
            pass

        lat, lng = fallback_lat, fallback_lng
        place_id = ""
        try:
            cur_url = page.url
            coord_m = re.search(r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)", cur_url)
            if coord_m:
                lat, lng = float(coord_m.group(1)), float(coord_m.group(2))
            cid_m = re.search(r"(0x[0-9a-f]+:0x[0-9a-f]+)", cur_url, re.IGNORECASE)
            if cid_m:
                place_id = cid_m.group(1)
        except Exception:
            pass

        return MapPlace(
            place_id=place_id,
            source="playwright",
            name=name,
            category=category,
            address=address,
            phone=phone,
            website=website,
            rating=str(hints.get("rating") or ""),
            reviews_count=int(hints.get("reviews_count") or 0),
            latitude=lat,
            longitude=lng,
        )
