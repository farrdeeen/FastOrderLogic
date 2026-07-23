"""
services/reels
──────────────
Self-contained package for the AI Product Intro Video (reel) feature.

Everything reel-related lives under this package so the feature can be reasoned
about — and removed — in isolation. Nothing here is imported by the rest of the
app except through `routes/reels.py`, which is the only public surface.

Sub-modules
    config     — model slugs, live-pricing knobs, budgets, drift thresholds,
                 motion-prompt templates and storage paths (all env-overridable).
    store      — MySQL persistence (self-provisioning tables + CRUD).
    preprocess — Pillow "canonical framing" of uploaded product photos.
    drift      — app-controlled product-fidelity QA gate (perceptual hash).
    openrouter — the single-key OpenRouter client (video generation + Hindi TTS).
    assembly   — ffmpeg mux (video+VO) and final concat with fixed intro/outro.
    pipeline   — the async job orchestrator (per-segment generation + edits).
"""
