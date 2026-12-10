"""The alt-text step: per-document AI switch, swappable providers, and the AI request log."""
import pytest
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
    assert p.where == "local"
    monkeypatch.delenv("ALT_BASE_URL")
    assert providers.from_env().name == "none"      # misconfigured -> no AI, never a crash


def test_where_is_guessed_from_the_address_unless_given():
    g = providers.guess_where
    assert g("http://localhost:11434/v1") == g("http://192.168.1.20:8000/v1") == g("http://gpu-box:8000/v1") == "local"
    assert g("https://openrouter.ai/api/v1") == g("https://api.deepinfra.com/v1/openai") == "online"
    p = providers.from_config({"provider": "openai-compatible", "base_url": "https://ai.campus.edu/v1", "model": "m",
                               "where": "local"})
    assert p.where == "local" and providers.describe(p)["label"] == "a self-hosted or institutional model"


class _Resp:
    def __init__(self, status, payload):
        self.status_code, self._p = status, payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._p


def _ok(content, **extra):
    return _Resp(200, {"choices": [{"message": {"content": content, **extra}}]})


def test_openai_compatible_asks_for_no_thinking(monkeypatch):
    import httpx
    sent = []
    monkeypatch.setattr(httpx, "post", lambda url, json, headers, timeout: sent.append(dict(json)) or _ok("Go button"))
    p = providers.OpenAICompatibleProvider(base_url="http://x/v1", model="gemma4:12b")
    assert p.describe(PNG, "prompt") == "Go button"
    assert sent[0]["reasoning_effort"] == "none"


def test_server_that_rejects_reasoning_field_is_retried_without_it(monkeypatch):
    import httpx
    sent = []
    replies = [_Resp(400, {}), _ok("Save")]
    monkeypatch.setattr(httpx, "post", lambda url, json, headers, timeout: sent.append(dict(json)) or replies.pop(0))
    p = providers.OpenAICompatibleProvider(base_url="http://x/v1", model="m")
    assert p.describe(PNG, "prompt") == "Save"
    assert "reasoning_effort" in sent[0] and "reasoning_effort" not in sent[1]


def test_think_block_is_stripped_and_blank_reply_is_an_error(monkeypatch):
    import httpx
    import pytest
    p = providers.OpenAICompatibleProvider(base_url="http://x/v1", model="m")
    monkeypatch.setattr(httpx, "post", lambda *a, **k: _ok("<think>the image shows...</think>\nBar chart of enrollment"))
    assert p.describe(PNG, "prompt") == "Bar chart of enrollment"
    monkeypatch.setattr(httpx, "post", lambda *a, **k: _ok("", reasoning="I see a chart and..."))
    with pytest.raises(RuntimeError, match="thinking"):
        p.describe(PNG, "prompt")
    # in the pipeline, a blank reply becomes a "needs alt text" placeholder with the error logged
    log = []
    out = alt_text.resolve({"k": PNG}, None, {}, {"k": "figure"}, provider=p, ai_log=log)
    assert out["k"]["source"] == "missing" and "thinking" in log[0]["error"]


def test_reasoning_field_can_be_turned_off(monkeypatch):
    import httpx
    sent = []
    monkeypatch.setenv("ALT_REASONING_EFFORT", "")
    monkeypatch.setattr(httpx, "post", lambda url, json, headers, timeout: sent.append(dict(json)) or _ok("x"))
    providers.OpenAICompatibleProvider(base_url="http://x/v1", model="m").describe(PNG, "p")
    assert "reasoning_effort" not in sent[0]


# ---- reply parsing: never store raw JSON, code fences or a cut-off reply as alt text
COVER_JSON = '{"alt": "Cover of the Journal of Molecular Liquids", "description": "Elsevier cover with the journal title."}'


def test_fenced_plain_text_is_unwrapped():
    assert alt_text.parse_reply("```\nBar chart of enrollment\n```", "figure")["alt"] == "Bar chart of enrollment"


