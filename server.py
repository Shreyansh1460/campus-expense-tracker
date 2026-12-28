import json
import os
import sqlite3
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE_DIR = Path(__file__).parent
DATA_DIR = Path(os.environ.get("DATA_DIR", BASE_DIR))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_FILE = DATA_DIR / "expenses.db"
LEGACY_JSON = BASE_DIR / "expenses.json"
HTML_FILE = BASE_DIR / "index.html"


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                amount REAL NOT NULL CHECK(amount > 0),
                note TEXT NOT NULL,
                expense_date TEXT NOT NULL,
                split_with INTEGER NOT NULL DEFAULT 1 CHECK(split_with >= 1)
            )
            """
        )
        count = conn.execute("SELECT COUNT(*) AS c FROM expenses").fetchone()["c"]
        if count == 0 and LEGACY_JSON.exists():
            try:
                legacy = json.loads(LEGACY_JSON.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                legacy = []
            for item in legacy:
                try:
                    amt = float(item["amount"])
                    note = str(item["note"]).strip()
                    d = str(item.get("date") or date.today())
                    split_with = max(1, int(item.get("split_with", 1)))
                    if amt > 0 and note:
                        conn.execute(
                            "INSERT INTO expenses (amount, note, expense_date, split_with) VALUES (?, ?, ?, ?)",
                            (amt, note, d, split_with),
                        )
                except (KeyError, TypeError, ValueError):
                    continue
        conn.commit()


def build_summary() -> dict:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, amount, note, expense_date, split_with
            FROM expenses
            ORDER BY expense_date DESC, id DESC
            """
        ).fetchall()

        monthly_rows = conn.execute(
            """
            SELECT
                substr(expense_date, 1, 7) AS month,
                SUM(amount) AS total_spent,
                SUM(CAST(amount AS REAL) / split_with) AS your_share
            FROM expenses
            GROUP BY substr(expense_date, 1, 7)
            ORDER BY month DESC
            """
        ).fetchall()

    expenses = []
    total_spent = 0.0
    your_total_share = 0.0

    for r in rows:
        amt = float(r["amount"])
        split_with = int(r["split_with"])
        share = amt / split_with
        total_spent += amt
        your_total_share += share
        expenses.append(
            {
                "id": r["id"],
                "amount": amt,
                "note": r["note"],
                "date": r["expense_date"],
                "split_with": split_with,
                "your_share": share,
            }
        )

    months = [
        {
            "month": m["month"],
            "total_spent": float(m["total_spent"]),
            "your_share": float(m["your_share"]),
        }
        for m in monthly_rows
    ]

    return {
        "expenses": expenses,
        "months": months,
        "total_spent": total_spent,
        "your_total_share": your_total_share,
    }


class ExpenseHandler(BaseHTTPRequestHandler):
    def _send_json(self, status_code: int, payload: object) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/":
            if not HTML_FILE.exists():
                self._send_json(404, {"error": "index.html missing"})
                return
            body = HTML_FILE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/expenses":
            self._send_json(200, build_summary())
            return

        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path != "/api/expenses":
            self._send_json(404, {"error": "Not found"})
            return

        length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(length)

        try:
            data = json.loads(raw_body.decode("utf-8"))
            amount = float(data["amount"])
            note = str(data["note"]).strip()
            expense_date = str(data.get("date") or date.today()).strip()
            split_with = int(data.get("split_with", 1))
        except (ValueError, KeyError, TypeError, UnicodeDecodeError):
            self._send_json(400, {"error": "Provide amount, note, optional date (YYYY-MM-DD), and split_with >= 1"})
            return

        if amount <= 0 or not note or split_with < 1 or len(expense_date) != 10:
            self._send_json(400, {"error": "Invalid amount, note, date, or split_with"})
            return

        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO expenses (amount, note, expense_date, split_with) VALUES (?, ?, ?, ?)",
                (amount, note, expense_date, split_with),
            )
            conn.commit()
            record_id = cur.lastrowid

        self._send_json(
            201,
            {
                "id": record_id,
                "amount": amount,
                "note": note,
                "date": expense_date,
                "split_with": split_with,
                "your_share": amount / split_with,
            },
        )

    def do_DELETE(self) -> None:
        path = self.path.split("?", 1)[0]
        prefix = "/api/expenses/"
        if not path.startswith(prefix):
            self._send_json(404, {"error": "Not found"})
            return

        try:
            expense_id = int(path[len(prefix):])
        except ValueError:
            self._send_json(400, {"error": "Expense ID must be an integer"})
            return

        with get_conn() as conn:
            cur = conn.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
            conn.commit()
            if cur.rowcount == 0:
                self._send_json(404, {"error": f"Expense {expense_id} not found"})
                return

        self._send_json(200, {"deleted": expense_id})


def main() -> None:
    init_db()
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    server = ThreadingHTTPServer((host, port), ExpenseHandler)
    print(f"Server running at http://{host}:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
