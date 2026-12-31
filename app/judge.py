"""LLM Judge using Google Gemini (free tier) with strict grounding guardrails.

Turns collected public signals into a structured JSON verdict:
- fit_call: Strong Fit | Possible Fit | Weak Fit | Insufficient Evidence
- confidence: 0..100 integer (+ high / medium / low label)
- reasoning: concise explanation of why it fits or does not (not just a summary)
- evidence: list of claims traced back to actual fetched signals and URLs
- follow_up_question: one concrete question to ask the company
"""

import json
import re
import time
from typing import Any

VALID_FIT_CALLS = {
    "Strong Fit",
    "Possible Fit",
    "Weak Fit",
    "Insufficient Evidence",
}

FIT_RUBRIC = """
Definition of "fit" (for an AI / B2B software automation team):
- Strong Fit: Clearly a B2B software, AI, or developer-tool company with a live,
  understandable product site (e.g., pricing/docs/product clarity) AND at least one
  independent third-party validation signal (Hacker News discussion or relevant GitHub activity).
- Possible Fit: Relevant product or technology space, OR promising signals, but missing
  either clear commercial/product positioning OR independent third-party validation.
- Weak Fit: Clearly outside target profile (e.g., non-tech/local brick-and-mortar business,
  purely unrelated consumer site, parked/empty domain, or clearly inactive product).
- Insufficient Evidence: Too few reachable signals to judge reliably.
""".strip()


def confidence_to_label(confidence: int) -> str:
    """Convert a 0-100 confidence score into a plain-English label."""
    if confidence >= 75:
        return "high"
    if confidence >= 45:
        return "medium"
    return "low"


def _parse_json_object(raw_text: str) -> dict[str, Any]:
    """Parse JSON from the LLM response, even if wrapped in markdown code fences."""
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("LLM response was not a JSON object.")
    return parsed


def _build_prompt(company: dict[str, Any], signals: list[dict[str, Any]]) -> str:
    """Assemble a clean, grounded prompt containing only verified signal output."""
    signal_blocks = []
    for sig in signals:
        signal_blocks.append(
            "\n".join(
                [
                    f"### Signal: {sig['signal_type']}",
                    f"Status: {sig['status']}",
                    f"Source URL: {sig.get('source_url') or 'none'}",
                    f"Summary: {sig.get('summary') or 'none'}",
                    f"Data:\n{sig.get('raw_text') or '(no content available)'}",
                ]
            )
        )

    signals_text = "\n\n".join(signal_blocks)

    return f"""You are a sharp investment and automation analyst evaluating one company.
Use ONLY the signals provided below. Never invent facts, funding numbers, or customers
that are not directly supported by the signals.

{FIT_RUBRIC}

Company name: {company.get('name', '')}
Website provided: {company.get('website') or 'none'}
Reviewer notes: {company.get('notes') or 'none'}

Collected signals:
{signals_text}

Return ONLY a valid JSON object with these exact keys:
{{
  "fit_call": "Strong Fit" | "Possible Fit" | "Weak Fit" | "Insufficient Evidence",
  "confidence": integer from 0 to 100,
  "reasoning": "2-4 sentences explaining WHY it fits or not (not a summary).",
  "evidence": [
    {{
      "claim": "Specific grounded claim from one signal",
      "source": "website" | "hacker_news" | "github",
      "source_url": "Exact URL from the signal"
    }}
  ],
  "follow_up_question": "One sharp, specific question to verify the biggest unknown."
}}

Rules:
- Lower confidence when signals failed, were blocked, or lacked substance.
- Every evidence item must cite a signal whose status is 'ok'.
- Keep the response concise and grounded.
"""


