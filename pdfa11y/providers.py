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


PROVIDER_LABELS = {"none": "No AI", "anthropic": "Claude (Anthropic API)",
                   "openai-compatible": "Self-hosted or institutional model (OpenAI-compatible)"}


def _norm(choice: str) -> str:
    choice = (choice or "").strip().lower()
    return "openai-compatible" if choice in ("openai-compatible", "openai", "selfhosted", "self-hosted") else choice


def from_config(cfg: dict):
    """Build a provider from a settings dict: {"provider", "model", "api_key", "base_url"}. NoAI if incomplete."""
    choice = _norm(cfg.get("provider", ""))
    try:
        if choice == "anthropic" and cfg.get("api_key"):
            return AnthropicProvider(model=cfg.get("model") or None, api_key=cfg["api_key"])
        if choice == "openai-compatible":
            return OpenAICompatibleProvider(base_url=cfg.get("base_url") or "", model=cfg.get("model") or "",
                                            api_key=cfg.get("api_key") or "")
    except Exception:
        return NoAI()
    return NoAI()


def env_config() -> dict:
    """The settings given by environment variables (what IT puts in .env)."""
    choice = _norm(os.environ.get("ALT_PROVIDER", ""))
    if not choice:
        choice = "anthropic" if os.environ.get("ANTHROPIC_API_KEY") else "none"
    if choice == "anthropic":
        return {"provider": choice, "api_key": os.environ.get("ANTHROPIC_API_KEY", ""),
                "model": os.environ.get("ALT_MODEL", "")}
    if choice == "openai-compatible":
        return {"provider": choice, "base_url": os.environ.get("ALT_BASE_URL", ""),
                "model": os.environ.get("ALT_MODEL", ""), "api_key": os.environ.get("ALT_API_KEY", "")}
    return {"provider": "none"}


def to_env(cfg: dict) -> dict:
    """Environment variables that make from_env() in a child process build this same provider."""
    choice = _norm(cfg.get("provider", "")) or "none"
    env = {"ALT_PROVIDER": choice, "ALT_MODEL": cfg.get("model") or "", "ALT_BASE_URL": cfg.get("base_url") or "",
           "ALT_API_KEY": "", "ANTHROPIC_API_KEY": ""}
    if choice == "anthropic":
        env["ANTHROPIC_API_KEY"] = cfg.get("api_key") or ""
        if not env["ALT_MODEL"]:
            env.pop("ALT_MODEL")
    elif choice == "openai-compatible":
        env["ALT_API_KEY"] = cfg.get("api_key") or ""
    return env


def from_env():
    """The provider the environment variables configure (NoAI if none or incomplete)."""
    return from_config(env_config())


def describe(p) -> dict:
    """Which provider and model, without secrets."""
    info = {"provider": p.name, "label": PROVIDER_LABELS.get(p.name, p.name), "model": getattr(p, "model", "")}
    if isinstance(p, OpenAICompatibleProvider):
        info["base_url"] = p.base_url
    return info


def describe_config() -> dict:
    return describe(from_env())


TEST_PROMPT = "This is a connection test. Reply with the single word OK."


def test_provider(p) -> tuple[bool, str]:
    """Send one tiny generated image to the provider. Returns (worked, message for the person)."""
    if p.name == "none":
        return False, "No AI service is set up."
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (11, 79, 138)).save(buf, "PNG")
    try:
        reply = p.describe(buf.getvalue(), TEST_PROMPT, max_tokens=10)
    except Exception as e:
        msg = str(e).strip().splitlines()[0][:300] if str(e).strip() else type(e).__name__
        return False, f"The AI service didn't answer: {msg}"
    return True, f"Connected. The model answered: “{(reply or '').strip()[:60]}”"
