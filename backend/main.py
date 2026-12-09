from dotenv import load_dotenv
load_dotenv()

import logging
import os
# Every poller (wix_sync excepted — it sets its own logger to DEBUG) logs via
# getLogger(__name__) and inherits root's default level, which is WARNING when
# never configured. That silently drops every .info() call repo-wide — "poller
# started", every "sent"/"dry-run" line — with no error, so a poller can run
# correctly and still look dead. setLevel alone isn't enough either: without a
# handler on root, records that make it past the level check still have
# nowhere to go (verified live — zero non-wix_sync log lines ever reached the
# journal). basicConfig gives root both a level and a handler in one call.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

from fastapi.middleware.cors import CORSMiddleware
from fastapi import FastAPI
from routes import orders
from routes import wix_sync
from routes import zoho
from routes.dropdowns import router as dropdowns_router
from routes import address_routes
from routes import customers
from routes import states
from routes.wix_sync import start_wix_auto_sync
from routes.device_transactions import router as device_transactions_router
from routes.delhivery import router as delhivery_router
from routes.ekart import router as ekart_router
from routes.couriers import router as couriers_router
from routes import webhook as webhook_router
from routes import dashboard as dashboard_router 
from routes.chat import router as chat_api_router
from routes.chat_router import router as chat_control_router
from routes.knowledge import router as knowledge_router
from routes.razorpay_webhook import router as razorpay_router
from routes.serial_search import router as serial_search_router
from routes.payment_webhook import router as payment_webhook_router
from routes.media import router as media_router
from routes.datafeed import router as datafeed_router
from routes.auth import router as auth_router
from routes.notifications import router as notifications_router
from services.order_notification_poller import start_order_notify_poller
from services.chat_followup_poller import start_chat_followup_poller
from services.affiliate_lead_poller import start_affiliate_lead_poller
from services.abandoned_cart_poller import start_abandoned_cart_poller
from services.chat_summary_scheduler import start_daily_chat_summary_scheduler
from routes.affiliate_webhook import router as affiliate_webhook_router
from routes.reels import router as reels_router
from routes.marketing import router as marketing_router
from routes.marketing import ws_router as marketing_ws_router
from routes.marketing_oauth import router as marketing_oauth_router
from routes.pricing import router as pricing_router
from routes.leads import router as leads_router
from routes.indiamart import router as indiamart_router
from routes.indiamart import push_router as indiamart_push_router
from routes.bulk_orders import router as bulk_orders_router
from routes.calling import router as calling_router
from routes.calling import ws_router as calling_ws_router
from services.indiamart_leads import start_indiamart_poller




app = FastAPI(title="mTm DaSh CRM Backend")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # Lets the dev frontend (another origin) read download filenames.
    expose_headers=["Content-Disposition"],
)

app.include_router(media_router)
app.include_router(datafeed_router)
app.include_router(auth_router)
app.include_router(notifications_router)
app.include_router(orders.router)
app.include_router(wix_sync.router)
app.include_router(zoho.router)
app.include_router(dropdowns_router, prefix="/dropdowns")
app.include_router(address_routes.router)
app.include_router(customers.router)
app.include_router(states.router)
app.include_router(device_transactions_router)
app.include_router(delhivery_router)
app.include_router(ekart_router)
app.include_router(couriers_router)
app.include_router(chat_api_router)
app.include_router(knowledge_router)
app.include_router(webhook_router.router)
app.include_router(dashboard_router.router) 
app.include_router(chat_control_router)
app.include_router(razorpay_router)
app.include_router(serial_search_router)
app.include_router(payment_webhook_router)
app.include_router(affiliate_webhook_router)
app.include_router(reels_router)
app.include_router(marketing_router)
# Separate router: a browser websocket cannot satisfy require_super_admin,
# and this socket carries only a version number.
app.include_router(marketing_ws_router)
app.include_router(marketing_oauth_router)
# Retail and wholesale are one price book behind one Pricing tab. Mounted twice:
# /pricing is the name it goes by now, /wholesale-pricing keeps a dashboard that
# was already open when the deploy landed from 404-ing on its next poll.
app.include_router(pricing_router, prefix="/pricing")
app.include_router(pricing_router, prefix="/wholesale-pricing")
app.include_router(leads_router)
# The push endpoint carries its secret in the path and so cannot sit behind the
# marketing page permission the rest of the IndiaMART API uses — separate router,
# registered first so its literal /push/{identifier} is matched before anything
# parameterised. See routes/indiamart.py.
app.include_router(indiamart_push_router)
app.include_router(indiamart_router)
app.include_router(bulk_orders_router)
from routes.sql_console import router as sql_console_router
app.include_router(sql_console_router)
from routes.quotation import router as quotation_router
app.include_router(quotation_router)
from routes.profit import router as profit_router, start_unit_cost_freezer
app.include_router(profit_router)
from routes.review_moderation import router as review_moderation_router
app.include_router(review_moderation_router)
# Calling module. Entirely additive: remove these two lines and drop its four
# tables and the chat/WhatsApp product is untouched.
app.include_router(calling_router)
# Separate router for the same reason marketing has one: a browser websocket
# cannot satisfy require_page, and this socket carries only a version number.
app.include_router(calling_ws_router)
# Mac Payment Approvals — OFF by default (Super Admin switch). The worker router
# authenticates with its own revocable credential, not Clerk.
from routes.mac_payments import router as mac_payments_router, worker_router as mac_worker_router
app.include_router(mac_worker_router)
app.include_router(mac_payments_router)
from routes.inbox import router as inbox_router
app.include_router(inbox_router)

