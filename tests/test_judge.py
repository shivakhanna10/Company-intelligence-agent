"""Unit tests for LLM verdict parsing and grounding guardrails."""

from app.judge import _parse_json_object, apply_grounding_guardrails, judge_company


def test_parse_json_with_code_fences():
    raw = '```json\n{"fit_call": "Possible Fit", "confidence": 60}\n```'
    parsed = _parse_json_object(raw)
    assert parsed["fit_call"] == "Possible Fit"
    assert parsed["confidence"] == 60


def test_zero_signals_forces_insufficient_evidence():
    signals = [
        {"signal_type": "website", "status": "blocked", "source_url": "https://a.com"},
        {"signal_type": "hacker_news", "status": "error", "source_url": ""},
        {"signal_type": "github", "status": "error", "source_url": ""},
    ]
    verdict = judge_company(
        company={"name": "Blocked Corp", "website": "https://a.com"},
        signals=signals,
        api_key="",  # Proves LLM is not even called when 0 signals worked.
    )
    assert verdict["fit_call"] == "Insufficient Evidence"
    assert verdict["confidence"] <= 20
    assert verdict["confidence_label"] == "low"
    assert verdict["evidence"] == []


def test_single_signal_caps_confidence_and_downgrades_strong_fit():
    signals = [
        {"signal_type": "website", "status": "ok", "source_url": "https://example.ai"},
        {"signal_type": "hacker_news", "status": "error", "source_url": ""},
        {"signal_type": "github", "status": "error", "source_url": ""},
    ]
    raw = {
        "fit_call": "Strong Fit",
        "confidence": 92,
        "reasoning": "Looks promising from website.",
        "evidence": [
            {"claim": "Has B2B pricing page", "source": "website", "source_url": ""},
            # Should be dropped because github failed.
            {"claim": "Fake repo", "source": "github", "source_url": "https://github.com/fake"},
        ],
        "follow_up_question": "Do you have public traction?",
    }
    verdict = apply_grounding_guardrails(raw, signals=signals, model_name="gemini-2.5-flash")
    assert verdict["fit_call"] == "Possible Fit"
    assert verdict["confidence"] == 55
    assert verdict["confidence_label"] == "medium"
    assert len(verdict["evidence"]) == 1
    assert verdict["evidence"][0]["source"] == "website"
    assert verdict["evidence"][0]["source_url"] == "https://example.ai"


def test_two_signals_caps_confidence_at_80():
    signals = [
        {"signal_type": "website", "status": "ok", "source_url": "https://example.ai"},
        {"signal_type": "hacker_news", "status": "ok", "source_url": "https://news.ycombinator.com/item?id=1"},
        {"signal_type": "github", "status": "error", "source_url": ""},
    ]
    raw = {
        "fit_call": "Strong Fit",
        "confidence": 94,
        "reasoning": "Strong site and HN traction.",
        "evidence": [
            {"claim": "Clear API docs", "source": "website", "source_url": "https://example.ai"},
            {"claim": "Show HN post", "source": "hacker_news", "source_url": "https://news.ycombinator.com/item?id=1"},
        ],
        "follow_up_question": "Are you profitable?",
    }
    verdict = apply_grounding_guardrails(raw, signals=signals, model_name="gemini-2.5-flash")
    assert verdict["fit_call"] == "Strong Fit"
    assert verdict["confidence"] == 80
    assert verdict["signals_used"] == 2

