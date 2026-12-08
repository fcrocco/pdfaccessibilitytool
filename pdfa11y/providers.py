"""Swappable AI providers for drafting alt text.

Only the alt-text step ever uses AI. Everything else (text extraction, OCR, tagging, tables, the content
check) runs on this server. Choose the provider with environment variables:

  ALT_PROVIDER=none               no AI at all; images get a "description needed" placeholder for staff
  ALT_PROVIDER=anthropic          Claude API (needs ANTHROPIC_API_KEY; ALT_MODEL, default claude-sonnet-5-5)
  ALT_PROVIDER=openai-compatible  any server that speaks the OpenAI chat API with images, e.g. a self-hosted
                                  open-weight vision model under Ollama or vLLM, or an institutional gateway.
                                  Needs ALT_BASE_URL (e.g. http://localhost:11434/v1) and ALT_MODEL;
                                  ALT_API_KEY if the server wants one.

If ALT_PROVIDER is not set, the Claude API is used when ANTHROPIC_API_KEY is set, otherwise none.
To add another provider, write a class with `name`, `model` and `describe(png, prompt, max_tokens) -> str`.
"""
from __future__ import annotations
import base64
import os


class NoAI:
    name = "none"
    model = ""

    def describe(self, png: bytes, prompt: str, max_tokens: int = 300) -> str:  # pragma: no cover
        raise RuntimeError("AI is turned off")


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, model: str | None = None, api_key: str | None = None):
        import anthropic
        self.model = model or os.environ.get("ALT_MODEL", "claude-sonnet-5-5")
        self.client = anthropic.Anthropic(api_key=api_key or os.environ.get("ANTHROPIC_API_KEY"))

    def describe(self, png: bytes, prompt: str, max_tokens: int = 300) -> str:
        msg = self.client.messages.create(
            model=self.model, max_tokens=max_tokens,
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                             "data": base64.b64encode(png).decode()}},
                {"type": "text", "text": prompt}]}])
        return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")


class OpenAICompatibleProvider:
    """Self-hosted or gateway models that accept OpenAI-style chat requests with an image_url part."""
    name = "openai-compatible"

    def __init__(self, base_url: str | None = None, model: str | None = None, api_key: str | None = None,
                 timeout: float = 120):
        self.base_url = (base_url or os.environ.get("ALT_BASE_URL", "")).rstrip("/")
        self.model = model or os.environ.get("ALT_MODEL", "")
        self.api_key = api_key if api_key is not None else os.environ.get("ALT_API_KEY", "")
        self.timeout = timeout
        if not self.base_url or not self.model:
            raise ValueError("openai-compatible provider needs ALT_BASE_URL and ALT_MODEL")

    def describe(self, png: bytes, prompt: str, max_tokens: int = 300) -> str:
        import httpx
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        body = {"model": self.model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}},
            {"type": "text", "text": prompt}]}]}
        r = httpx.post(self.base_url + "/chat/completions", json=body, headers=headers, timeout=self.timeout)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"] or ""


def from_env():
    """The provider the server is configured for (NoAI if none)."""
    choice = os.environ.get("ALT_PROVIDER", "").strip().lower()
    if not choice:
        choice = "anthropic" if os.environ.get("ANTHROPIC_API_KEY") else "none"
    try:
        if choice == "anthropic":
            return AnthropicProvider()
        if choice in ("openai-compatible", "openai", "selfhosted", "self-hosted"):
            return OpenAICompatibleProvider()
    except Exception:
        return NoAI()
    return NoAI()


def describe_config() -> dict:
    """What the admin page shows: which provider and model, without secrets."""
    p = from_env()
    info = {"provider": p.name, "model": getattr(p, "model", "")}
    if isinstance(p, OpenAICompatibleProvider):
        info["base_url"] = p.base_url
    return info
