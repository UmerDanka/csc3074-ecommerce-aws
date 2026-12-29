"""Original stationery illustrations and optional first-run catalogue."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5


def lines(x, y, width, spacing, n):
    return "".join(
        f'<path d="M{x} {y + i * spacing}h{width}" stroke="#292c2d" opacity=".35"/>'
        for i in range(n)
    )


def artwork(color, body, angle):
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 480 375">
    <defs>
    <filter id="shadow" x="-50%" y="-50%" width="200%" height="200%"><feDropShadow dx="6" dy="12" stdDeviation="9" flood-opacity=".21"/></filter>
    <linearGradient id="shine"><stop stop-color="#000" stop-opacity=".22"/><stop offset=".28" stop-color="#fff" stop-opacity=".23"/><stop offset="1" stop-opacity=".3"/></linearGradient>
    <pattern id="dots" patternUnits="userSpaceOnUse" width="9" height="9"><circle cx="4" cy="4" r=".9" fill="#a09d94"/></pattern>
    </defs><rect width="480" height="375" fill="{color}"/>
    <g filter="url(#shadow)" transform="rotate({angle} 240 187)" font-family="Arial,sans-serif" fill="#262928">{body}</g></svg>""".encode()


def notebook(color, label):
    return f"""<rect x="154" y="67" width="180" height="252" rx="8" fill="#39342a"/>
    <rect x="151" y="60" width="180" height="255" rx="7" fill="#faf6eb"/>
    <rect x="146" y="55" width="182" height="254" rx="7" fill="{color}"/>
    <path d="M155 56v252" stroke="#151514" stroke-width="3" opacity=".15"/>
    <path d="M304 55v255" stroke="#252622" stroke-width="7" opacity=".75"/>
    <rect x="177" y="87" width="104" height="61" fill="#fffaf0"/>
    <text x="188" y="110" font-size="14" font-weight="bold">{label}</text>{lines(188, 121, 78, 8, 2)}
    <text x="180" y="285" font-size="10" fill="#fff8eb" letter-spacing="2">FOLIO / A5</text>"""


def pen(x, y, color):
    return f"""<g transform="translate({x} {y})"><rect width="23" height="241" rx="5" fill="{color}"/>
    <rect width="23" height="241" rx="5" fill="url(#shine)"/>
    <rect x="4" y="-14" width="15" height="15" rx="3" fill="#585651"/>
    <path d="M1 239h21l-9 26h-3z" fill="#8a8882"/><path d="M11 263v6" stroke="#222" stroke-width="3"/>
    <rect x="12" y="7" width="6" height="65" rx="3" fill="#dbd9d2" stroke="#64635f"/>
    <path d="M0 90h23" stroke="#444" stroke-width="3"/></g>"""


items = [
    (
        "Amber field notes",
        "Notebooks",
        "24",
        16,
        "An A5 linen notebook with 160 ruled pages, a stitched spine and elastic closure.",
        artwork("#eae7df", notebook("#d85326", "Field notes"), -13),
    ),
    (
        "Brass click pen",
        "Writing",
        "39",
        8,
        "A weighty brass barrel and a smooth 0.5 mm black refill. Made for everyday writing.",
        artwork("#e2e6df", pen(228, 63, "#d3a451"), 34),
    ),
    (
        "Dot grid pad",
        "Paper",
        "18",
        23,
        "A tear-off pad of 80 dotted sheets for sketches, plans and quick calculations.",
        artwork(
            "#eae2db",
            '<rect x="133" y="60" width="213" height="266" fill="#b49c76"/><rect x="129" y="53" width="212" height="267" fill="#fffdf4"/><rect x="141" y="86" width="188" height="220" fill="url(#dots)"/><path d="M129 62h212" stroke="#333d52" stroke-width="20"/>',
            12,
        ),
    ),
    (
        "Everyday trio",
        "Writing",
        "32",
        4,
        "Three fine-point retractable pens in slate, tomato and ivory. Black ink throughout.",
        artwork(
            "#ece8df",
            pen(184, 60, "#364051") + pen(230, 49, "#ee542b") + pen(276, 69, "#faf3df"),
            -20,
        ),
    ),
    (
        "Forest journal",
        "Notebooks",
        "28",
        11,
        "An A5 clothbound journal with blank warm-white paper and a secure elastic strap.",
        artwork("#e1e5dd", notebook("#285445", "Journal"), 11),
    ),
    (
        "Memo stack",
        "Paper",
        "14",
        19,
        "Three blocks of lightly ruled memo sheets, each in a different shade.",
        artwork(
            "#e9e5de",
            "".join(
                f'<g transform="translate({x} {y})"><rect y="9" width="163" height="159" fill="#91856e"/><rect width="163" height="159" fill="{c}"/>{lines(15, 32, 132, 15, 8)}</g>'
                for x, y, c in [
                    (112, 65, "#b9cacf"),
                    (191, 96, "#ff9165"),
                    (151, 151, "#fce298"),
                ]
            ),
            -14,
        ),
    ),
    (
        "Night sketchbook",
        "Notebooks",
        "36",
        0,
        "Heavy, uncoated sheets for pencils, graphite and ink. Opens flat on your desk.",
        artwork("#e3e4e6", notebook("#303952", "Sketchbook"), -8),
    ),
    (
        "Studio rollerball",
        "Writing",
        "29",
        6,
        "A bright vermilion rollerball with a balanced grip and a precise metal tip.",
        artwork("#f0e4d9", pen(230, 58, "#f45324"), 45),
    ),
]


def seed(store):
    for name, category, price, qty, description, image in items:
        pid = str(uuid5(NAMESPACE_URL, "folio/" + name))
        if store.product(pid):
            continue
        key = f"media/{pid}.svg"
        store.s3.put_object(
            Bucket=store.bucket, Key=key, Body=image, ContentType="image/svg+xml"
        )
        store.save(
            {
                "product_id": pid,
                "product_name": name,
                "price": Decimal(price),
                "stock_quantity": qty,
                "updated_at": datetime.now(UTC).isoformat(),
                "category": category,
                "description": description,
                "image_key": key,
            },
            None,
        )