# Customer chat app (PWA at /c/): /app for customers, /app-admin for the dashboard.
from routes.customer_app import router as customer_app_router, admin_router as customer_app_admin_router
app.include_router(customer_app_router)
app.include_router(customer_app_admin_router)
# The PWA's built files. Served by FastAPI (reached as /api/capp/ through the VM
# Apache) because the VM vhost's SPA fallback rewrites every unknown path —
# including real files under /c/ — to the dashboard's index.html, and that
# config needs root to change. The host maps chat.dashproai.com/c/ here.
from fastapi.staticfiles import StaticFiles as _CappStatic
from pathlib import Path as _CappPath
_CAPP_DIR = _CappPath(__file__).resolve().parent.parent / "frontend" / "dist" / "c"


# index.html with the brand's name + logo as title / Open Graph tags, so a shared
# install link previews as the app (WhatsApp etc. don't run JS). Registered
# before the mount so it wins for the page itself; assets still come from the mount.
@app.get("/capp/", include_in_schema=False)
@app.get("/capp/index.html", include_in_schema=False)
def _capp_index():
    import html as _html
    from fastapi.responses import HTMLResponse
    from database import SessionLocal
    from services import customer_app as _capp

    page = (_CAPP_DIR / "index.html").read_text()
    try:
        with SessionLocal() as _d:
            b = _capp.get_brand(_d)
    except Exception:
        b = {"name": "Chat", "icon_512": ""}
    name = _html.escape(b["name"])
    image = _html.escape(b.get("icon_512") or "https://chat.dashproai.com/c/icon-512.png")
    desc = f"Chat with {name} — orders, payments and support."
    tags = (
        f'<meta name="description" content="{desc}" />'
        f'<meta property="og:type" content="website" />'
        f'<meta property="og:url" content="https://chat.dashproai.com/" />'
        f'<meta property="og:title" content="{name}" />'
        f'<meta property="og:description" content="{desc}" />'
        f'<meta property="og:image" content="{image}" />'
        f'<meta property="og:image:width" content="512" /><meta property="og:image:height" content="512" />'
        f'<meta name="twitter:card" content="summary" />'
    )
    page = page.replace("<title>Chat</title>", f"<title>{name}</title>{tags}", 1)
    return HTMLResponse(page, headers={"Cache-Control": "no-cache"})


app.mount(
    "/capp",
    _CappStatic(directory=str(_CAPP_DIR), html=True, check_dir=False),
    name="customer-app",
)

@app.get("/")
def home():
    return {"message": "Backend running"}


