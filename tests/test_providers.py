"""The alt-text step: per-document AI switch, swappable providers, and the AI request log."""
from pdfa11y import alt_text, providers

PNG = b"\x89PNG fake"


class FakeProvider:
    name = "fake"
    model = "fake-vision-1"

    def __init__(self, reply):
        self.reply = reply
        self.calls = 0

    def describe(self, png, prompt, max_tokens=300):
        self.calls += 1
        return self.reply


def test_no_ai_gives_placeholders_and_sends_nothing():
    log = []
    out = alt_text.resolve({"img1": PNG}, None, {"img1": "Figure 1. Enrollment"}, {"img1": "figure"},
                           provider=providers.NoAI(), ai_log=log)
    assert out["img1"]["source"] == "missing" and out["img1"]["needs_review"]
    assert log == []


def test_provider_draft_is_logged_and_flagged_for_review():
    log = []
    p = FakeProvider('{"alt": "Bar chart: enrollment doubled from 2020 to 2024", "description": ""}')
    out = alt_text.resolve({"img1": PNG}, None, {"img1": "Figure 1. Enrollment"}, {"img1": "figure"},
                           provider=p, ai_log=log)
    assert out["img1"]["alt"].startswith("Bar chart")
    assert out["img1"]["source"] == "ai-draft" and out["img1"]["needs_review"]
    assert len(log) == 1 and log[0]["provider"] == "fake" and log[0]["context_sent"] == "Figure 1. Enrollment"


def test_reviewed_sidecar_wins_and_skips_the_provider(tmp_path):
    side = tmp_path / "s.alt.json"
    side.write_text('{"img1": {"alt": "Reviewed text", "source": "reviewer"}}')
    p = FakeProvider("should not be used")
    log = []
    out = alt_text.resolve({"img1": PNG}, str(side), {}, {"img1": "figure"}, provider=p, ai_log=log)
    assert out["img1"]["alt"] == "Reviewed text" and p.calls == 0 and log == []


def test_long_alt_is_shortened_with_full_text_kept():
    long = "Screenshot of the customer line items screen showing three open invoices for Windy City Bikes " \
           "with amounts, due dates and the clearing status of each line highlighted in yellow."
    p = FakeProvider('{"alt": "%s", "description": ""}' % long)
    out = alt_text.resolve({"k": PNG}, None, {}, {"k": "figure"}, provider=p)
    assert len(out["k"]["alt"]) <= alt_text.ALT_MAX
    assert out["k"]["description"] == long


def test_provider_failure_falls_back_to_placeholder():
    class Broken(FakeProvider):
        def describe(self, *a, **k):
            raise RuntimeError("network down")
    log = []
    out = alt_text.resolve({"k": PNG}, None, {}, {"k": "figure"}, provider=Broken(""), ai_log=log)
    assert out["k"]["source"] == "missing" and "network down" in log[0]["error"]


def test_from_env_selects_provider(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ALT_PROVIDER", "none")
    assert providers.from_env().name == "none"
    monkeypatch.setenv("ALT_PROVIDER", "openai-compatible")
    monkeypatch.setenv("ALT_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("ALT_MODEL", "some-vision-model")
    p = providers.from_env()
    assert p.name == "openai-compatible" and p.model == "some-vision-model"
    monkeypatch.delenv("ALT_BASE_URL")
    assert providers.from_env().name == "none"      # misconfigured -> no AI, never a crash
