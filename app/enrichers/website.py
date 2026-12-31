"""Website signal enricher using real browser automation (Playwright Chromium).

Visits only public pages and never attempts to bypass logins, paywalls, or CAPTCHAs.
If a site blocks automated browsers or is unreachable, this returns status='blocked'
or status='error' so the rest of the pipeline keeps running smoothly.
"""

import re
from typing import Any
from urllib.parse import urljoin, urlparse

from app.database import normalize_website

# Simple phrases that strongly indicate a bot challenge, CAPTCHA, or login wall.
BLOCK_PHRASES = [
    "verify you are human",
    "checking your browser",
    "enable javascript and cookies to continue",
    "just a moment...",
    "attention required! | cloudflare",
    "access denied",
    "pardon our interruption",
    "recaptcha",
    "hcaptcha",
    "are you a robot",
]

# Keywords we look for in public navigation links as product maturity clues.
IMPORTANT_LINK_KEYWORDS = ["pricing", "docs", "documentation", "api", "about", "careers", "blog"]


def _clean_text(text: str, max_length: int = 3500) -> str:
    """Collapse extra whitespace and trim text to a reasonable prompt size."""
    collapsed = re.sub(r"\s+", " ", text or "").strip()
    return collapsed[:max_length]


def _detect_block(status_code: int | None, title: str, body_text: str) -> str | None:
    """Return a short reason if the page looks blocked by a login wall or CAPTCHA."""
    if status_code in {401, 403, 429}:
        return f"HTTP {status_code} (access restricted or rate limited)"

    sample = f"{title} {body_text[:1500]}".lower()
    for phrase in BLOCK_PHRASES:
        if phrase in sample:
            return f"Bot challenge or CAPTCHA detected ('{phrase}')"
    return None


def _extract_page_info(page, base_host: str) -> dict[str, Any]:
    """Read title, meta description, visible text, and useful internal links."""
    title = (page.title() or "").strip()

    meta_desc = ""
    meta_el = page.locator('meta[name="description"]').first
    if meta_el.count() > 0:
        meta_desc = (meta_el.get_attribute("content") or "").strip()

    body_text = _clean_text(page.evaluate("() => document.body ? document.body.innerText : ''"))

    # Inspect visible <a> links for clues like Pricing, Docs, About, Careers, Blog.
    raw_links = page.evaluate(
        """() => Array.from(document.querySelectorAll('a[href]')).slice(0, 120).map(a => ({
            text: (a.innerText || '').trim().toLowerCase(),
            href: a.getAttribute('href') || ''
        }))"""
    )

    found_sections: set[str] = set()
    about_url = ""
    for link in raw_links:
        text = link.get("text", "")
        href = link.get("href", "")
        combined = f"{text} {href}".lower()
        for keyword in IMPORTANT_LINK_KEYWORDS:
            if keyword in combined:
                found_sections.add(keyword)
        if not about_url and ("about" in text or "/about" in href.lower()):
            full_url = urljoin(page.url, href)
            if urlparse(full_url).hostname == base_host and full_url.startswith(("http://", "https://")):
                about_url = full_url

    return {
        "title": title,
        "meta_description": meta_desc,
        "body_text": body_text,
        "found_sections": sorted(found_sections),
        "about_url": about_url,
    }


def _scrape_with_browser(url: str, browser, timeout_ms: int) -> dict[str, Any]:
    """Open the URL in an isolated Playwright browser context and extract signals."""
    context = browser.new_context(
        user_agent=(
            "Mozilla/5.0 (compatible; CompanyIntelAgent/1.0; "
            "+https://github.com/company-intelligence-agent)"
        ),
        viewport={"width": 1280, "height": 800},
    )
    page = context.new_page()
    page.set_default_timeout(timeout_ms)

    try:
        response = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        # Short wait lets modern JavaScript pages finish rendering visible text.
        page.wait_for_timeout(1500)

        status_code = response.status if response else None
        final_url = page.url or url
        base_host = urlparse(final_url).hostname or ""

        home = _extract_page_info(page, base_host)
        block_reason = _detect_block(status_code, home["title"], home["body_text"])
        if block_reason:
            return {
                "signal_type": "website",
                "source_url": final_url,
                "status": "blocked",
                "summary": f"Skipped public page: {block_reason}.",
                "raw_text": "",
            }

        if status_code and status_code >= 400:
            return {
                "signal_type": "website",
                "source_url": final_url,
                "status": "error",
                "summary": f"Website returned HTTP {status_code}.",
                "raw_text": "",
            }

        # Visit the public About page if we found one, to get richer context.
        about_text = ""
        if home["about_url"] and home["about_url"] != final_url:
            try:
                about_resp = page.goto(
                    home["about_url"], wait_until="domcontentloaded", timeout=timeout_ms
                )
                page.wait_for_timeout(800)
                about_status = about_resp.status if about_resp else None
                about_title = (page.title() or "").strip()
                candidate_text = _clean_text(
                    page.evaluate("() => document.body ? document.body.innerText : ''"),
                    max_length=1500,
                )
                if not _detect_block(about_status, about_title, candidate_text):
                    about_text = candidate_text
            except Exception:
                # About page is optional — never fail the homepage signal for it.
                about_text = ""

        sections_text = (
            ", ".join(home["found_sections"]) if home["found_sections"] else "none spotted"
        )
        summary_parts = []
        if home["title"]:
            summary_parts.append(f"Title: {home['title']}")
        if home["meta_description"]:
            summary_parts.append(f"Description: {home['meta_description']}")
        summary_parts.append(f"Public sections found: {sections_text}")

        raw_parts = [
            f"Final URL: {final_url}",
            f"Title: {home['title']}",
            f"Meta description: {home['meta_description']}",
            f"Public sections found: {sections_text}",
            f"Homepage text: {home['body_text']}",
        ]
        if about_text:
            raw_parts.append(f"About page ({home['about_url']}): {about_text}")

        return {
            "signal_type": "website",
            "source_url": final_url,
            "status": "ok",
            "summary": " | ".join(summary_parts)[:1000],
            "raw_text": "\n".join(raw_parts)[:6000],
        }
    finally:
        context.close()


def fetch_website_signal(
    website: str,
    browser=None,
    timeout_ms: int = 20000,
) -> dict[str, Any]:
    """Fetch public homepage signals for a company using Playwright Chromium.

    Pass a shared `browser` instance during batch runs to keep memory low.
    """
    clean_url = normalize_website(website)
    if not clean_url:
        return {
            "signal_type": "website",
            "source_url": "",
            "status": "skipped",
            "summary": "No valid website URL provided.",
            "raw_text": "",
        }

    try:
        if browser is not None:
            return _scrape_with_browser(clean_url, browser, timeout_ms)

        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            own_browser = p.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            try:
                return _scrape_with_browser(clean_url, own_browser, timeout_ms)
            finally:
                own_browser.close()
    except Exception as exc:
        short_error = str(exc).splitlines()[0][:200]
        return {
            "signal_type": "website",
            "source_url": clean_url,
            "status": "error",
            "summary": f"Could not load website in browser: {short_error}",
            "raw_text": "",
        }