@app.on_event("startup")
async def on_startup():
    # Customer chat app: app_devices/app_otps/app_settings + chat_sessions.channel.
    # Idempotent; provisioned at boot so the first login is not on the DDL path.
    try:
        from database import SessionLocal as _S
        from services import customer_app as _capp
        _d = _S()
        try:
            _capp.ensure_schema(_d)
        finally:
            _d.close()
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Customer app schema provisioning failed: %s", exc)

    # The brain's two MySQL tables provision themselves (idempotent). Doing it
    # here as well as lazily keeps the first customer message off the DDL path.
    try:
        from services import brain_db
        brain_db.ensure_schema()
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Brain schema provisioning failed: %s", exc)

    # Bulk orders: dispatch_templates plus orders.bulk_po / orders.bulk_party.
    # Provisioned here as well as lazily so a deploy applies the DDL on boot
    # rather than on whoever opens the page first.
    try:
        from database import SessionLocal as _Session
        from routes.bulk_orders import ensure_schema as ensure_bulk_schema
        _db = _Session()
        try:
            ensure_bulk_schema(_db)
        finally:
            _db.close()
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Bulk order schema provisioning failed: %s", exc)

    # orders.freight — the courier wallet deduction shown next to the AWB. The
    # column is provisioned here because the orders list SELECTs it: missing, it
    # 500s every /orders call, not just this feature. Safe in every gunicorn
    # worker — the weekly sweep itself is behind a MySQL GET_LOCK.
    try:
        from services import freight_sync
        freight_sync.ensure_column()
        freight_sync.start_weekly_freight_sync()
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Freight sync failed to start: %s", exc)

    # Inbox mail automation (undo/scheduled send, snooze, filters, vacation).
    # Runs in every worker; a MySQL GET_LOCK keeps each pass to one of them.
    try:
        from services import mail_automation
        mail_automation.start()
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Mail automation start failed: %s", exc)

    # Shipments board: polls both couriers for every in-flight parcel, flags
    # delayed / NDR and pushes to staff. Behind its own GET_LOCK, so one worker
    # per cycle; the alert claims are atomic UPDATEs.
    try:
        from services.shipment_tracker import start_shipment_tracker
        start_shipment_tracker()
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Shipment tracker failed to start: %s", exc)

    # Watches the price-book version counter so an edit on another gunicorn
    # worker still reaches this worker's dashboards.
    try:
        from routes.pricing import start_price_change_watcher
        start_price_change_watcher()
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Price watcher failed to start: %s", exc)

    # Same reason, for the orders table: without this, an order changed on one
    # worker never reaches the tables held open by another.
    try:
        from routes.orders import start_order_change_watcher
        start_order_change_watcher()
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Order watcher failed to start: %s", exc)

    # Profit & Ads: nightly order_items.unit_cost freeze (idempotent UPDATE).
    try:
        start_unit_cost_freezer()
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Unit cost freezer failed to start: %s", exc)

    start_wix_auto_sync()
    start_order_notify_poller()
    start_chat_followup_poller()
    start_affiliate_lead_poller()
    start_daily_chat_summary_scheduler()

    # Abandoned-cart WhatsApp reminder. Off by default (ABANDONED_CART_POLLER_ENABLED)
    # — it messages real customers on a marketing template, so it is opted into
    # per environment rather than switched on by a deploy. Safe in every gunicorn
    # worker: the cart_reminders composite primary key makes the claim atomic.
    start_abandoned_cart_poller()

    # Post-delivery product review requests (mtm-store queues, FOL sends). Off by
    # default (REVIEW_REQUESTS_ENABLED); claim-by-UPDATE makes it safe per worker.
    try:
        from services.review_requests import start_review_request_poller

        start_review_request_poller()
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Review request poller failed to start: %s", exc)

    # Scheduled WhatsApp template batches (Marketing → WhatsApp Templates). Safe
    # in every gunicorn worker: a conditional UPDATE claims each batch exactly once.
    try:
        from services.whatsapp_templates import start_wa_send_scheduler

        start_wa_send_scheduler()
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("WA template scheduler failed to start: %s", exc)

    # IndiaMART leads. The push webhook is the fast path; this poller is the
    # backstop. Safe in every gunicorn worker because a lease row decides which
    # one of them may actually call IndiaMART — their limit is one hit per five
    # minutes and the penalty is a 15-minute lockout.
    try:
        from services import indiamart_leads

        indiamart_leads.ensure_schema()
        start_indiamart_poller()
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("IndiaMART lead sync failed to start: %s", exc)

    # Pre-warm the product catalogue so first WhatsApp message is fast
    try:
        from services.product_catalogue import get_catalogue
        await get_catalogue()
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Catalogue pre-warm failed: %s", exc)

    # Warm the RAG knowledge base on a daemon thread — non-blocking so a
    # first-run embedding-model download never delays startup. Degrades silently
    # to keyword search if fastembed isn't installed.
    try:
        from services.knowledge_ingest import start_warm_seed
        start_warm_seed()
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("RAG warm-seed failed to start: %s", exc)

    try:
        from services.meta_datafeed_service import start_meta_datafeed_auto_refresh
        start_meta_datafeed_auto_refresh()
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Meta datafeed auto-refresh failed: %s", exc)

    # Marketing agent suite. The worker runs in every gunicorn worker and claims
    # mkt_work rows atomically (services/marketing/store.claim_work), so running
    # it everywhere is safe — and a row orphaned by a restart gets reclaimed once
    # its claim goes stale, which the reels ThreadPoolExecutor never does.
    # Calling module: four self-provisioning tables plus the cross-worker version
    # watcher. Wrapped like every other startup step — a calling failure must not
    # stop the chat product from booting.
    try:
        from routes.calling import start_call_watcher
        from services.calling import store as calling_store

        calling_store.ensure_schema()
        start_call_watcher()

        # ARI listener. Idles harmlessly until an Asterisk integration is added
        # through Calling → Integrations, so it is safe to start unconditionally.
        from services.calling import asterisk as calling_asterisk

        calling_asterisk.start()

        # AudioSocket bridge: where a real caller's voice reaches the AI. Idle
        # until Asterisk connects to it, so it costs nothing when unused.
        from services.calling import audio as calling_audio

        calling_audio.start(int(os.getenv("CALLING_AUDIOSOCKET_PORT", "9092")))
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Calling module failed to start: %s", exc)

    try:
        from services.marketing import store as marketing_store
        from services.marketing.insights import start_insights_scheduler
        from services.marketing.manager import start_marketing_manager_scheduler
        from services.marketing.worker import start_marketing_worker

        marketing_store.ensure_schema()
        start_marketing_worker()
        # Ad insights land an hour before the Top Manager's review, so its report
        # reads today's numbers rather than yesterday's.
        start_insights_scheduler()
        start_marketing_manager_scheduler()

        from routes.marketing import start_marketing_board_watcher

        start_marketing_board_watcher()
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Marketing suite failed to start: %s", exc)
