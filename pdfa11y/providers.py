"""Swappable AI providers for drafting alt text.

Only the alt-text step ever uses AI. Everything else (text extraction, OCR, tagging, tables, the content
check) runs on this server. Choose the provider with environment variables:

  ALT_PROVIDER=none               no AI at all; images get a "description needed" placeholder for staff
  ALT_PROVIDER=anthropic          Claude API (needs ANTHROPIC_API_KEY; ALT_MODEL, default claude-sonnet-5-5)
  ALT_PROVIDER=openai-compatible  any server that speaks the OpenAI chat API with images: a self-hosted
                                  open-weight vision model under Ollama or vLLM, an institutional gateway, or an
                                  online API (OpenRouter, DeepInfra, OpenAI, Google Gemini, Anthropic, ...).
                                  Needs ALT_BASE_URL (e.g. http://localhost:11434/v1) and ALT_MODEL;
                                  ALT_API_KEY if the server wants one. ALT_WHERE=online or local only changes how
                                  the service is described to staff; if unset, it is guessed from the address.

If ALT_PROVIDER is not set, the Claude API is used when ANTHROPIC_API_KEY is set, otherwise none.
To add another provider, write a class with `name`, `model` and `describe(png, prompt, max_tokens) -> str`.
"""
from __future__ import annotations
import base64
import os


class Truncated(Exception):
    """The model hit the reply length limit; .text holds the partial reply."""

    def __init__(self, text: str):
        super().__init__("the reply was cut off at the length limit")
        self.text = text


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
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        if getattr(msg, "stop_reason", "") == "max_tokens":
            raise Truncated(text)
        return text


class OpenAICompatibleProvider:
    """Self-hosted or gateway models that accept OpenAI-style chat requests with an image_url part."""
    name = "openai-compatible"

    def __init__(self, base_url: str | None = None, model: str | None = None, api_key: str | None = None,
                 timeout: float = 120, where: str | None = None):
        self.base_url = (base_url or os.environ.get("ALT_BASE_URL", "")).rstrip("/")
        where = (where if where is not None else os.environ.get("ALT_WHERE", "")).strip().lower()
        self.where = where if where in ("online", "local") else guess_where(self.base_url)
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
        # "Thinking" models (Gemma 4, Qwen 3.5, ...) can spend the whole reply on their hidden thinking step and
        # return blank text. Ask for no thinking; Ollama maps reasoning_effort "none" to think=false. A server
        # that rejects the field is asked again without it. ALT_REASONING_EFFORT="" stops sending it.
        effort = os.environ.get("ALT_REASONING_EFFORT", "none").strip()
        if effort:
            body["reasoning_effort"] = effort
        url = self.base_url + "/chat/completions"
        r = httpx.post(url, json=body, headers=headers, timeout=self.timeout)
        if r.status_code in (400, 422) and "reasoning_effort" in body:
            body.pop("reasoning_effort")
            r = httpx.post(url, json=body, headers=headers, timeout=self.timeout)
        r.raise_for_status()
        choice = r.json()["choices"][0]
        msg = choice["message"]
        text = strip_thinking(msg.get("content") or "")
        if text and choice.get("finish_reason") == "length":
            raise Truncated(text)
        if not text:
            raise RuntimeError("the model returned no text" + (
                " (it used its reply on a thinking step; try a model without thinking, or a larger reply limit)"
                if (msg.get("reasoning") or msg.get("reasoning_content")) else ""))
        return text


def strip_thinking(text: str) -> str:
    """Remove a <think>...</think> block that some models put before their answer."""
    import re
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    if "<think>" in text:              # reply cut off mid-thought: no answer at all
        text = text.split("<think>")[0]
    return text.strip()


PROVIDER_LABELS = {"none": "No AI", "anthropic": "Claude (Anthropic API)",
                   "openai-compatible": "a self-hosted or institutional model"}


def guess_where(base_url: str) -> str:
    """'local' for a model server on this computer or a private network, else 'online'."""
    import ipaddress
    from urllib.parse import urlsplit
    host = (urlsplit(base_url or "").hostname or "").lower()
    if not host or host == "localhost" or host.endswith((".local", ".internal", ".lan")) or "." not in host:
        return "local"
    try:
        ip = ipaddress.ip_address(host)
        return "local" if (ip.is_private or ip.is_loopback or ip.is_link_local) else "online"
    except ValueError:
        return "online"


def online_label(base_url: str) -> str:
    from urllib.parse import urlsplit
    host = (urlsplit(base_url or "").hostname or "").lower()
    return f"an online AI service ({host})" if host else "an online AI service"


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
                                            api_key=cfg.get("api_key") or "", where=cfg.get("where") or "")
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
                "model": os.environ.get("ALT_MODEL", ""), "api_key": os.environ.get("ALT_API_KEY", ""),
                "where": os.environ.get("ALT_WHERE", "")}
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
        env["ALT_WHERE"] = cfg.get("where") or ""
    return env


def from_env():
    """The provider the environment variables configure (NoAI if none or incomplete)."""
    return from_config(env_config())


def describe(p) -> dict:
    """Which provider and model, without secrets."""
    info = {"provider": p.name, "label": PROVIDER_LABELS.get(p.name, p.name), "model": getattr(p, "model", "")}
    if isinstance(p, OpenAICompatibleProvider):
        info["base_url"] = p.base_url
        info["where"] = p.where
        if p.where == "online":
            info["label"] = online_label(p.base_url)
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
        reply = p.describe(buf.getvalue(), TEST_PROMPT, max_tokens=50)
    except Truncated as t:          # a wordy answer still proves the connection works
        reply = t.text
    except Exception as e:
        msg = str(e).strip().splitlines()[0][:300] if str(e).strip() else type(e).__name__
        return False, f"The AI service didn't answer: {msg}"
    return True, f"Connected. The model answered: “{(reply or '').strip()[:60]}”"
