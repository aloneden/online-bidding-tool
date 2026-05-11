#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import hashlib
import hmac
import html
import io
import json
import os
import secrets
import socket
import sqlite3
import string
import sys
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR", BASE_DIR / "data"))
DB_PATH = DATA_DIR / "auctions.sqlite3"
STATIC_DIR = BASE_DIR / "static"

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
TOKEN_ALPHABET = string.ascii_letters + string.digits
SESSION_COOKIE = "auction_teacher"


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS auctions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL UNIQUE,
                admin_token TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                instructions TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                closed INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bids (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                auction_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                name_key TEXT NOT NULL,
                value REAL NOT NULL,
                bid REAL NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE (auction_id, name_key),
                FOREIGN KEY (auction_id) REFERENCES auctions(id) ON DELETE CASCADE
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_bids_auction ON bids(auction_id)")


def new_code(length: int = 6) -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(length))


def new_token(length: int = 22) -> str:
    return "".join(secrets.choice(TOKEN_ALPHABET) for _ in range(length))


def create_auction(title: str, instructions: str) -> sqlite3.Row:
    title = title.strip() or "Auction round"
    instructions = instructions.strip()
    with connect() as conn:
        for _ in range(20):
            code = new_code()
            admin_token = new_token()
            try:
                conn.execute(
                    """
                    INSERT INTO auctions (code, admin_token, title, instructions, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (code, admin_token, title, instructions, now_iso()),
                )
                conn.commit()
                return get_auction_by_token(admin_token, conn)
            except sqlite3.IntegrityError:
                continue
    raise RuntimeError("Could not create a unique auction code")


def get_auction_by_token(token: str, conn: sqlite3.Connection | None = None) -> sqlite3.Row | None:
    owns_conn = conn is None
    conn = conn or connect()
    try:
        return conn.execute("SELECT * FROM auctions WHERE admin_token = ?", (token,)).fetchone()
    finally:
        if owns_conn:
            conn.close()


def get_auction_by_code(code: str, conn: sqlite3.Connection | None = None) -> sqlite3.Row | None:
    owns_conn = conn is None
    conn = conn or connect()
    try:
        return conn.execute("SELECT * FROM auctions WHERE code = ?", (code.upper(),)).fetchone()
    finally:
        if owns_conn:
            conn.close()


def get_auction_summaries() -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            """
            SELECT
                a.*,
                COUNT(b.id) AS bid_count,
                MAX(b.bid) AS high_bid
            FROM auctions a
            LEFT JOIN bids b ON b.auction_id = a.id
            GROUP BY a.id
            ORDER BY a.created_at DESC
            """
        ).fetchall()


def get_bids(auction_id: int) -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            """
            SELECT *
            FROM bids
            WHERE auction_id = ?
            ORDER BY bid DESC, updated_at ASC, name COLLATE NOCASE ASC
            """,
            (auction_id,),
        ).fetchall()


def auction_payload(auction: sqlite3.Row, base_url: str) -> dict[str, Any]:
    bids = get_bids(auction["id"])
    highest_bid = bids[0]["bid"] if bids else None
    winners = [bid for bid in bids if bid["bid"] == highest_bid] if bids else []
    bid_payload = [
        {
            "name": bid["name"],
            "value": bid["value"],
            "bid": bid["bid"],
            "surplus": bid["value"] - bid["bid"],
            "created_at": bid["created_at"],
            "updated_at": bid["updated_at"],
            "is_highest": highest_bid is not None and bid["bid"] == highest_bid,
        }
        for bid in bids
    ]
    return {
        "auction": {
            "title": auction["title"],
            "code": auction["code"],
            "closed": bool(auction["closed"]),
            "instructions": auction["instructions"],
            "created_at": auction["created_at"],
            "student_url": f"{base_url}/auction/{auction['code']}",
            "admin_url": f"{base_url}/admin/{auction['admin_token']}",
        },
        "summary": {
            "count": len(bids),
            "highest_bid": highest_bid,
            "winner_count": len(winners),
            "winner_name": winners[0]["name"] if winners else None,
            "winner_value": winners[0]["value"] if winners else None,
            "winner_bid": winners[0]["bid"] if winners else None,
        },
        "bids": bid_payload,
    }


def parse_amount(value: str, label: str) -> float:
    cleaned = value.strip().replace(",", "")
    if not cleaned:
        raise ValueError(f"{label} is required.")
    try:
        amount = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"{label} must be a number.") from exc
    if not amount.is_finite():
        raise ValueError(f"{label} must be a finite number.")
    if amount < 0:
        raise ValueError(f"{label} cannot be negative.")
    return float(amount)


def format_amount(value: Any) -> str:
    if value is None:
        return "—"
    number = float(value)
    rendered = f"{number:,.2f}"
    return rendered.rstrip("0").rstrip(".")


def format_datetime(value: str) -> str:
    if not value:
        return ""
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone()
        return dt.strftime("%b %-d, %Y %-I:%M %p")
    except ValueError:
        return value


def escape(value: Any) -> str:
    return html.escape(str(value), quote=True)


def page(title: str, body: str, extra_head: str = "", scripts: str = "") -> bytes:
    document = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{escape(title)}</title>
  <link rel="stylesheet" href="/static/styles.css">
  {extra_head}
</head>
<body>
  {body}
  {scripts}
</body>
</html>
"""
    return document.encode("utf-8")


def status_badge(closed: bool) -> str:
    label = "Closed" if closed else "Open"
    klass = "closed" if closed else "open"
    return f'<span class="badge {klass}">{label}</span>'


def teacher_password() -> str:
    return os.environ.get("TEACHER_PASSWORD", "").strip()


def secret_key() -> str:
    configured = os.environ.get("SECRET_KEY", "").strip()
    if configured:
        return configured
    return "local-development-secret"


def sign_session(value: str) -> str:
    signature = hmac.new(secret_key().encode("utf-8"), value.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{value}.{signature}"


def verify_session(value: str) -> bool:
    if "." not in value:
        return False
    username, signature = value.rsplit(".", 1)
    expected = sign_session(username).rsplit(".", 1)[1]
    return hmac.compare_digest(signature, expected)


def login_page(error: str = "") -> bytes:
    notice = f'<div class="notice error">{escape(error)}</div>' if error else ""
    body = f"""
    <main class="student-shell">
      <section class="student-panel">
        <p class="eyebrow">Teacher access</p>
        <h1>Sign in</h1>
        <p class="student-instructions">Enter the teacher password to create auction rounds and view the round list.</p>
        {notice}
        <form method="post" action="/login" class="form-stack student-form">
          <label>
            <span>Password</span>
            <input name="password" type="password" required autocomplete="current-password">
          </label>
          <button class="button primary full-width" type="submit">Sign in</button>
        </form>
      </section>
    </main>
    """
    return page("Teacher sign in", body)


def teacher_home(base_url: str) -> bytes:
    auctions = get_auction_summaries()
    rows = []
    for auction in auctions:
        rows.append(
            f"""
            <tr>
              <td>
                <a class="strong-link" href="/admin/{escape(auction['admin_token'])}">{escape(auction['title'])}</a>
                <div class="subtle">Code {escape(auction['code'])}</div>
              </td>
              <td>{status_badge(bool(auction['closed']))}</td>
              <td>{auction['bid_count']}</td>
              <td>{format_amount(auction['high_bid'])}</td>
              <td>{escape(format_datetime(auction['created_at']))}</td>
            </tr>
            """
        )
    table = (
        f"""
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Round</th>
                <th>Status</th>
                <th>Bids</th>
                <th>High bid</th>
                <th>Created</th>
              </tr>
            </thead>
            <tbody>{''.join(rows)}</tbody>
          </table>
        </div>
        """
        if rows
        else '<div class="empty">No auction rounds yet.</div>'
    )
    body = f"""
    <header class="topbar">
      <div>
        <p class="eyebrow">Classroom auction tool</p>
        <h1>Bidding rounds</h1>
      </div>
      <nav class="top-actions">
        <a class="button secondary" href="{escape(base_url)}">Refresh</a>
        <form method="post" action="/logout">
          <button class="button secondary" type="submit">Sign out</button>
        </form>
      </nav>
    </header>

    <main class="shell two-column">
      <section class="panel create-panel">
        <h2>Create a round</h2>
        <form method="post" action="/auctions" class="form-stack">
          <label>
            <span>Round name</span>
            <input name="title" type="text" placeholder="First-price sealed-bid auction" autocomplete="off">
          </label>
          <label>
            <span>Instructions shown to students</span>
            <textarea name="instructions" rows="4" placeholder="Enter your private value and the bid you want to submit."></textarea>
          </label>
          <button class="button primary" type="submit">Create round</button>
        </form>
      </section>

      <section class="panel">
        <div class="section-heading">
          <div>
            <p class="eyebrow">Teacher view</p>
            <h2>Past and active rounds</h2>
          </div>
        </div>
        {table}
      </section>
    </main>
    """
    return page("Bidding rounds", body)


def admin_page(auction: sqlite3.Row, base_url: str) -> bytes:
    payload = auction_payload(auction, base_url)
    student_url = payload["auction"]["student_url"]
    status_action = "reopen" if auction["closed"] else "close"
    status_label = "Reopen bidding" if auction["closed"] else "Close bidding"
    data_json = json.dumps(payload)
    token = auction["admin_token"]
    body = f"""
    <header class="topbar">
      <div>
        <p class="eyebrow">Teacher dashboard</p>
        <h1>{escape(auction['title'])}</h1>
        <div class="top-meta">
          {status_badge(bool(auction['closed']))}
          <span>Student code {escape(auction['code'])}</span>
        </div>
      </div>
      <nav class="top-actions">
        <a class="button secondary" href="/">All rounds</a>
        <a class="button secondary" href="/admin/{escape(token)}/bids.csv">Export CSV</a>
        <form method="post" action="/admin/{escape(token)}/status">
          <input type="hidden" name="status" value="{status_action}">
          <button class="button primary" type="submit">{status_label}</button>
        </form>
      </nav>
    </header>

    <main class="shell admin-grid">
      <section class="panel share-panel">
        <div class="section-heading">
          <div>
            <p class="eyebrow">For the slide</p>
            <h2>Student QR code</h2>
          </div>
        </div>
        <img id="qr-code" class="qr" src="/qr.svg?data={quote(student_url)}" alt="QR code for student bidding page">
        <label class="copy-field">
          <span>Student link</span>
          <input id="student-link" type="url" value="{escape(student_url)}">
        </label>
        <div class="inline-actions">
          <button id="copy-link" class="button secondary" type="button">Copy link</button>
          <a id="open-student-link" class="button secondary" href="{escape(student_url)}" target="_blank" rel="noreferrer">Open form</a>
        </div>
        <p class="hint">If students are on another device, use a network or hosted URL they can reach before putting the QR code on your slide.</p>
      </section>

      <section class="panel results-panel">
        <div class="section-heading">
          <div>
            <p class="eyebrow">Live results</p>
            <h2>Round outcome</h2>
          </div>
          <span id="updated-at" class="subtle"></span>
        </div>
        <div class="stats">
          <div>
            <span>Bids</span>
            <strong id="stat-count">0</strong>
          </div>
          <div>
            <span>Highest bid</span>
            <strong id="stat-high-bid">—</strong>
          </div>
          <div>
            <span>Highest bidder</span>
            <strong id="stat-winner">—</strong>
          </div>
          <div>
            <span>Winner value</span>
            <strong id="stat-winner-value">—</strong>
          </div>
        </div>
        <div id="winner-note" class="winner-note"></div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Name</th>
                <th>Value</th>
                <th>Bid</th>
                <th>Value − bid</th>
                <th>Updated</th>
              </tr>
            </thead>
            <tbody id="bids-body"></tbody>
          </table>
        </div>
      </section>
    </main>
    """
    scripts = f"""
    <script>
      window.INITIAL_RESULTS = {data_json};
      window.RESULTS_ENDPOINT = "/api/admin/{escape(token)}/results";
    </script>
    <script src="/static/admin.js"></script>
    """
    return page(f"{auction['title']} results", body, scripts=scripts)


def student_page(
    auction: sqlite3.Row,
    error: str = "",
    values: dict[str, str] | None = None,
    saved: bool = False,
) -> bytes:
    values = values or {}
    closed = bool(auction["closed"])
    notice = ""
    if saved:
        notice = '<div class="notice success">Your bid was recorded. If you submit again with the same name, it will update your previous bid.</div>'
    if error:
        notice = f'<div class="notice error">{escape(error)}</div>'
    instructions = (
        f'<p class="student-instructions">{escape(auction["instructions"])}</p>'
        if auction["instructions"]
        else '<p class="student-instructions">Enter your private value and your bid for this round.</p>'
    )
    if closed and error:
        form = ""
    elif closed:
        form = """
        <div class="notice neutral">This auction round is closed.</div>
        """
    else:
        form = f"""
        <form method="post" action="/auction/{escape(auction['code'])}/bid" class="form-stack student-form">
          <label>
            <span>Name</span>
            <input name="name" type="text" required maxlength="80" autocomplete="name" value="{escape(values.get('name', ''))}">
          </label>
          <label>
            <span>Real value</span>
            <input name="value" type="number" required min="0" step="0.01" inputmode="decimal" value="{escape(values.get('value', ''))}">
          </label>
          <label>
            <span>Bid</span>
            <input name="bid" type="number" required min="0" step="0.01" inputmode="decimal" value="{escape(values.get('bid', ''))}">
          </label>
          <button class="button primary full-width" type="submit">Submit bid</button>
        </form>
        """
    body = f"""
    <main class="student-shell">
      <section class="student-panel">
        <p class="eyebrow">Auction round</p>
        <h1>{escape(auction['title'])}</h1>
        {instructions}
        {notice}
        {form}
      </section>
    </main>
    """
    return page(auction["title"], body)


def not_found() -> bytes:
    body = """
    <main class="student-shell">
      <section class="student-panel">
        <p class="eyebrow">Not found</p>
        <h1>That auction link does not exist.</h1>
        <p class="student-instructions">Check the QR code or ask the instructor for a fresh link.</p>
      </section>
    </main>
    """
    return page("Not found", body)


def csv_for_auction(auction: sqlite3.Row) -> bytes:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["name", "value", "bid", "surplus", "created_at", "updated_at", "highest_bid"])
    bids = get_bids(auction["id"])
    high_bid = bids[0]["bid"] if bids else None
    for bid in bids:
        writer.writerow(
            [
                bid["name"],
                bid["value"],
                bid["bid"],
                bid["value"] - bid["bid"],
                bid["created_at"],
                bid["updated_at"],
                "yes" if high_bid is not None and bid["bid"] == high_bid else "",
            ]
        )
    return output.getvalue().encode("utf-8")


class AuctionHandler(BaseHTTPRequestHandler):
    server_version = "AuctionTool/1.0"

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)

        if path == "/":
            if not self.is_teacher_authenticated():
                self.send_html(login_page())
                return
            self.send_html(teacher_home(self.base_url()))
            return

        if path == "/qr.svg":
            data = query.get("data", [""])[0]
            self.send_svg(qr_svg(data or self.base_url()))
            return

        if path == "/static/styles.css":
            self.send_static("styles.css", "text/css; charset=utf-8")
            return

        if path == "/static/admin.js":
            self.send_static("admin.js", "text/javascript; charset=utf-8")
            return

        parts = [unquote(part) for part in path.split("/") if part]
        if len(parts) == 2 and parts[0] == "admin":
            auction = get_auction_by_token(parts[1])
            if not auction:
                self.send_html(not_found(), status=404)
                return
            self.send_html(admin_page(auction, self.base_url()))
            return

        if len(parts) == 3 and parts[0] == "admin" and parts[2] == "bids.csv":
            auction = get_auction_by_token(parts[1])
            if not auction:
                self.send_html(not_found(), status=404)
                return
            filename = f"{auction['code']}-bids.csv"
            self.send_bytes(
                csv_for_auction(auction),
                "text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{filename}"'},
            )
            return

        if len(parts) == 4 and parts[:2] == ["api", "admin"] and parts[3] == "results":
            auction = get_auction_by_token(parts[2])
            if not auction:
                self.send_json({"error": "not found"}, status=404)
                return
            self.send_json(auction_payload(auction, self.base_url()))
            return

        if len(parts) == 2 and parts[0] == "auction":
            auction = get_auction_by_code(parts[1])
            if not auction:
                self.send_html(not_found(), status=404)
                return
            saved = query.get("saved", ["0"])[0] == "1"
            self.send_html(student_page(auction, saved=saved))
            return

        self.send_html(not_found(), status=404)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        parts = [unquote(part) for part in path.split("/") if part]
        form = self.read_form()

        if path == "/login":
            password = teacher_password()
            if not password:
                self.set_teacher_session()
                return
            if hmac.compare_digest(form.get("password", ""), password):
                self.set_teacher_session()
                return
            self.send_html(login_page("That password did not match."), status=401)
            return

        if path == "/logout":
            self.clear_teacher_session()
            return

        if path == "/auctions":
            if not self.is_teacher_authenticated():
                self.send_html(login_page(), status=401)
                return
            auction = create_auction(form.get("title", ""), form.get("instructions", ""))
            self.redirect(f"/admin/{auction['admin_token']}")
            return

        if len(parts) == 3 and parts[0] == "admin" and parts[2] == "status":
            auction = get_auction_by_token(parts[1])
            if not auction:
                self.send_html(not_found(), status=404)
                return
            closed = 0 if form.get("status") == "reopen" else 1
            with connect() as conn:
                conn.execute("UPDATE auctions SET closed = ? WHERE id = ?", (closed, auction["id"]))
            self.redirect(f"/admin/{parts[1]}")
            return

        if len(parts) == 3 and parts[0] == "auction" and parts[2] == "bid":
            auction = get_auction_by_code(parts[1])
            if not auction:
                self.send_html(not_found(), status=404)
                return
            if auction["closed"]:
                self.send_html(student_page(auction, error="This auction round is closed.", values=form), status=400)
                return
            try:
                name = form.get("name", "").strip()
                if not name:
                    raise ValueError("Name is required.")
                if len(name) > 80:
                    raise ValueError("Name is too long.")
                value = parse_amount(form.get("value", ""), "Real value")
                bid = parse_amount(form.get("bid", ""), "Bid")
            except ValueError as exc:
                self.send_html(student_page(auction, error=str(exc), values=form), status=400)
                return

            timestamp = now_iso()
            with connect() as conn:
                conn.execute(
                    """
                    INSERT INTO bids (auction_id, name, name_key, value, bid, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(auction_id, name_key) DO UPDATE SET
                        name = excluded.name,
                        value = excluded.value,
                        bid = excluded.bid,
                        updated_at = excluded.updated_at
                    """,
                    (auction["id"], name, name.casefold(), value, bid, timestamp, timestamp),
                )
            self.redirect(f"/auction/{auction['code']}?saved=1")
            return

        self.send_html(not_found(), status=404)

    def read_form(self) -> dict[str, str]:
        length = int(self.headers.get("Content-Length", "0") or 0)
        body = self.rfile.read(length).decode("utf-8")
        parsed = parse_qs(body, keep_blank_values=True)
        return {key: values[-1] for key, values in parsed.items()}

    def cookies(self) -> dict[str, str]:
        raw = self.headers.get("Cookie", "")
        cookies: dict[str, str] = {}
        for part in raw.split(";"):
            if "=" not in part:
                continue
            key, value = part.strip().split("=", 1)
            cookies[key] = value
        return cookies

    def is_teacher_authenticated(self) -> bool:
        if not teacher_password():
            return True
        return verify_session(self.cookies().get(SESSION_COOKIE, ""))

    def set_teacher_session(self) -> None:
        cookie = sign_session("teacher")
        self.send_response(303)
        self.send_header("Location", "/")
        self.send_header(
            "Set-Cookie",
            f"{SESSION_COOKIE}={cookie}; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000",
        )
        self.end_headers()

    def clear_teacher_session(self) -> None:
        self.send_response(303)
        self.send_header("Location", "/")
        self.send_header(
            "Set-Cookie",
            f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0",
        )
        self.end_headers()

    def base_url(self) -> str:
        public = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
        if public:
            return public
        proto = self.headers.get("X-Forwarded-Proto", "http").split(",")[0].strip()
        host = self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "localhost"
        return f"{proto}://{host}"

    def redirect(self, location: str) -> None:
        self.send_response(303)
        self.send_header("Location", location)
        self.end_headers()

    def send_html(self, body: bytes, status: int = 200) -> None:
        self.send_bytes(body, "text/html; charset=utf-8", status=status)

    def send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        self.send_bytes(json.dumps(payload).encode("utf-8"), "application/json; charset=utf-8", status=status)

    def send_svg(self, svg: str, status: int = 200) -> None:
        self.send_bytes(svg.encode("utf-8"), "image/svg+xml; charset=utf-8", status=status)

    def send_static(self, filename: str, content_type: str) -> None:
        target = STATIC_DIR / filename
        if not target.exists():
            self.send_html(not_found(), status=404)
            return
        self.send_bytes(target.read_bytes(), content_type)

    def send_bytes(
        self,
        data: bytes,
        content_type: str,
        status: int = 200,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write("[%s] %s\n" % (datetime.now().strftime("%H:%M:%S"), fmt % args))


# Small dependency-free QR generator for byte-mode, Version 1-5, ECC-L payloads.
QR_DATA_CODEWORDS = {1: 19, 2: 34, 3: 55, 4: 80, 5: 108}
QR_ECC_CODEWORDS = {1: 7, 2: 10, 3: 15, 4: 20, 5: 26}
ALIGNMENT_CENTERS = {
    1: [],
    2: [6, 18],
    3: [6, 22],
    4: [6, 26],
    5: [6, 30],
}


def qr_svg(data: str) -> str:
    try:
        matrix = make_qr(data.encode("utf-8"))
    except ValueError as exc:
        message = escape(str(exc))
        return f"""<svg xmlns="http://www.w3.org/2000/svg" width="360" height="360" viewBox="0 0 360 360">
  <rect width="360" height="360" fill="#ffffff"/>
  <text x="30" y="170" font-family="Arial, sans-serif" font-size="18" fill="#1d2733">{message}</text>
</svg>"""

    border = 4
    size = len(matrix) + border * 2
    path_parts = []
    for y, row in enumerate(matrix):
        for x, dark in enumerate(row):
            if dark:
                px = x + border
                py = y + border
                path_parts.append(f"M{px},{py}h1v1h-1z")
    path = "".join(path_parts)
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" shape-rendering="crispEdges">
  <rect width="{size}" height="{size}" fill="#ffffff"/>
  <path d="{path}" fill="#111820"/>
</svg>"""


def make_qr(data: bytes) -> list[list[bool]]:
    version = choose_qr_version(data)
    data_codewords = encode_qr_data(data, version)
    ecc = reed_solomon_remainder(data_codewords, QR_ECC_CODEWORDS[version])
    all_codewords = data_codewords + ecc
    bits = [(byte >> shift) & 1 == 1 for byte in all_codewords for shift in range(7, -1, -1)]

    modules, is_function = make_base_matrix(version)
    draw_codewords(modules, is_function, bits)

    best_matrix = None
    best_penalty = None
    for mask in range(8):
        candidate = [row[:] for row in modules]
        apply_mask(candidate, is_function, mask)
        draw_format_bits(candidate, mask)
        penalty = qr_penalty(candidate)
        if best_penalty is None or penalty < best_penalty:
            best_penalty = penalty
            best_matrix = candidate
    assert best_matrix is not None
    return best_matrix


def choose_qr_version(data: bytes) -> int:
    for version, capacity in QR_DATA_CODEWORDS.items():
        bit_length = 4 + 8 + len(data) * 8
        if bit_length <= capacity * 8:
            return version
    raise ValueError("QR data is too long; shorten the student link.")


def encode_qr_data(data: bytes, version: int) -> list[int]:
    capacity_bits = QR_DATA_CODEWORDS[version] * 8
    bits: list[int] = []
    bits += [0, 1, 0, 0]
    bits += int_to_bits(len(data), 8)
    for byte in data:
        bits += int_to_bits(byte, 8)
    terminator = min(4, capacity_bits - len(bits))
    bits += [0] * terminator
    while len(bits) % 8:
        bits.append(0)
    codewords = [bits_to_int(bits[i : i + 8]) for i in range(0, len(bits), 8)]
    pads = [0xEC, 0x11]
    pad_index = 0
    while len(codewords) < QR_DATA_CODEWORDS[version]:
        codewords.append(pads[pad_index % 2])
        pad_index += 1
    return codewords


def int_to_bits(value: int, width: int) -> list[int]:
    return [(value >> shift) & 1 for shift in range(width - 1, -1, -1)]


def bits_to_int(bits: list[int]) -> int:
    value = 0
    for bit in bits:
        value = (value << 1) | bit
    return value


def make_base_matrix(version: int) -> tuple[list[list[bool]], list[list[bool]]]:
    size = 21 + (version - 1) * 4
    modules = [[False] * size for _ in range(size)]
    is_function = [[False] * size for _ in range(size)]

    draw_finder(modules, is_function, 0, 0)
    draw_finder(modules, is_function, size - 7, 0)
    draw_finder(modules, is_function, 0, size - 7)
    draw_timing(modules, is_function)
    draw_alignment_patterns(modules, is_function, version)
    reserve_format_areas(is_function)
    modules[size - 8][8] = True
    is_function[size - 8][8] = True
    return modules, is_function


def set_module(modules: list[list[bool]], is_function: list[list[bool]], x: int, y: int, dark: bool) -> None:
    size = len(modules)
    if 0 <= x < size and 0 <= y < size:
        modules[y][x] = dark
        is_function[y][x] = True


def draw_finder(modules: list[list[bool]], is_function: list[list[bool]], left: int, top: int) -> None:
    for dy in range(-1, 8):
        for dx in range(-1, 8):
            x = left + dx
            y = top + dy
            if not (0 <= x < len(modules) and 0 <= y < len(modules)):
                continue
            dark = (
                0 <= dx <= 6
                and 0 <= dy <= 6
                and (dx in (0, 6) or dy in (0, 6) or (2 <= dx <= 4 and 2 <= dy <= 4))
            )
            set_module(modules, is_function, x, y, dark)


def draw_timing(modules: list[list[bool]], is_function: list[list[bool]]) -> None:
    size = len(modules)
    for i in range(8, size - 8):
        dark = i % 2 == 0
        set_module(modules, is_function, i, 6, dark)
        set_module(modules, is_function, 6, i, dark)


def draw_alignment_patterns(modules: list[list[bool]], is_function: list[list[bool]], version: int) -> None:
    size = len(modules)
    centers = ALIGNMENT_CENTERS[version]
    for cy in centers:
        for cx in centers:
            if (cx == 6 and cy == 6) or (cx == 6 and cy == size - 7) or (cx == size - 7 and cy == 6):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    dark = max(abs(dx), abs(dy)) != 1
                    set_module(modules, is_function, cx + dx, cy + dy, dark)


def reserve_format_areas(is_function: list[list[bool]]) -> None:
    size = len(is_function)
    coords = []
    coords += [(8, i) for i in range(0, 6)]
    coords += [(8, 7), (8, 8), (7, 8)]
    coords += [(14 - i, 8) for i in range(9, 15)]
    coords += [(size - 1 - i, 8) for i in range(0, 8)]
    coords += [(8, size - 15 + i) for i in range(8, 15)]
    coords += [(8, size - 8)]
    for x, y in coords:
        is_function[y][x] = True


def draw_codewords(modules: list[list[bool]], is_function: list[list[bool]], bits: list[bool]) -> None:
    size = len(modules)
    bit_index = 0
    upward = True
    right = size - 1
    while right >= 1:
        if right == 6:
            right -= 1
        for vertical in range(size):
            y = size - 1 - vertical if upward else vertical
            for x in (right, right - 1):
                if not is_function[y][x]:
                    modules[y][x] = bits[bit_index] if bit_index < len(bits) else False
                    bit_index += 1
        upward = not upward
        right -= 2


def draw_format_bits(modules: list[list[bool]], mask: int) -> None:
    size = len(modules)
    data = (1 << 3) | mask  # ECC-L format bits are 01.
    remainder = data
    for _ in range(10):
        remainder = (remainder << 1) ^ ((remainder >> 9) * 0x537)
    bits = ((data << 10) | remainder) ^ 0x5412

    def bit(i: int) -> bool:
        return ((bits >> i) & 1) != 0

    for i in range(0, 6):
        modules[i][8] = bit(i)
    modules[7][8] = bit(6)
    modules[8][8] = bit(7)
    modules[8][7] = bit(8)
    for i in range(9, 15):
        modules[8][14 - i] = bit(i)
    for i in range(0, 8):
        modules[8][size - 1 - i] = bit(i)
    for i in range(8, 15):
        modules[size - 15 + i][8] = bit(i)
    modules[size - 8][8] = True


def mask_bit(mask: int, x: int, y: int) -> bool:
    if mask == 0:
        return (x + y) % 2 == 0
    if mask == 1:
        return y % 2 == 0
    if mask == 2:
        return x % 3 == 0
    if mask == 3:
        return (x + y) % 3 == 0
    if mask == 4:
        return (y // 2 + x // 3) % 2 == 0
    if mask == 5:
        return (x * y) % 2 + (x * y) % 3 == 0
    if mask == 6:
        return ((x * y) % 2 + (x * y) % 3) % 2 == 0
    if mask == 7:
        return ((x + y) % 2 + (x * y) % 3) % 2 == 0
    raise ValueError(mask)


def apply_mask(modules: list[list[bool]], is_function: list[list[bool]], mask: int) -> None:
    for y, row in enumerate(modules):
        for x, _ in enumerate(row):
            if not is_function[y][x] and mask_bit(mask, x, y):
                modules[y][x] = not modules[y][x]


def qr_penalty(modules: list[list[bool]]) -> int:
    size = len(modules)
    penalty = 0

    for row in modules:
        penalty += run_penalty(row)
        penalty += finder_penalty(row)
    for x in range(size):
        column = [modules[y][x] for y in range(size)]
        penalty += run_penalty(column)
        penalty += finder_penalty(column)

    for y in range(size - 1):
        for x in range(size - 1):
            color = modules[y][x]
            if modules[y][x + 1] == color and modules[y + 1][x] == color and modules[y + 1][x + 1] == color:
                penalty += 3

    dark = sum(1 for row in modules for cell in row if cell)
    total = size * size
    penalty += (abs(dark * 20 - total * 10) // total) * 10
    return penalty


def run_penalty(line: list[bool]) -> int:
    total = 0
    run_color = line[0]
    run_length = 1
    for color in line[1:]:
        if color == run_color:
            run_length += 1
        else:
            if run_length >= 5:
                total += 3 + (run_length - 5)
            run_color = color
            run_length = 1
    if run_length >= 5:
        total += 3 + (run_length - 5)
    return total


def finder_penalty(line: list[bool]) -> int:
    penalty = 0
    pattern = [True, False, True, True, True, False, True]
    for i in range(len(line) - 6):
        if line[i : i + 7] != pattern:
            continue
        before = i >= 4 and not any(line[i - 4 : i])
        after = i + 11 <= len(line) and not any(line[i + 7 : i + 11])
        if before or after:
            penalty += 40
    return penalty


EXP_TABLE, LOG_TABLE = None, None


def gf_tables() -> tuple[list[int], list[int]]:
    global EXP_TABLE, LOG_TABLE
    if EXP_TABLE is not None and LOG_TABLE is not None:
        return EXP_TABLE, LOG_TABLE
    exp = [0] * 512
    log = [0] * 256
    value = 1
    for i in range(255):
        exp[i] = value
        log[value] = i
        value <<= 1
        if value & 0x100:
            value ^= 0x11D
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    EXP_TABLE, LOG_TABLE = exp, log
    return exp, log


def gf_mul(left: int, right: int) -> int:
    if left == 0 or right == 0:
        return 0
    exp, log = gf_tables()
    return exp[log[left] + log[right]]


def reed_solomon_generator(degree: int) -> list[int]:
    exp, _ = gf_tables()
    poly = [1]
    for i in range(degree):
        next_poly = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            next_poly[j] ^= coef
            next_poly[j + 1] ^= gf_mul(coef, exp[i])
        poly = next_poly
    return poly


def reed_solomon_remainder(data: list[int], degree: int) -> list[int]:
    generator = reed_solomon_generator(degree)
    result = [0] * degree
    for byte in data:
        factor = byte ^ result.pop(0)
        result.append(0)
        for i in range(degree):
            result[i] ^= gf_mul(generator[i + 1], factor)
    return result


def get_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the classroom auction bidding tool.")
    parser.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))
    parser.add_argument("--port", default=int(os.environ.get("PORT", "8000")), type=int)
    args = parser.parse_args()

    init_db()
    server = ThreadingHTTPServer((args.host, args.port), AuctionHandler)
    local_url = f"http://127.0.0.1:{args.port}"
    network_url = f"http://{get_lan_ip()}:{args.port}"
    print(f"Teacher dashboard: {local_url}", flush=True)
    print(f"Network URL for phones on the same Wi-Fi: {network_url}", flush=True)
    print("Press Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