def test_fenced_json_is_parsed():
    out = alt_text.parse_reply("```json\n" + COVER_JSON + "\n```", "figure")
    assert out["alt"] == "Cover of the Journal of Molecular Liquids"
    assert out["description"].startswith("Elsevier")


def test_cut_off_reply_keeps_a_complete_alt_but_drops_the_rest():
    partial = '```json\n{"alt": "Cover of the Journal of Molecular Liquids", "description": "Elsevier cover with the jour'
    out = alt_text.parse_reply(partial, "figure", truncated=True)
    assert out["alt"] == "Cover of the Journal of Molecular Liquids" and "description" not in out


@pytest.mark.parametrize("reply,truncated", [
    ('```json\n{"alt": "Cover of the Jour', True),          # cut off inside the alt text
    ('```json\n{"alt": "Cover", "description": "Elsev', False),  # cut off, server didn't say so
    ('{"alt": ""}', False),                                  # no alt
    ("Here is a long ramble " * 40, False),                  # not an alt text at all
])
def test_unusable_replies_are_rejected(reply, truncated):
    with pytest.raises(alt_text.BadReply):
        alt_text.parse_reply(reply, "figure", truncated=truncated)


def test_cut_off_reply_from_provider_becomes_placeholder_not_raw_text():
    class CutOff(FakeProvider):
        def describe(self, png, prompt, max_tokens=300):
            self.max_tokens = max_tokens
            raise providers.Truncated('```json\n{"alt": "Cover of the Jour')
    p = CutOff("")
    log = []
    out = alt_text.resolve({"k": PNG}, None, {}, {"k": "figure"}, provider=p, ai_log=log)
    assert out["k"] == {"alt": "", "decorative": False, "source": "missing", "needs_review": True}
    assert "cut off" in log[0]["error"] and p.max_tokens >= 800


def test_openai_compatible_reports_length_cutoff(monkeypatch):
    import httpx
    resp = _Resp(200, {"choices": [{"finish_reason": "length", "message": {"content": '{"alt": "Cov'}}]})
    monkeypatch.setattr(httpx, "post", lambda *a, **k: resp)
    with pytest.raises(providers.Truncated):
        providers.OpenAICompatibleProvider(base_url="http://x/v1", model="m").describe(PNG, "p")


def test_icon_and_equation_replies():
    assert alt_text.parse_reply("Go button", "icon")["alt"] == "Go button"
    with pytest.raises(alt_text.BadReply):
        alt_text.parse_reply('```json\n{"alt": "Go"}\n```', "icon")
    eq = alt_text.parse_reply('```json\n{"latex": "a=b", "speech": "a equals b"}\n```', "equation")
    assert eq["latex"] == "a=b" and eq["alt"] == "a equals b"
    with pytest.raises(alt_text.BadReply):
        alt_text.parse_reply('{"latex": "a=', "equation", truncated=True)


# ---- LaTeX inside JSON: models often forget to double the backslashes
def test_equation_reply_with_raw_latex_backslashes():
    reply = '```json\n{"latex": "a = \\frac{1}{n(n-1)} \\sum_{i,j \\in C_n} d(i,j)", "speech": "a equals 1 over n times n minus 1"}\n```'
    out = alt_text.parse_reply(reply, "equation")
    assert out["latex"] == r"a = \frac{1}{n(n-1)} \sum_{i,j \in C_n} d(i,j)"


def test_latex_that_happens_to_be_valid_json_escapes_is_not_mangled():
    # \beta, \theta, \nabla, \rho, \frac start with JSON escapes (\b \t \n \r \f): they must stay LaTeX
    reply = '{"latex": "\\beta_0 + \\theta \\times \\nabla \\rho + \\frac{1}{2}", "speech": "x"}'
    out = alt_text.parse_reply(reply, "equation")
    assert out["latex"] == r"\beta_0 + \theta \times \nabla \rho + \frac{1}{2}"


