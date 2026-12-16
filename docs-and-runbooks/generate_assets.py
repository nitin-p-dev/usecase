"""Generate canonical dependency graph, Pillow architecture diagram, and 4 PDF runbooks."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

BASE_DIR = Path(__file__).resolve().parent
DIAGRAMS_DIR = BASE_DIR / "diagrams"
RUNBOOKS_DIR = BASE_DIR / "runbooks"
GRAPH_PATH = BASE_DIR / "graph.json"
ARCH_PNG_PATH = DIAGRAMS_DIR / "architecture.png"


def build_graph_data() -> dict[str, Any]:
    """Canonical directed dependency graph where edge A -> B means A calls B."""
    return {
        "schema_version": "1.0",
        "edge_semantics": "directed_call: source -> target means source calls target",
        "nodes": [
            {
                "id": "gateway",
                "label": "API Gateway",
                "port": 5001,
                "type": "service",
                "log_file": "logs/gateway.jsonl",
                "health_url": "http://127.0.0.1:5001/health",
            },
            {
                "id": "auth",
                "label": "Auth Service",
                "port": 5002,
                "type": "service",
                "log_file": "logs/auth.jsonl",
                "health_url": "http://127.0.0.1:5002/health",
            },
            {
                "id": "order",
                "label": "Order Service",
                "port": 5003,
                "type": "service",
                "log_file": "logs/order.jsonl",
                "health_url": "http://127.0.0.1:5003/health",
            },
            {
                "id": "inventory",
                "label": "Inventory Service",
                "port": 5004,
                "type": "service",
                "log_file": "logs/inventory.jsonl",
                "health_url": "http://127.0.0.1:5004/health",
            },
            {
                "id": "payment",
                "label": "Payment Service",
                "port": 5005,
                "type": "service",
                "log_file": "logs/payment.jsonl",
                "health_url": "http://127.0.0.1:5005/health",
            },
            {
                "id": "sqlite_db",
                "label": "SQLite Inventory DB",
                "port": None,
                "type": "database",
                "storage": "logs/inventory.db",
                "health_url": None,
            },
        ],
        "edges": [
            {
                "source": "gateway",
                "target": "auth",
                "protocol": "HTTP",
                "label": "POST /verify",
                "timeout_ms": 1500,
            },
            {
                "source": "gateway",
                "target": "order",
                "protocol": "HTTP",
                "label": "POST /create",
                "timeout_ms": 2500,
            },
            {
                "source": "order",
                "target": "inventory",
                "protocol": "HTTP",
                "label": "POST /reserve",
                "timeout_ms": 2000,
            },
            {
                "source": "order",
                "target": "payment",
                "protocol": "HTTP",
                "label": "POST /charge",
                "timeout_ms": 2000,
            },
            {
                "source": "inventory",
                "target": "sqlite_db",
                "protocol": "SQLite",
                "label": "Semaphore(5) R/W",
                "timeout_ms": 500,
            },
        ],
        "endpoint_map": {
            "/checkout": {
                "method": "POST",
                "entry_service": "gateway",
                "authenticated": True,
                "dependencies": ["auth", "order"],
                "transitive_dependencies": ["auth", "order", "inventory", "payment", "sqlite_db"],
                "description": "Authenticated checkout flow touching all downstream services",
            },
            "/account": {
                "method": "GET",
                "entry_service": "gateway",
                "authenticated": True,
                "dependencies": ["auth"],
                "transitive_dependencies": ["auth"],
                "description": "Authenticated user account lookup depending only on Auth",
            },
            "/catalog": {
                "method": "GET",
                "entry_service": "gateway",
                "authenticated": False,
                "dependencies": [],
                "transitive_dependencies": [],
                "description": "Public static catalog served by Gateway with zero downstream dependencies",
            },
        },
    }


def _load_font(size: int, bold: bool = False, mono: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = []
    if mono:
        candidates = ["C:/Windows/Fonts/consolab.ttf" if bold else "C:/Windows/Fonts/consola.ttf"]
    elif bold:
        candidates = ["C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/arialbd.ttf"]
    else:
        candidates = ["C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf"]

    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                pass
    return ImageFont.load_default()


def _draw_arrow(
    draw: ImageDraw.ImageDraw,
    start: tuple[int, int],
    end: tuple[int, int],
    label: str,
    font_label: ImageFont.ImageFont,
    line_color: str = "#1E293B",
    pill_bg: str = "#EFF6FF",
    pill_border: str = "#3B82F6",
    label_t: float = 0.5,
) -> None:
    x1, y1 = start
    x2, y2 = end
    draw.line([(x1, y1), (x2, y2)], fill=line_color, width=4)

    angle = math.atan2(y2 - y1, x2 - x1)
    head_len = 16
    head_angle = math.pi / 7
    p1 = (x2 - head_len * math.cos(angle - head_angle), y2 - head_len * math.sin(angle - head_angle))
    p2 = (x2 - head_len * math.cos(angle + head_angle), y2 - head_len * math.sin(angle + head_angle))
    draw.polygon([(x2, y2), p1, p2], fill=line_color)

    mx = int(x1 + (x2 - x1) * label_t)
    my = int(y1 + (y2 - y1) * label_t)
    bbox = draw.textbbox((0, 0), label, font=font_label)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    pad_x, pad_y = 10, 6
    rect = [mx - tw // 2 - pad_x, my - th // 2 - pad_y, mx + tw // 2 + pad_x, my + th // 2 + pad_y]
    draw.rounded_rectangle(rect, radius=8, fill=pill_bg, outline=pill_border, width=2)
    draw.text((mx - tw // 2, my - th // 2 - 2), label, fill="#0F172A", font=font_label)


def _draw_service_box(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    title: str,
    subtitle: str,
    lines: list[str],
    accent_color: str,
    badge: str,
    fonts: dict[str, ImageFont.ImageFont],
) -> None:
    x1, y1, x2, y2 = box
    # Soft shadow
    draw.rounded_rectangle([x1 + 4, y1 + 5, x2 + 4, y2 + 5], radius=14, fill="#CBD5E1")
    # Card surface
    draw.rounded_rectangle([x1, y1, x2, y2], radius=14, fill="#FFFFFF", outline=accent_color, width=3)
    # Top header strip
    draw.rounded_rectangle([x1, y1, x2, y1 + 46], radius=14, fill=accent_color)
    draw.rectangle([x1, y1 + 28, x2, y1 + 46], fill=accent_color)

    draw.text((x1 + 16, y1 + 11), title, fill="#FFFFFF", font=fonts["card_title"])
    if badge:
        bb = draw.textbbox((0, 0), badge, font=fonts["badge"])
        bw = bb[2] - bb[0]
        bx1 = x2 - bw - 26
        draw.rounded_rectangle([bx1, y1 + 10, x2 - 12, y1 + 36], radius=8, fill="#0F172A")
        draw.text((bx1 + 7, y1 + 13), badge, fill="#F8FAFC", font=fonts["badge"])

    draw.text((x1 + 16, y1 + 58), subtitle, fill="#334155", font=fonts["card_sub"])
    y_cursor = y1 + 88
    for line in lines:
        draw.text((x1 + 16, y_cursor), line, fill="#0F172A", font=fonts["mono_sm"])
        y_cursor += 24


def generate_architecture_diagram(output_path: Path) -> None:
    """Render a clean, high-contrast architecture PNG diagram via Pillow."""
    DIAGRAMS_DIR.mkdir(parents=True, exist_ok=True)
    width, height = 1980, 980
    img = Image.new("RGB", (width, height), color="#F8FAFC")
    draw = ImageDraw.Draw(img)

    fonts = {
        "h1": _load_font(30, bold=True),
        "h2": _load_font(18, bold=False),
        "card_title": _load_font(20, bold=True),
        "card_sub": _load_font(15, bold=True),
        "badge": _load_font(14, bold=True, mono=True),
        "mono_sm": _load_font(13, bold=False, mono=True),
        "arrow": _load_font(13, bold=True, mono=True),
        "footer_title": _load_font(17, bold=True),
        "footer": _load_font(15, bold=False, mono=True),
    }

    # Subtle grid dots for blueprint clarity
    for gx in range(30, width, 40):
        for gy in range(110, 810, 40):
            draw.ellipse([gx - 1, gy - 1, gx + 1, gy + 1], fill="#CBD5E1")

    # Top Header Banner
    draw.rectangle([0, 0, width, 96], fill="#0F172A")
    draw.text(
        (40, 18),
        "CrashLens (Team Nexus) - Live 5-Service Sandbox Architecture",
        fill="#FFFFFF",
        font=fonts["h1"],
    )
    draw.text(
        (40, 58),
        "Canonical Dependency Graph (A -> B means A calls B) | Local Single-Machine Runtime | X-Trace-Id Propagated",
        fill="#94A3B8",
        font=fonts["h2"],
    )

    # Boxes coordinates with wide horizontal channels for crisp arrow labels
    boxes = {
        "traffic": (40, 330, 305, 550),
        "gateway": (420, 325, 700, 555),
        "auth": (860, 165, 1150, 355),
        "order": (860, 485, 1150, 675),
        "inventory": (1325, 335, 1615, 525),
        "payment": (1325, 580, 1615, 770),
        "sqlite_db": (1755, 345, 1945, 515),
    }

    # Draw service & DB cards
    _draw_service_box(
        draw,
        boxes["traffic"],
        "Traffic Generator",
        "sandbox/traffic_gen.py",
        ["POST /checkout @ 500ms", "GET  /account  @ 1500ms", "GET  /catalog  @ 2000ms", "Async httpx load driver"],
        "#334155",
        "LOAD",
        fonts,
    )
    _draw_service_box(
        draw,
        boxes["gateway"],
        "gateway",
        "API Gateway (sandbox/gateway.py)",
        ["POST /checkout (auth+order)", "GET  /account  (auth only)", "GET  /catalog  (static 200)", "Retry logger -> gateway.jsonl"],
        "#1D4ED8",
        ":5001",
        fonts,
    )
    _draw_service_box(
        draw,
        boxes["auth"],
        "auth",
        "Auth Service (sandbox/auth.py)",
        ["POST /verify (<20ms SLA)", "Fault: /admin/fault/latency", "Fault: /admin/fault/token_expiry", "Log: logs/auth.jsonl"],
        "#0284C7",
        ":5002",
        fonts,
    )
    _draw_service_box(
        draw,
        boxes["order"],
        "order",
        "Order Service (sandbox/order.py)",
        ["POST /create (2.0s timeouts)", "Fault: /admin/fault/kill (503)", "Clear: /admin/fault/clear", "Log: logs/order.jsonl"],
        "#7C3AED",
        ":5003",
        fonts,
    )
    _draw_service_box(
        draw,
        boxes["inventory"],
        "inventory",
        "Inventory (sandbox/inventory.py)",
        ["POST /reserve (0.5s wait)", "asyncio.Semaphore(5) pool", "Fault: /admin/fault/pool_exhaust", "Fix: /admin/fault/restore_pool"],
        "#D97706",
        ":5004",
        fonts,
    )
    _draw_service_box(
        draw,
        boxes["payment"],
        "payment",
        "Payment (sandbox/payment.py)",
        ["POST /charge (reads config)", "Config: payment_config.json", "Fault: /admin/fault/bad_config", "Fix: /admin/config/rollback"],
        "#059669",
        ":5005",
        fonts,
    )

    # SQLite Database Card
    sx1, sy1, sx2, sy2 = boxes["sqlite_db"]
    draw.rounded_rectangle([sx1 + 4, sy1 + 5, sx2 + 4, sy2 + 5], radius=14, fill="#CBD5E1")
    draw.rounded_rectangle([sx1, sy1, sx2, sy2], radius=14, fill="#FEF2F2", outline="#DC2626", width=3)
    draw.rounded_rectangle([sx1, sy1, sx2, sy1 + 46], radius=14, fill="#DC2626")
    draw.rectangle([sx1, sy1 + 28, sx2, sy1 + 46], fill="#DC2626")
    draw.text((sx1 + 14, sy1 + 11), "sqlite_db", fill="#FFFFFF", font=fonts["card_title"])
    draw.text((sx1 + 14, sy1 + 60), "Local SQLite DB", fill="#7F1D1D", font=fonts["card_sub"])
    draw.text((sx1 + 14, sy1 + 92), "logs/inventory.db", fill="#0F172A", font=fonts["mono_sm"])
    draw.text((sx1 + 14, sy1 + 116), "WAL mode R/W", fill="#0F172A", font=fonts["mono_sm"])
    draw.text((sx1 + 14, sy1 + 140), "Table: inventory", fill="#0F172A", font=fonts["mono_sm"])

    # Draw arrows cleanly between exact box borders with centered pills
    _draw_arrow(
        draw,
        (boxes["traffic"][2] + 3, 440),
        (boxes["gateway"][0] - 3, 440),
        "HTTP",
        fonts["arrow"],
        pill_bg="#F1F5F9",
        pill_border="#64748B",
    )
    _draw_arrow(
        draw,
        (boxes["gateway"][2] + 3, 390),
        (boxes["auth"][0] - 3, 260),
        "POST /verify",
        fonts["arrow"],
        pill_bg="#EFF6FF",
        pill_border="#2563EB",
    )
    _draw_arrow(
        draw,
        (boxes["gateway"][2] + 3, 490),
        (boxes["order"][0] - 3, 580),
        "POST /create",
        fonts["arrow"],
        pill_bg="#F5F3FF",
        pill_border="#7C3AED",
    )
    _draw_arrow(
        draw,
        (boxes["order"][2] + 3, 545),
        (boxes["inventory"][0] - 3, 430),
        "POST /reserve",
        fonts["arrow"],
        pill_bg="#FFF7ED",
        pill_border="#EA580C",
    )
    _draw_arrow(
        draw,
        (boxes["order"][2] + 3, 620),
        (boxes["payment"][0] - 3, 675),
        "POST /charge",
        fonts["arrow"],
        pill_bg="#ECFDF5",
        pill_border="#059669",
    )
    _draw_arrow(
        draw,
        (boxes["inventory"][2] + 3, 430),
        (boxes["sqlite_db"][0] - 3, 430),
        "SQL Pool(5)",
        fonts["arrow"],
        pill_bg="#FEF2F2",
        pill_border="#DC2626",
    )

    # Footer Endpoint Blast-Radius Panel
    draw.rounded_rectangle([45, 815, width - 45, 945], radius=12, fill="#FFFFFF", outline="#94A3B8", width=2)
    draw.text(
        (68, 830),
        "Endpoint Dependency Map & Blast-Radius Isolation (graph.json -> endpoint_map)",
        fill="#0F172A",
        font=fonts["footer_title"],
    )
    draw.text(
        (68, 862),
        "POST /checkout  ->  gateway -> auth + order -> inventory + payment -> sqlite_db   [Impacted by all 4 fault scenarios]",
        fill="#1E293B",
        font=fonts["footer"],
    )
    draw.text(
        (68, 888),
        "GET  /account   ->  gateway -> auth                                              [Impacted only by Auth faults]",
        fill="#1E293B",
        font=fonts["footer"],
    )
    draw.text(
        (68, 914),
        "GET  /catalog   ->  gateway (static 200 OK, zero downstream dependencies)        [Proves partial blast radius]",
        fill="#047857",
        font=fonts["footer"],
    )

    img.save(output_path, format="PNG")


RUNBOOKS = [
    {
        "filename": "inventory-db-pool.pdf",
        "id": "RB-001",
        "title": "Inventory DB Connection Pool Exhaustion",
        "service": "inventory (:5004)",
        "severity": "CRITICAL",
        "signature": "pool exhausted|semaphore timeout",
        "action": "restore_pool",
        "endpoint": "POST http://127.0.0.1:5004/admin/fault/restore_pool",
        "symptoms": (
            "Gateway (:5001) emits heavy bursts of HTTP 502/504 errors on POST /checkout (50-100+ lines), "
            "and Order (:5003) logs downstream failures on POST /reserve. Inventory (:5004) stays relatively "
            "quiet due to rate-limited logging, yet holds the earliest T0 CRITICAL event."
        ),
        "root_cause": (
            "All 5 permits in Inventory's asyncio.Semaphore(5) connection pool guarding logs/inventory.db "
            "are leaked or held. New /reserve calls block for 0.5s and fail with 503 semaphore timeout. "
            "GET /account and GET /catalog remain healthy, confirming partial blast radius on /checkout."
        ),
        "remediation": [
            "1. Confirm earliest T0 root event matches signature: pool exhausted|semaphore timeout in logs/inventory.jsonl.",
            "2. Verify Inventory /health reports active_faults=['pool_exhaust'].",
            "3. Execute automated remediation action restore_pool via POST http://127.0.0.1:5004/admin/fault/restore_pool.",
            "4. Confirm response reports available_permits=5 and db_verified=true.",
        ],
        "verification": (
            "Send POST http://127.0.0.1:5001/checkout and verify HTTP 200 OK. Check GET http://127.0.0.1:5004/health "
            "shows status='healthy' and active_faults=[]."
        ),
    },
    {
        "filename": "payment-config-rollback.pdf",
        "id": "RB-002",
        "title": "Payment Invalid Configuration Rollout (v2)",
        "service": "payment (:5005)",
        "severity": "HIGH",
        "signature": "PAYMENT_TIMEOUT_MS=0|config v2",
        "action": "rollback_config",
        "endpoint": "POST http://127.0.0.1:5005/admin/config/rollback",
        "symptoms": (
            "POST /checkout fails immediately with HTTP 502 at Gateway (:5001) and HTTP 502 at Order (:5003), "
            "while GET /account and GET /catalog continue returning 200 OK. Payment logs HTTP 500 errors."
        ),
        "root_cause": (
            "A defective configuration rollout updated sandbox/payment_config.json to version v2 with "
            "PAYMENT_TIMEOUT_MS=0. Every POST /charge call rejects the invalid zero timeout with HTTP 500 "
            "and logs 'Payment gateway error: invalid PAYMENT_TIMEOUT_MS=0 in config v2'."
        ),
        "remediation": [
            "1. Match log signature PAYMENT_TIMEOUT_MS=0|config v2 in logs/payment.jsonl.",
            "2. Inspect sandbox/payment_config.json or GET http://127.0.0.1:5005/health (config_version='v2').",
            "3. Execute automated remediation action rollback_config via POST http://127.0.0.1:5005/admin/config/rollback.",
            "4. Confirm config diff shows version v2 -> v1 and PAYMENT_TIMEOUT_MS 0 -> 2000.",
        ],
        "verification": (
            "Verify GET http://127.0.0.1:5005/health returns config_version='v1' and status='healthy', and "
            "POST http://127.0.0.1:5001/checkout succeeds with 200 OK."
        ),
    },
    {
        "filename": "auth-latency-cascade.pdf",
        "id": "RB-003",
        "title": "Auth Latency Breach & Token Expiry Cascade",
        "service": "auth (:5002)",
        "severity": "HIGH",
        "signature": "Auth latency breach|token verification slow|401",
        "action": "clear_auth_fault",
        "endpoint": "POST http://127.0.0.1:5002/admin/fault/clear",
        "symptoms": (
            "Both authenticated routes (POST /checkout and GET /account) fail with HTTP 502/504 timeouts or "
            "HTTP 401 Unauthorized, while unauthenticated GET /catalog continues returning 200 OK."
        ),
        "root_cause": (
            "Auth (:5002) is either injecting excessive async sleep latency (>1500ms Gateway verify timeout) "
            "causing 'Auth latency breach: token verification slow' errors, or rejecting valid tokens with "
            "401 Unauthorized due to token_expiry fault activation."
        ),
        "remediation": [
            "1. Match log signature Auth latency breach|token verification slow|401 in logs/auth.jsonl.",
            "2. Check GET http://127.0.0.1:5002/health for active_faults ('latency:*' or 'token_expiry').",
            "3. Execute automated remediation action clear_auth_fault via POST http://127.0.0.1:5002/admin/fault/clear.",
            "4. Confirm /verify latency returns below 20ms SLA and 401 rejections stop.",
        ],
        "verification": (
            "Verify GET http://127.0.0.1:5001/account and POST http://127.0.0.1:5001/checkout both return "
            "HTTP 200 OK with auth avg_latency_ms < 20ms."
        ),
    },
    {
        "filename": "order-service-unhealthy.pdf",
        "id": "RB-004",
        "title": "Order Service Unhealthy / 503 Outage",
        "service": "order (:5003)",
        "severity": "CRITICAL",
        "signature": "Order service unhealthy|503",
        "action": "restart_order",
        "endpoint": "POST http://127.0.0.1:5003/admin/fault/clear",
        "symptoms": (
            "POST /checkout fails at Gateway (:5001) with 502 cascade retries, while GET /account and "
            "GET /catalog remain 200 OK. Order (:5003) /health and /create return HTTP 503 unhealthy."
        ),
        "root_cause": (
            "Order (:5003) entered an unhealthy/killed state (via /admin/fault/kill or process crash), "
            "short-circuiting all POST /create requests with HTTP 503 before calling Inventory or Payment."
        ),
        "remediation": [
            "1. Match log signature Order service unhealthy|503 in logs/order.jsonl and confirm /health returns 503.",
            "2. Execute automated remediation action restart_order: call POST http://127.0.0.1:5003/admin/fault/clear.",
            "3. If Order (:5003) process is unreachable, respawn `python -m uvicorn sandbox.order:app --port 5003`.",
            "4. Verify Order /health transitions back to HTTP 200 OK.",
        ],
        "verification": (
            "Confirm GET http://127.0.0.1:5003/health returns 200 OK (status='healthy') and "
            "POST http://127.0.0.1:5001/checkout returns 200 OK."
        ),
    },
]


def generate_runbook_pdf(spec: dict[str, Any], out_path: Path) -> None:
    """Create a clean 1-page PDF runbook using reportlab."""
    RUNBOOKS_DIR.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(
        str(out_path),
        pagesize=letter,
        leftMargin=0.6 * inch,
        rightMargin=0.6 * inch,
        topMargin=0.5 * inch,
        bottomMargin=0.45 * inch,
        title=f"{spec['id']} - {spec['title']}",
        author="CrashLens (Team Nexus)",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "RunbookTitle",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=16,
        leading=20,
        textColor=colors.HexColor("#0F172A"),
        spaceAfter=4,
    )
    subtitle_style = ParagraphStyle(
        "RunbookSubtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9.5,
        textColor=colors.HexColor("#475569"),
        spaceAfter=10,
    )
    section_style = ParagraphStyle(
        "SectionHeader",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=11,
        leading=14,
        textColor=colors.HexColor("#1E3A8A"),
        spaceBefore=9,
        spaceAfter=4,
    )
    body_style = ParagraphStyle(
        "BodyTextClean",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9.5,
        leading=13,
        textColor=colors.HexColor("#1E293B"),
        spaceAfter=4,
    )
    step_style = ParagraphStyle(
        "StepText",
        parent=body_style,
        leftIndent=10,
        spaceAfter=3,
    )
    table_key_style = ParagraphStyle(
        "TableKey",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8.2,
        leading=10.5,
        textColor=colors.HexColor("#0F172A"),
    )
    table_val_style = ParagraphStyle(
        "TableVal",
        parent=styles["Normal"],
        fontName="Courier-Bold",
        fontSize=8.0,
        leading=10.5,
        textColor=colors.HexColor("#0F172A"),
        wordWrap="CJK",
    )
    table_url_style = ParagraphStyle(
        "TableUrl",
        parent=styles["Normal"],
        fontName="Courier",
        fontSize=7.8,
        leading=10.0,
        textColor=colors.HexColor("#0F172A"),
        wordWrap="CJK",
    )

    meta_rows = [
        [
            Paragraph("Runbook ID", table_key_style),
            Paragraph(spec["id"], table_val_style),
            Paragraph("Target Service", table_key_style),
            Paragraph(spec["service"], table_url_style),
        ],
        [
            Paragraph("Severity", table_key_style),
            Paragraph(spec["severity"], table_val_style),
            Paragraph("Remediation Action", table_key_style),
            Paragraph(spec["action"], table_val_style),
        ],
        [
            Paragraph("Log Signature", table_key_style),
            Paragraph(spec["signature"], table_val_style),
            Paragraph("Admin Endpoint", table_key_style),
            Paragraph(spec["endpoint"], table_url_style),
        ],
    ]
    meta_table = Table(meta_rows, colWidths=[1.05 * inch, 2.35 * inch, 1.25 * inch, 2.65 * inch])
    meta_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#E2E8F0")),
                ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#E2E8F0")),
                ("BACKGROUND", (1, 0), (1, -1), colors.HexColor("#F8FAFC")),
                ("BACKGROUND", (3, 0), (3, -1), colors.HexColor("#F8FAFC")),
                ("GRID", (0, 0), (-1, -1), 0.6, colors.HexColor("#94A3B8")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )

    story = [
        Paragraph(f"CrashLens Operational Runbook: {spec['title']}", title_style),
        Paragraph("Team Nexus Incident Response Standard | Problem Statement 5", subtitle_style),
        meta_table,
        Spacer(1, 6),
        Paragraph("1. Cascade Symptoms & Blast Radius", section_style),
        Paragraph(spec["symptoms"], body_style),
        Paragraph("2. Root Cause Mechanism", section_style),
        Paragraph(spec["root_cause"], body_style),
        Paragraph("3. Diagnostic & Automated Remediation Procedure", section_style),
    ]
    for step in spec["remediation"]:
        story.append(Paragraph(step, step_style))
    story.extend(
        [
            Paragraph("4. Post-Recovery Verification", section_style),
            Paragraph(spec["verification"], body_style),
        ]
    )

    doc.build(story)


def main() -> None:
    DIAGRAMS_DIR.mkdir(parents=True, exist_ok=True)
    RUNBOOKS_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Canonical graph.json
    graph = build_graph_data()
    GRAPH_PATH.write_text(json.dumps(graph, indent=2) + "\n", encoding="utf-8")
    print(f"[generate_assets] Wrote {GRAPH_PATH}")

    # 2. Pillow architecture diagram
    generate_architecture_diagram(ARCH_PNG_PATH)
    with Image.open(ARCH_PNG_PATH) as im:
        print(f"[generate_assets] Wrote {ARCH_PNG_PATH} ({im.size[0]}x{im.size[1]} {im.mode})")

    # 3. 4 1-page PDF runbooks
    for spec in RUNBOOKS:
        pdf_path = RUNBOOKS_DIR / spec["filename"]
        generate_runbook_pdf(spec, pdf_path)
        reader = PdfReader(str(pdf_path))
        page_count = len(reader.pages)
        text = reader.pages[0].extract_text() or ""
        assert page_count == 1, f"{pdf_path.name} expected 1 page, got {page_count}"
        assert spec["signature"] in text, f"{pdf_path.name} missing signature {spec['signature']}"
        assert spec["action"] in text, f"{pdf_path.name} missing action {spec['action']}"
        print(f"[generate_assets] Wrote {pdf_path} (pages={page_count}, text_chars={len(text)})")


if __name__ == "__main__":
    main()
