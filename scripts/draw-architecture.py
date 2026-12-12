#!/usr/bin/env python3
"""Draw docs/architecture.svg: the system architecture for DESIGN.md.

Hand-placed boxes and routed arrows, no external tools. Re-run after editing:
    python3 scripts/draw-architecture.py
The PNG beside it is rendered from this SVG (see DESIGN.md).
"""
from pathlib import Path
from xml.sax.saxutils import escape

W, H = 1580, 1090
NAVY, TEXT2, MUTED = "#0f1a2b", "#3d4a5c", "#5a6676"
LINE, BORDER = "#3d4a5c", "#c7d0cb"
GREEN, GREEN_SOFT, GREEN_DARK = "#138a5a", "#e2f2ea", "#0e5e3e"
LAV_SOFT, LAV = "#ece9fb", "#7c6bdb"
out: list[str] = []


def box(x, y, w, h, title, lines=(), fill="#ffffff", stroke=BORDER, title_color=NAVY, sw=1.5):
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"/>')
    cx = x + w / 2
    ty = y + 26 if lines else y + h / 2 + 5
    out.append(f'<text x="{cx}" y="{ty}" text-anchor="middle" font-weight="bold" font-size="15" fill="{title_color}">{escape(title)}</text>')
    for i, line in enumerate(lines):
        out.append(f'<text x="{cx}" y="{ty + 21 + i * 18}" text-anchor="middle" font-size="12.5" fill="{TEXT2}">{escape(line)}</text>')


def path(points, color=LINE, dash=None, width=1.8, head=True, both=False):
    d = "M " + " L ".join(f"{x} {y}" for x, y in points)
    marker = f'marker-end="url(#{"g" if color == GREEN else "a"})"' if head else ""
    if both:
        marker += f' marker-start="url(#{"gs" if color == GREEN else "as"})"'
    dash_attr = f'stroke-dasharray="{dash}"' if dash else ""
    out.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width}" {dash_attr} {marker}/>')


