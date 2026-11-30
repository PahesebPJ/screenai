from screenai.errors import BILLING_URLS, ProviderError, billing_error

GEMINI_429_ZERO = (
    "429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'message': 'You exceeded your current quota, please check "
    "your plan and billing details. For more information on this error, head to: "
    "https://aistudio.google.com/docs/rate-limits. To monitor your current usage, head to: "
    "https://ai.dev/rate-limit. \\n* Quota exceeded for metric: "
    "generativelanguage.googleapis.com/generate_content_free_tier_input_token_count, limit: 0, model: gemini-4-neon"
)
GEMINI_429_TRANSIENT = (
    "429 RESOURCE_EXHAUSTED. You exceeded your current quota, please check your plan and billing details. "
    "Quota exceeded for metric: generate_content_free_tier_requests, limit: 15, model: gemini-4-hydrogen"
)


def test_zero_quota_is_billing_and_not_retryable():
    err = billing_error(GEMINI_429_ZERO, provider="gemini", model="gemini-4-neon", status=429)
    assert err is not None and err.kind == "billing"
    assert not err.retryable
    msg = err.user_message()
    assert "requiere facturación" in msg
    assert BILLING_URLS["gemini"] in msg
    assert "gemini:gemini-4-neon" in msg


def test_transient_rate_limit_is_not_billing():
    assert billing_error(GEMINI_429_TRANSIENT, provider="gemini", model="m", status=429) is None


def test_openai_and_claude_markers():
    o = billing_error("Error code: 429 - {'error': {'code': 'insufficient_quota'}}", provider="openai",
                      model="gpt", status=429)
    c = billing_error("Your credit balance is too low to access the Anthropic API.", provider="claude",
                      model="claude-sonnet-5-5", status=400)
    assert o and BILLING_URLS["openai"] in o.user_message()
    assert c and BILLING_URLS["claude"] in c.user_message()


def test_unknown_provider_billing_has_no_url():
    msg = ProviderError("billing", "x", provider="ollama", model="m").user_message()
    assert msg.endswith("Este modelo requiere facturación")


def test_gemini_provider_classifies_untruncated_message(make_config):
    from google.genai import errors as gerrors

    from screenai.providers.gemini import GeminiProvider

    provider = GeminiProvider(make_config())
    exc = gerrors.ClientError(429, {"error": {"code": 429, "message": GEMINI_429_ZERO, "status": "RESOURCE_EXHAUSTED"}})
    err = provider._classify(exc, "gemini-4-neon")
    assert err.kind == "billing"
