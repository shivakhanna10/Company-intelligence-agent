"""GitHub public repository signal using GitHub's free REST API.

Checks whether a company has visible open-source or developer footprint
(repositories, stars, primary language, and recent activity).
"""

from typing import Any

import requests

GITHUB_SEARCH_URL = "https://api.github.com/search/repositories"


def fetch_github_signal(
    company_name: str,
    github_token: str = "",
    timeout_seconds: int = 12,
) -> dict[str, Any]:
    """Search public GitHub repositories matching the company name."""
    clean_name = (company_name or "").strip()
    if not clean_name:
        return {
            "signal_type": "github",
            "source_url": "",
            "status": "skipped",
            "summary": "No company name provided.",
            "raw_text": "",
        }

    search_page_url = f"https://github.com/search?q={requests.utils.quote(clean_name)}&type=repositories"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "company-intelligence-agent",
    }
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"

    try:
        resp = requests.get(
            GITHUB_SEARCH_URL,
            params={
                "q": f"{clean_name} in:name,description",
                "sort": "stars",
                "order": "desc",
                "per_page": 3,
            },
            headers=headers,
            timeout=timeout_seconds,
        )

        if resp.status_code in {403, 429}:
            return {
                "signal_type": "github",
                "source_url": search_page_url,
                "status": "error",
                "summary": f"GitHub API rate limit hit (HTTP {resp.status_code}).",
                "raw_text": "",
            }

        if resp.status_code != 200:
            return {
                "signal_type": "github",
                "source_url": search_page_url,
                "status": "error",
                "summary": f"GitHub API returned HTTP {resp.status_code}.",
                "raw_text": "",
            }

        items = resp.json().get("items", [])
        if not items:
            return {
                "signal_type": "github",
                "source_url": search_page_url,
                "status": "ok",
                "summary": f"No public GitHub repositories found for '{clean_name}'.",
                "raw_text": f"Searched public GitHub repositories for '{clean_name}'. 0 matches.",
            }

        lines: list[str] = []
        top_repo_url = items[0].get("html_url") or search_page_url
        for repo in items:
            full_name = repo.get("full_name", "")
            stars = repo.get("stargazers_count", 0)
            language = repo.get("language") or "unknown"
            pushed = (repo.get("pushed_at") or "")[:10]
            desc = (repo.get("description") or "").strip()[:160]
            url = repo.get("html_url", "")
            lines.append(
                f"- {full_name}: {stars} stars, lang={language}, last_push={pushed} "
                f"| {desc} ({url})"
            )

        top_name = items[0].get("full_name")
        top_stars = items[0].get("stargazers_count", 0)
        return {
            "signal_type": "github",
            "source_url": top_repo_url,
            "status": "ok",
            "summary": f"Top GitHub match: {top_name} ({top_stars} stars).",
            "raw_text": "Top matching public GitHub repositories:\n" + "\n".join(lines),
        }
    except Exception as exc:
        short_error = str(exc).splitlines()[0][:200]
        return {
            "signal_type": "github",
            "source_url": search_page_url,
            "status": "error",
            "summary": f"GitHub lookup failed: {short_error}",
            "raw_text": "",
        }

