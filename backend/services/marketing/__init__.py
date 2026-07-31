"""
services/marketing
──────────────────
The marketing agent suite: four agents (Top Manager, Social Media Manager,
Content Creator, Ad Agent) sharing one AI wallet, one connections registry and
one tool-calling runtime.

Where state lives
  • brain_config['mkt_agents'] — per-agent model / autonomy / prompt / cap
  • brain_config['mkt_wallet'] — ceiling, kill switch, per-agent caps
    (both ride brain_db's version stamp, so an edit is live on every gunicorn
    worker within ~1s without a restart — see services/brain_db.py)
  • mkt_work            — every task, creative, post, campaign, metric, report
  • mkt_wallet_events   — every rupee: LLM, image, video, TTS and ad spend
  • mkt_connections     — ad/social accounts AND MCP servers, secrets encrypted

Nothing here imports at module scope from routes/, so the worker and the
scheduler can run before the app is fully wired.
"""