def apply_grounding_guardrails(
    raw_verdict: dict[str, Any],
    signals: list[dict[str, Any]],
    model_name: str,
) -> dict[str, Any]:
    """Validate LLM output in plain Python so weak evidence always lowers confidence."""
    ok_signals = {
        s["signal_type"]: s for s in signals if s.get("status") == "ok"
    }
    ok_count = len(ok_signals)

    fit_call = str(raw_verdict.get("fit_call", "Insufficient Evidence")).strip()
    if fit_call not in VALID_FIT_CALLS:
        fit_call = "Insufficient Evidence"

    try:
        confidence = int(round(float(raw_verdict.get("confidence", 0))))
    except (TypeError, ValueError):
        confidence = 0
    confidence = max(0, min(100, confidence))

    # Keep only evidence items that trace back to a real signal with status == 'ok'.
    cleaned_evidence: list[dict[str, str]] = []
    raw_evidence = raw_verdict.get("evidence", [])
    if isinstance(raw_evidence, list):
        for item in raw_evidence[:6]:
            if not isinstance(item, dict):
                continue
            source = str(item.get("source", "")).strip().lower()
            claim = str(item.get("claim", "")).strip()
            if not claim or source not in ok_signals:
                continue
            # Always anchor to a verified URL from the signal if the LLM left it blank.
            given_url = str(item.get("source_url", "")).strip()
            signal_url = str(ok_signals[source].get("source_url", "")).strip()
            source_url = given_url if given_url.startswith(("http://", "https://")) else signal_url
            cleaned_evidence.append(
                {
                    "claim": claim[:300],
                    "source": source,
                    "source_url": source_url[:500],
                }
            )

    reasoning = str(raw_verdict.get("reasoning", "")).strip()
    follow_up = str(raw_verdict.get("follow_up_question", "")).strip()

    # Deterministic confidence caps based on how many independent signals succeeded.
    notes: list[str] = []
    if ok_count == 0:
        fit_call = "Insufficient Evidence"
        confidence = min(confidence, 20)
        notes.append("No signals succeeded, so verdict is capped at Insufficient Evidence.")
    elif ok_count == 1:
        if confidence > 55:
            confidence = 55
            notes.append("Confidence capped at 55% because only 1 signal succeeded.")
        if fit_call == "Strong Fit":
            fit_call = "Possible Fit"
            notes.append("Downgraded from Strong Fit because no second source corroborated it.")
    elif ok_count == 2:
        if confidence > 80:
            confidence = 80
            notes.append("Confidence capped at 80% because 1 of 3 signals was unavailable.")
    else:
        confidence = min(confidence, 95)

    # If the LLM failed to attach any valid evidence, reduce confidence further.
    if ok_count > 0 and not cleaned_evidence:
        confidence = min(confidence, 40)
        notes.append("Confidence lowered because no verifiable signal citations were provided.")

    if notes:
        reasoning = (reasoning + " " + " ".join(notes)).strip()

    if not reasoning:
        reasoning = "Insufficient verified details to explain fit beyond collected signal status."
    if not follow_up:
        follow_up = "Can you share your primary customer profile and current product traction?"

    return {
        "fit_call": fit_call,
        "confidence": confidence,
        "confidence_label": confidence_to_label(confidence),
        "reasoning": reasoning[:1800],
        "evidence": cleaned_evidence,
        "follow_up_question": follow_up[:500],
        "signals_used": ok_count,
        "llm_model": model_name,
    }


def judge_company(
    company: dict[str, Any],
    signals: list[dict[str, Any]],
    api_key: str,
    model_name: str = "gemini-2.5-flash",
) -> dict[str, Any]:
    """Call Google Gemini to produce a grounded, structured verdict for one company."""
    ok_signals = [s for s in signals if s.get("status") == "ok"]

    # Avoid calling the LLM when every single signal failed or was blocked.
    if not ok_signals:
        return apply_grounding_guardrails(
            {
                "fit_call": "Insufficient Evidence",
                "confidence": 10,
                "reasoning": (
                    "All public signal checks failed, were blocked, or were skipped, "
                    "so there is not enough evidence to evaluate this company."
                ),
                "evidence": [],
                "follow_up_question": (
                    "Can you confirm the company's live website URL or share a brief overview?"
                ),
            },
            signals=signals,
            model_name="rule-fallback (no signals)",
        )

    if not api_key:
        raise ValueError("GEMINI_API_KEY is not configured.")

    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    prompt = _build_prompt(company, signals)

    # Retry temporary provider spikes (HTTP 429 rate limit or 503 overload).
    response = None
    last_error = None
    for attempt in range(3):
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.2,
                    response_mime_type="application/json",
                ),
            )
            break
        except Exception as exc:
            last_error = exc
            msg = str(exc)
            is_retryable = any(code in msg for code in ("503", "429", "UNAVAILABLE", "overloaded"))
            if not is_retryable or attempt == 2:
                raise
            time.sleep(3 * (attempt + 1))

    if response is None:
        raise last_error or RuntimeError("Gemini returned no response.")

    raw_text = response.text or ""
    parsed = _parse_json_object(raw_text)
    return apply_grounding_guardrails(parsed, signals=signals, model_name=model_name)