def label(x, y, text, color=MUTED, anchor="middle", size=12, weight="normal", bg=True):
    if bg:
        w = len(text) * size * 0.56 + 10
        bx = x - w / 2 if anchor == "middle" else (x - 5 if anchor == "start" else x - w + 5)
        out.append(f'<rect x="{bx}" y="{y - size}" width="{w}" height="{size + 7}" rx="3" fill="#f4f6f5"/>')
    out.append(f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-size="{size}" font-weight="{weight}" fill="{color}">{escape(text)}</text>')


def layer(y, text):
    out.append(f'<text x="28" y="{y}" font-size="12" font-weight="bold" letter-spacing="1.5" fill="{MUTED}">{text}</text>')


# Layer labels
for y, name in [(130, "CLIENTS"), (255, "EDGE"), (405, "API"), (600, "DATA"), (800, "WORKERS"), (1000, "OPS")]:
    layer(y, name)

# Clients
box(300, 90, 380, 70, "Media console (React)", ["browse · upload · lineage · live runs"])
box(740, 90, 380, 70, "Pipelines and training jobs", ["API clients registering and reading assets"])

# Edge
box(300, 220, 820, 60, "nginx gateway  ·  TLS, least_conn, re-resolves replicas, rate-limit headers")
box(1180, 220, 300, 60, "CDN", ["public assets, immutable versioned URLs"])

# API tier
box(300, 340, 820, 125, "", fill="#ffffff", stroke=BORDER)
out.append(f'<text x="710" y="364" text-anchor="middle" font-weight="bold" font-size="15" fill="{NAVY}">API tier: stateless FastAPI replicas (N ≥ 3)</text>')
for i, x in enumerate((325, 590, 855)):
    box(x, 380, 240, 70, f"replica {i + 1}", ["auth · assets · lineage · delivery", "tenant limits · SSE"], fill=GREEN_SOFT, stroke=GREEN, title_color=GREEN_DARK)

# Data
box(150, 530, 200, 125, "Redis cache", ["sessions, assets,", "lineage generations,", "rate-limit buckets"])
box(380, 530, 320, 125, "PostgreSQL (via PgBouncer)", ["source of truth: assets,", "lineage closure, tenants,", "jobs, outbox, audit"], stroke=GREEN_DARK, sw=2.2)
box(730, 530, 170, 125, "OpenSearch", ["search projection;", "falls back to", "PostgreSQL"])
box(930, 530, 190, 125, "Redis broker", ["Celery queues:", "media, media-large", "(AOF, no eviction)"])
box(1150, 530, 330, 125, "S3 / MinIO", ["object bytes, 1 KB – 10 GB", "versioned keys, multipart", "circuit breaker in the API"], stroke=GREEN, sw=2.2)

# Workers / background
box(150, 740, 230, 110, "Maintenance loop", ["reaper, upload expiry,", "tenant enforcement,", "integrity audit"], fill=LAV_SOFT, stroke=LAV)
box(410, 740, 260, 110, "Outbox dispatcher", ["publishes committed events", "exactly once per row", "(FOR UPDATE SKIP LOCKED)"], fill=LAV_SOFT, stroke=LAV)
box(900, 740, 400, 110, "Media workers (Celery)", ["FFmpeg per process group: probe, preview,", "frames, crops, thumbnails; register outputs", "+ lineage in one transaction"], fill=LAV_SOFT, stroke=LAV)

# Ops
box(150, 960, 1330, 70, "Observability", ["Prometheus (SLO recording rules, burn-rate alerts) → Alertmanager  ·  Grafana dashboards  ·  every process exposes /metrics  ·  JSON logs with request ids"], fill="#ffffff")

# --- arrows ---
# clients ↔ gateway
path([(490, 160), (490, 220)], both=True)
label(490, 197, "REST + SSE", anchor="middle")
path([(930, 160), (930, 220)], both=True)
label(930, 197, "REST", anchor="middle")
# gateway → API
path([(710, 280), (710, 340)])
# clients → CDN
path([(1120, 105), (1330, 105), (1330, 220)])
label(1225, 99, "GET public", anchor="middle")
# object bytes: clients ↔ S3 directly
path([(1120, 145), (1530, 145), (1530, 592), (1480, 592)], color=GREEN, dash="7 5", width=2.2, both=True)
label(1525, 370, "object bytes: presigned", color=GREEN_DARK, anchor="end")
label(1525, 388, "multipart PUT / GET + Range", color=GREEN_DARK, anchor="end")
label(1525, 406, "(never through the API)", color=GREEN_DARK, anchor="end")
# CDN ← S3 origin
path([(1330, 530), (1330, 280)], color=GREEN, dash="7 5", width=2.2)
label(1330, 505, "origin", color=GREEN_DARK)
# API → data
path([(330, 465), (250, 530)])
path([(540, 465), (540, 530)])
label(540, 500, "PgBouncer pool")
path([(815, 465), (815, 530)], dash="5 4")
label(815, 500, "search")
path([(1100, 465), (1240, 530)], dash="5 4")
label(1195, 495, "sign URLs only")
# dispatcher
path([(500, 740), (500, 655)])
label(500, 705, "outbox rows")
path([(600, 740), (800, 655)], dash="5 4")
path([(650, 740), (990, 655)])
label(840, 712, "publish")
# workers
path([(1000, 740), (1025, 655)], both=True)
label(1050, 705, "jobs", anchor="start")
path([(1250, 740), (1300, 655)], color=GREEN, dash="7 5", width=2.2, both=True)
label(1290, 712, "stream bytes", color=GREEN_DARK, anchor="start")
path([(1050, 850), (1050, 890), (690, 890), (690, 655)])
label(870, 884, "derived assets + lineage (one transaction)")
# maintenance
path([(265, 740), (400, 655)])
path([(265, 850), (265, 920), (1200, 920), (1200, 850)], color="#b42318", dash="5 4")
label(735, 914, "suspend tenant → SIGTERM, then SIGKILL, that tenant's process groups only", color="#b42318")

# Legend
lx, ly = 1180, 1060
out.append(f'<line x1="{lx}" y1="{ly}" x2="{lx + 30}" y2="{ly}" stroke="{LINE}" stroke-width="1.8"/>')
label(lx + 36, ly + 4, "request / control", anchor="start", bg=False)
out.append(f'<line x1="{lx + 170}" y1="{ly}" x2="{lx + 200}" y2="{ly}" stroke="{GREEN}" stroke-width="2.2" stroke-dasharray="7 5"/>')
label(lx + 206, ly + 4, "object bytes", anchor="start", bg=False)
out.append(f'<text x="150" y="{ly + 4}" font-size="12" fill="{MUTED}">PostgreSQL is the only source of truth: the search index, caches and queues can all be rebuilt from it.</text>')

defs = "".join(
    f'<marker id="{mid}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="{orient}"><path d="M0 0 L10 5 L0 10 z" fill="{col}"/></marker>'
    for mid, col, orient in [("a", LINE, "auto"), ("g", GREEN, "auto"), ("as", LINE, "auto-start-reverse"), ("gs", GREEN, "auto-start-reverse")]
)
svg = (
    f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" font-family="Verdana, Geneva, sans-serif">'
    f'<title>Scalable Media Asset Server: architecture</title><defs>{defs}</defs>'
    f'<rect width="{W}" height="{H}" fill="#f4f6f5"/>'
    f'<text x="28" y="48" font-size="22" font-weight="bold" fill="{NAVY}">Scalable Media Asset Server: architecture</text>'
    + "".join(out)
    + "</svg>"
)
Path(__file__).resolve().parent.parent.joinpath("docs", "architecture.svg").write_text(svg + "\n")
print("wrote docs/architecture.svg")
