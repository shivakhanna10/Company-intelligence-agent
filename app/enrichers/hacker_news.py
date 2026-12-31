"""Hacker News public search signal using the free Algolia API (no key needed).

Provides an independent third-party signal showing whether the tech community
has discussed, launched, or upvoted the company.
"""

from typing import Any
from urllib.parse import urlparse

import requests

HN_SEARCH_URL = "https://hn.algolia.com/api/v1/search"


def _extract_domain(website: str) -> str:
    """Return bare domain like 'linear.app' if available."""
    if not website:
        return ""
    host = (urlparse(website).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def fetch_hacker_news_signal(
    company_name: str,
    website: str = "",
    timeout_seconds: int = 12,
) -> dict[str, Any]:
    """Search public Hacker News stories mentioning the company name or domain."""
    clean_name = (company_name or "").strip()
    if not clean_name:
        return {
            "signal_type": "hacker_news",
            "source_url": "",
            "status": "skipped",
            "summary": "No company name provided.",
            "raw_text": "",
        }

    domain = _extract_domain(website)
    # Quoted phrase keeps results focused on the actual company name.
    query = f'"{clean_name}"'
    search_page_url = f"https://hn.algolia.com/?q={requests.utils.quote(clean_name)}"

    try:
        resp = requests.get(
            HN_SEARCH_URL,
            params={"query": query, "tags": "story", "hitsPerPage": 5},
            timeout=timeout_seconds,
        )
        if resp.status_code != 200:
            return {
                "signal_type": "hacker_news",
                "source_url": search_page_url,
                "status": "error",
                "summary": f"Hacker News API returned HTTP {resp.status_code}.",
                "raw_text": "",
            }

        data = resp.json()
        hits = data.get("hits", [])
        name_lower = clean_name.lower()

        matched_lines: list[str] = []
        top_url = search_page_url
        for hit in hits:
            title = (hit.get("title") or "").strip()
            story_url = (hit.get("url") or "").strip()
            object_id = hit.get("objectID", "")
            points = hit.get("points") or 0
            comments = hit.get("num_comments") or 0
            created = (hit.get("created_at") or "")[:10]

            # Basic relevance check so we only keep real mentions.
            title_or_url = f"{title} {story_url}".lower()
            if name_lower not in title_or_url and (not domain or domain not in title_or_url):
                continue

            hn_link = (
                f"https://news.ycombinator.com/item?id={object_id}" if object_id else story_url
            )
            if top_url == search_page_url and hn_link:
                top_url = hn_link

            matched_lines.append(
                f"- {title} ({points} pts, {comments} comments, {created}) -> {hn_link}"
            )

        if not matched_lines:
            return {
                "signal_type": "hacker_news",
                "source_url": search_page_url,
                "status": "ok",
                "summary": f"No relevant Hacker News stories found for '{clean_name}'.",
                "raw_text": (
                    f"Searched Hacker News stories for {query}. "
                    "0 matching community stories were found."
                ),
            }

        return {
            "signal_type": "hacker_news",
            "source_url": top_url,
            "status": "ok",
            "summary": (
                f"Found {len(matched_lines)} Hacker News story/stories mentioning '{clean_name}'."
            ),
            "raw_text": "Relevant Hacker News stories:\n" + "\n".join(matched_lines),
        }
    except Exception as exc:
        short_error = str(exc).splitlines()[0][:200]
        return {
            "signal_type": "hacker_news",
            "source_url": search_page_url,
            "status": "error",
            "summary": f"Hacker News lookup failed: {short_error}",
            "raw_text": "",
        }

