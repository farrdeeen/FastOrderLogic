"""
tests/test_reels_pipeline.py
─────────────────────────────
FULLY LOCAL checks for the reworked reel pipeline (Seedance reference-to-video,
single-shot generation, multi-photo drift scoring). No DB, no network, no
OpenRouter calls — this is a sanity net for the pure logic, not a live-API test;
the actual Seedance call is exercised on the server after deploy.

Run:  backend$ python3 tests/test_reels_pipeline.py
"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image, ImageDraw  # noqa: E402

from services.reels import config, drift, pipeline  # noqa: E402
from services.reels import openrouter  # noqa: E402

PASS, FAIL = 0, []


def check(name: str, cond: bool, detail: str = ""):
    global PASS
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name}  {detail}")


def _pattern(path: Path, box) -> None:
    """A simple two-tone square with a dark rectangle at `box` — dHash reacts to
    the edges, so this differentiates images the way a solid colour swatch
    (no internal gradient) never would."""
    img = Image.new("RGB", (64, 64), (240, 240, 240))
    ImageDraw.Draw(img).rectangle(box, fill=(20, 20, 20))
    img.save(path, format="JPEG", quality=95)


def run():
    print("── Config validators never let a bad value through ──")
    check("valid_quality falls back to the default on garbage",
          config.valid_quality("999p") == config.DEFAULT_VIDEO_QUALITY)
    check("valid_quality passes through a real option",
          config.valid_quality("480p") == "480p")
    check("valid_language falls back to the default on garbage",
          config.valid_language("fr") == config.DEFAULT_NARRATION_LANGUAGE)
    check("valid_language passes through a real option",
          config.valid_language("en") == "en")
    check("estimate_cost_inr scales with duration",
          config.estimate_cost_inr(60) > config.estimate_cost_inr(30) > 0)

    print("\n── The default prompt states product fidelity + the exact narration ──")
    prompt = pipeline.build_default_prompt(
        "hi", "Meet the DaSh Smart Printer.",
        [{"name": "DaSh Smart Printer", "short_description": "A fast thermal printer.",
          "key_benefits": ["Fast", "Reliable"]}],
    )
    check("names the product", "DaSh Smart Printer" in prompt)
    check("carries the exact narration line, quoted", '"Meet the DaSh Smart Printer."' in prompt)
    check("states the chosen language", "Hindi" in prompt)
    check("bans on-camera speaking (the VO is muxed on later, would fight lip-sync)",
          "no lip-sync" in prompt)
    check("states the duration", f"{config.VIDEO_DURATION_SECONDS}-second" in prompt)
    check("locks the product's form against redesign",
          "MUST NOT BE REDESIGNED" in prompt)
    check("forbids the model rendering any text (the misspelling source)",
          "RENDER NO TEXT WHATSOEVER" in prompt)
    check("forbids inventing a brand name or domain (it produced 'dashproai.com')",
          "Never invent a brand, product name or domain" in prompt)

    empty_prompt = pipeline.build_default_prompt("en", "", [])
    check("still a usable instruction with no product and no narration",
          len(empty_prompt) > 20 and "English" not in empty_prompt)

    print("\n── Drift scoring picks the BEST match across every reference photo ──")
    with tempfile.TemporaryDirectory(prefix="reel_test_") as tmp:
        tmp = Path(tmp)
        close, far, frame = tmp / "close.jpg", tmp / "far.jpg", tmp / "frame.jpg"
        _pattern(close, [4, 4, 40, 40])    # near-identical box to the frame
        _pattern(far, [24, 24, 60, 60])    # box in the opposite corner
        _pattern(frame, [6, 6, 42, 42])    # the "generated" frame

        # Isolate score_reel's photo-selection logic from ffmpeg frame extraction
        # (which needs a real video file) by handing it an already-extracted frame.
        orig_extract = drift.extract_frames
        drift.extract_frames = lambda video_path, n, work_dir: [frame]
        try:
            score_close_only = drift.score_reel([close], tmp / "fake.mp4")
            score_both = drift.score_reel([far, close], tmp / "fake.mp4")
            score_far_only = drift.score_reel([far], tmp / "fake.mp4")
            score_none = drift.score_reel([], tmp / "fake.mp4")
        finally:
            drift.extract_frames = orig_extract

        check("a near-identical reference photo scores clearly higher than an unrelated one",
              score_close_only is not None and score_far_only is not None
              and score_close_only > score_far_only,
              f"close={score_close_only} far={score_far_only}")
        check("with several reference photos, the BEST one wins, not the first in the list",
              score_both == score_close_only,
              f"{score_both} != {score_close_only}")
        check("no reference photos at all -> unmeasurable (None), never silently 0",
              score_none is None)
        check("passes() honours the configured threshold",
              drift.passes(score_close_only) and not drift.passes(score_far_only))
        check("an unmeasurable score (None) never passes",
              drift.passes(None) is False)

    print("\n── generate_video() never lets a stray exception past OpenRouterError ──")
    print("   (the 2026-08-13 incident: a UnicodeEncodeError from an em-dash in a")
    print("    header skipped the pipeline's except-clause entirely and left the")
    print("    reel wedged in 'generating' forever with no error recorded)")
    orig_impl = openrouter._generate_video
    for bug in (UnicodeEncodeError("latin-1", "x", 0, 1, "boom"), ConnectionError("dns fail"), ValueError("bad json")):
        openrouter._generate_video = lambda *a, _bug=bug, **k: (_ for _ in ()).throw(_bug)
        try:
            openrouter.generate_video("prompt", ["data:image/jpeg;base64,x"])
            check(f"{type(bug).__name__} -> OpenRouterError", False, "no exception raised at all")
        except openrouter.OpenRouterError:
            check(f"{type(bug).__name__} is converted to OpenRouterError", True)
        except Exception as exc:  # noqa: BLE001
            check(f"{type(bug).__name__} -> OpenRouterError", False,
                  f"escaped as {type(exc).__name__} instead — pipeline.py won't catch this")
    openrouter._generate_video = orig_impl

    print("\n── first-frame anchoring: the product-fidelity lock ──")
    print("   (OpenRouter drops EVERY input_reference when frame_images is present,")
    print("    so sending both would silently discard the anchor's companions)")
    orig_post = openrouter.requests.post
    sent = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        sent.clear()
        sent.update(json or {})
        class R:
            status_code = 200
            @staticmethod
            def json():
                return {"status": "completed", "unsigned_urls": [],
                        "usage": {"cost": 3.0}}
        return R()

    openrouter.requests.post = fake_post
    saved_key = config.OPENROUTER_API_KEY
    config.OPENROUTER_API_KEY = "test-key-not-real"
    try:
        openrouter.generate_video("p", ["img-A", "img-B"], anchor_first_frame=True)
        check("anchored: sends frame_images", "frame_images" in sent, sent.keys())
        check("anchored: NEVER also sends input_references (would be dropped)",
              "input_references" not in sent, sent.keys())
        check("anchored: pins first_frame to the FIRST (hero product) photo",
              sent.get("frame_images", [{}])[0].get("frame_type") == "first_frame"
              and sent["frame_images"][0]["image_url"]["url"] == "img-A",
              sent.get("frame_images"))

        openrouter.generate_video("p", ["img-A", "img-B"], anchor_first_frame=False)
        check("unanchored: sends every photo as input_references",
              len(sent.get("input_references", [])) == 2 and "frame_images" not in sent,
              sent.keys())

        openrouter.generate_video("p", [], anchor_first_frame=True)
        check("no photos at all: no frame_images, never a malformed empty anchor",
              "frame_images" not in sent, sent.keys())

        # The pipeline requests silent footage and muxes a TTS voice on, because
        # Seedance's own narration mispronounced words on the 2026-08-13 clips.
        openrouter.generate_video("p", ["img-A"], generate_audio=False)
        check("can request SILENT video (narration comes from the TTS model)",
              sent.get("generate_audio") is False, sent.get("generate_audio"))

        print("\n── narration: TTS says exactly the script, and falls back ──")
        calls = []

        def fake_tts_post(url, headers=None, json=None, timeout=None):
            calls.append((url, json))
            class R:
                status_code = 500 if len(calls) == 1 else 200
                content = b"" if len(calls) == 1 else b"ID3-audio-bytes"
                text = "boom"
                headers = {"Content-Type": "audio/mpeg"}
            return R()

        openrouter.requests.post = fake_tts_post
        res = openrouter.synthesize_speech("Meet the DaSh Smart Printer.")
        check("sends the script verbatim as `input`",
              calls[-1][1]["input"] == "Meet the DaSh Smart Printer.", calls[-1][1].get("input"))
        check("hits the /audio/speech endpoint", calls[-1][0].endswith("/audio/speech"), calls[-1][0])
        check("falls back to the second model when the first errors",
              calls[0][1]["model"] != calls[1][1]["model"] and res.audio_bytes == b"ID3-audio-bytes",
              [c[1]["model"] for c in calls])
        check("records a cost so the ledger sees the narration", res.cost_usd > 0, res.cost_usd)

        calls.clear()
        check("empty script never calls out at all",
              openrouter.synthesize_speech("   ").audio_bytes == b"" and not calls)
    finally:
        openrouter.requests.post = orig_post
        config.OPENROUTER_API_KEY = saved_key

    print("\n── _download() sends the API key to OpenRouter, never to a third party ──")
    print("   (the 2026-08-13 incident: the finished-clip URL is OpenRouter's own")
    print("    authenticated /content endpoint; fetching it with no Authorization")
    print("    header 401'd and threw away three already-billed generations)")
    orig_key = config.OPENROUTER_API_KEY
    config.OPENROUTER_API_KEY = "test-key-not-real"
    orig_get = openrouter.requests.get
    seen = {}

    def fake_get(url, headers=None, timeout=None):
        seen["url"], seen["headers"] = url, headers or {}
        class R:
            status_code = 200
            content = b"video-bytes"
        return R()

    openrouter.requests.get = fake_get
    try:
        openrouter._download(f"{config.OPENROUTER_BASE_URL}/videos/abc/content?index=0")
        check("OpenRouter's own content URL gets the Authorization header",
              "Bearer test-key-not-real" == seen["headers"].get("Authorization"),
              seen["headers"])

        openrouter._download("https://some-other-cdn.example.com/clip.mp4")
        check("a different host never receives the API key",
              "Authorization" not in seen["headers"], seen["headers"])
    finally:
        openrouter.requests.get = orig_get
        config.OPENROUTER_API_KEY = orig_key

    print(f"\n{'=' * 58}\n{PASS} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:", *FAIL, sep="\n  - ")
        sys.exit(1)
    print("ALL GREEN ✅")


if __name__ == "__main__":
    run()