def test_correctly_escaped_latex_is_unchanged():
    reply = '{"latex": "\\\\beta_0 = \\\\nu", "speech": "beta zero equals nu"}'
    assert alt_text.parse_reply(reply, "equation")["latex"] == r"\beta_0 = \nu"


def test_chart_description_with_inline_latex():
    reply = '{"alt": "Cluster size and Betti number $\\beta_0$ over time", "description": "Two panels.\\nThe $\\beta_1$ curve falls."}'
    out = alt_text.parse_reply(reply, "figure")
    assert out["alt"] == r"Cluster size and Betti number $\beta_0$ over time"
    assert out["description"] == "Two panels.\nThe $\\beta_1$ curve falls."


def test_decorative_inside_json_is_handled():
    # Seen with gemma4:12b: "DECORATIVE" put in the description of a normal alt text, or as the alt itself.
    out = alt_text.parse_reply('{"alt": "University logo.", "description": "DECORATIVE"}', "figure")
    assert out == {"alt": "University logo.", "decorative": False}
    assert alt_text.parse_reply('{"alt": "DECORATIVE", "description": ""}', "figure")["decorative"] is True


def test_figure_context_has_caption_nearby_text_and_image_words():
    import io
    from PIL import Image, ImageDraw, ImageFont
    from pdfa11y import pipeline
    from pdfa11y.model import Block, Document
    img = Image.new("RGB", (600, 120), "white")
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 36)
    except OSError:
        font = ImageFont.load_default(size=36)
    ImageDraw.Draw(img).text((20, 40), "Customer 132107 Amount 5000", fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    fig = Block("figure", img_bytes=buf.getvalue(), img_id="f1", caption="Figure 1. Invoice")
    doc = Document("t", "en", [Block("para", text="Enter the invoice data."), fig,
                               Block("para", text="Then click Post."), fig], "x.pdf", "born-digital")
    images, ctx, kinds = pipeline.gather_images(doc, {}, ocr=True)
    assert list(images) == ["f1"]                       # a repeated image is described once
    c = ctx["f1"]
    assert "Caption: Figure 1. Invoice" in c
    assert "Text before the image: Enter the invoice data." in c
    assert "Text after the image: Then click Post." in c
    assert "132107" in c and "5000" in c                # words read from the image
    _, ctx_no_ai, _ = pipeline.gather_images(doc, {}, ocr=False)
    assert "OCR" not in ctx_no_ai["f1"]


def test_decorative_inline_icon_is_not_an_img():
    # An <img alt=""> would still be tagged as a Figure without alt in the PDF (seen on the syllabus badge icon).
    import io
    from PIL import Image
    from pdfa11y import render
    from pdfa11y.model import Block, Document
    buf = io.BytesIO()
    Image.new("RGB", (20, 10), "red").save(buf, "PNG")
    para = Block("para", text="Badge task", html="Badge \x00ICON:k1\x00 task")
    doc = Document("t", "en", [para], "x.pdf", "born-digital")
    out = render.render_html(doc, {"k1": {"alt": "", "decorative": True}}, {"k1": buf.getvalue()})
    assert 'class="icon decorative-icon" aria-hidden="true"' in out and '<img class="icon"' not in out
    out = render.render_html(doc, {"k1": {"alt": "Badge assignment", "decorative": False}}, {"k1": buf.getvalue()})
    assert '<img class="icon"' in out and 'alt="Badge assignment"' in out


def test_short_alt_does_not_cut_at_abbreviations():
    t = ("Four panels showing global clustering coefficient vs. cluster size for DMDOHEMA and DMDBTDMA "
         "at three concentrations of the malonamide.")
    assert not alt_text.short_alt(t).endswith("vs.")
    assert len(alt_text.short_alt(t)) <= alt_text.ALT_MAX
