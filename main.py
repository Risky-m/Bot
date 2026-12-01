# main.py — Flask API | Python 3.11 | Render.com
# Routes: /api/validate, /api/solve, /api/status/<id>, /api/bot
# Admin bot: /gen [n], /list, /help

import os, json, time, threading, secrets, logging
from flask import Flask, request, jsonify
from flask_cors import CORS
import requests as req
import sqlite3

# ── LOGGING ──────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)
log = logging.getLogger(__name__)

# ── APP ───────────────────────────────────────────────────────────────
app = Flask(__name__)
CORS(app, origins="*")

# ── CONFIG ────────────────────────────────────────────────────────────
BOT_TOKEN   = os.environ.get("BOT_TOKEN",   "")
ADMIN_ID    = int(os.environ.get("ADMIN_ID",    "0"))
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "CHANGE_ME")
RENDER_HOST = os.environ.get("RENDER_HOST", "localhost:5000")
BOT_API     = f"https://api.telegram.org/bot{BOT_TOKEN}"
DB_PATH     = "messi.db"

# ── DATABASE ──────────────────────────────────────────────────────────
_db_lock = threading.Lock()

def get_db():
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    return con

def init_db():
    with get_db() as con:
        con.executescript("""
            CREATE TABLE IF NOT EXISTS codes (
                code        TEXT PRIMARY KEY,
                used        INTEGER DEFAULT 0,
                used_by     TEXT,
                used_at     TEXT,
                created_at  TEXT DEFAULT (datetime('now'))
            );
            CREATE TABLE IF NOT EXISTS sessions (
                id          TEXT PRIMARY KEY,
                code        TEXT,
                student_id  TEXT,
                status      TEXT DEFAULT 'running',
                log         TEXT DEFAULT '',
                created_at  TEXT DEFAULT (datetime('now'))
            );
            CREATE INDEX IF NOT EXISTS idx_codes_used ON codes(used);
            CREATE INDEX IF NOT EXISTS idx_sessions_status ON sessions(status);
        """)
    log.info("Database ready")

init_db()

# ── TELEGRAM ──────────────────────────────────────────────────────────
def tg_send(chat_id: int, text: str):
    if not BOT_TOKEN:
        return
    try:
        req.post(
            f"{BOT_API}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "HTML"},
            timeout=10
        )
    except Exception as e:
        log.warning(f"Telegram send failed: {e}")

def gen_code() -> str:
    return secrets.token_hex(4).upper()

# ── HELPERS ───────────────────────────────────────────────────────────
def _log(session_id: str, msg: str):
    try:
        with get_db() as con:
            con.execute(
                "UPDATE sessions SET log = log || ? WHERE id = ?",
                (msg + "\n", session_id)
            )
    except Exception as e:
        log.error(f"Log write error: {e}")

def _set_status(session_id: str, status: str):
    try:
        with get_db() as con:
            con.execute(
                "UPDATE sessions SET status = ? WHERE id = ?",
                (status, session_id)
            )
    except Exception as e:
        log.error(f"Status update error: {e}")

# ── PUBLIC API ────────────────────────────────────────────────────────

@app.route("/")
def health():
    return jsonify({"ok": True, "service": "messi-backend"})

@app.route("/api/validate", methods=["POST"])
def validate_code():
    data = request.get_json(silent=True) or {}
    code = str(data.get("code") or "").strip().upper()

    if not code:
        return jsonify({"ok": False, "msg": "الكود فاضي ❌"}), 400

    try:
        with get_db() as con:
            row = con.execute(
                "SELECT used FROM codes WHERE code = ?", (code,)
            ).fetchone()
    except Exception as e:
        log.error(f"DB error in validate: {e}")
        return jsonify({"ok": False, "msg": "خطأ في السيرفر ❌"}), 500

    if not row:
        return jsonify({"ok": False, "msg": "الكود غلط ❌"}), 404
    if row["used"]:
        return jsonify({"ok": False, "msg": "الكود اتستخدم قبل كده ❌"}), 403

    return jsonify({"ok": True, "msg": "الكود صح ✅"})


@app.route("/api/solve", methods=["POST"])
def solve():
    data       = request.get_json(silent=True) or {}
    code       = str(data.get("code")       or "").strip().upper()
    student_id = str(data.get("student_id") or "").strip()
    password   = str(data.get("password")   or "").strip()
    subject    = str(data.get("subject")    or "all").strip()

    if not all([code, student_id, password]):
        return jsonify({"ok": False, "msg": "بيانات ناقصة ❌"}), 400

    with _db_lock:
        try:
            with get_db() as con:
                row = con.execute(
                    "SELECT used FROM codes WHERE code = ?", (code,)
                ).fetchone()

                if not row:
                    return jsonify({"ok": False, "msg": "الكود غلط ❌"}), 404
                if row["used"]:
                    return jsonify({"ok": False, "msg": "الكود اتستخدم قبل كده ❌"}), 403

                affected = con.execute(
                    "UPDATE codes SET used=1, used_by=?, used_at=datetime('now') WHERE code=? AND used=0",
                    (student_id, code)
                ).rowcount

                if affected == 0:
                    return jsonify({"ok": False, "msg": "الكود اتستخدم للتو ❌"}), 403

        except Exception as e:
            log.error(f"DB error in solve: {e}")
            return jsonify({"ok": False, "msg": "خطأ في السيرفر ❌"}), 500

    session_id = secrets.token_hex(8)

    try:
        with get_db() as con:
            con.execute(
                "INSERT INTO sessions (id, code, student_id, status) VALUES (?,?,?,'running')",
                (session_id, code, student_id)
            )
    except Exception as e:
        log.error(f"Session create error: {e}")
        return jsonify({"ok": False, "msg": "خطأ في إنشاء الجلسة ❌"}), 500

    tg_send(ADMIN_ID,
        f"🎯 <b>تشغيل جديد</b>\n"
        f"كود: <code>{code}</code>\n"
        f"ID: <code>{student_id}</code>\n"
        f"المادة: <b>{subject}</b>"
    )

    threading.Thread(
        target=run_solver,
        args=(session_id, student_id, password, subject),
        daemon=True
    ).start()

    log.info(f"Session started: {session_id} | student: {student_id} | subject: {subject}")
    return jsonify({"ok": True, "session_id": session_id})


@app.route("/api/status/<session_id>")
def status(session_id):
    try:
        with get_db() as con:
            row = con.execute(
                "SELECT status, log FROM sessions WHERE id = ?",
                (session_id,)
            ).fetchone()
    except Exception as e:
        log.error(f"Status query error: {e}")
        return jsonify({"ok": False}), 500

    if not row:
        return jsonify({"ok": False, "msg": "جلسة غير موجودة"}), 404

    return jsonify({
        "ok":     True,
        "status": row["status"],
        "log":    row["log"] or ""
    })

# ── ADMIN API ─────────────────────────────────────────────────────────

def _check_admin(token):
    return bool(token) and token == ADMIN_TOKEN

@app.route("/api/admin/gen", methods=["POST"])
def admin_gen():
    data = request.get_json(silent=True) or {}
    if not _check_admin(data.get("token")):
        return jsonify({"ok": False, "msg": "غير مصرح"}), 403

    n = max(1, min(int(data.get("n", 1)), 100))
    codes = []

    try:
        with get_db() as con:
            for _ in range(n):
                code = gen_code()
                while con.execute(
                    "SELECT 1 FROM codes WHERE code=?", (code,)
                ).fetchone():
                    code = gen_code()
                con.execute("INSERT INTO codes (code) VALUES (?)", (code,))
                codes.append(code)
    except Exception as e:
        log.error(f"Gen error: {e}")
        return jsonify({"ok": False, "msg": "خطأ في إنشاء الأكواد"}), 500

    log.info(f"Generated {n} codes")
    return jsonify({"ok": True, "codes": codes})


@app.route("/api/admin/list")
def admin_list():
    if not _check_admin(request.args.get("token")):
        return jsonify({"ok": False, "msg": "غير مصرح"}), 403

    try:
        with get_db() as con:
            rows = con.execute(
                "SELECT code, used, used_by, used_at, created_at "
                "FROM codes ORDER BY created_at DESC LIMIT 100"
            ).fetchall()
    except Exception as e:
        log.error(f"List error: {e}")
        return jsonify({"ok": False}), 500

    return jsonify({"ok": True, "codes": [dict(r) for r in rows]})


@app.route("/api/admin/stats")
def admin_stats():
    if not _check_admin(request.args.get("token")):
        return jsonify({"ok": False}), 403

    try:
        with get_db() as con:
            total   = con.execute("SELECT COUNT(*) FROM codes").fetchone()[0]
            used    = con.execute("SELECT COUNT(*) FROM codes WHERE used=1").fetchone()[0]
            running = con.execute("SELECT COUNT(*) FROM sessions WHERE status='running'").fetchone()[0]
            done    = con.execute("SELECT COUNT(*) FROM sessions WHERE status='done'").fetchone()[0]
            errors  = con.execute("SELECT COUNT(*) FROM sessions WHERE status='error'").fetchone()[0]
    except Exception as e:
        return jsonify({"ok": False}), 500

    return jsonify({
        "ok": True,
        "codes":    {"total": total, "used": used, "available": total - used},
        "sessions": {"running": running, "done": done, "error": errors}
    })

# ── TELEGRAM WEBHOOK ──────────────────────────────────────────────────

@app.route("/api/bot", methods=["POST"])
def bot_webhook():
    update  = request.get_json(silent=True) or {}
    msg     = update.get("message") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    text    = str(msg.get("text") or "").strip()

    if not chat_id or chat_id != ADMIN_ID:
        return "ok", 200

    base = f"https://{RENDER_HOST}"

    try:
        if text.startswith("/gen"):
            parts = text.split()
            n = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
            n = max(1, min(n, 100))
            r = req.post(
                f"{base}/api/admin/gen",
                json={"token": ADMIN_TOKEN, "n": n},
                timeout=15
            )
            codes = r.json().get("codes", [])
            tg_send(chat_id,
                f"🎯 <b>{len(codes)} كود جديد:</b>\n" +
                "\n".join(f"<code>{c}</code>" for c in codes)
            )

        elif text == "/list":
            r = req.get(
                f"{base}/api/admin/list",
                params={"token": ADMIN_TOKEN},
                timeout=15
            )
            rows = r.json().get("codes", [])[:20]
            if not rows:
                tg_send(chat_id, "📭 مفيش أكواد لحد دلوقتي")
            else:
                lines = []
                for row in rows:
                    state = "✅ استُخدم" if row["used"] else "🔵 متاح"
                    by = f" — {row['used_by']}" if row["used"] and row.get("used_by") else ""
                    lines.append(f"<code>{row['code']}</code> {state}{by}")
                tg_send(chat_id, "\n".join(lines))

        elif text == "/stats":
            r = req.get(
                f"{base}/api/admin/stats",
                params={"token": ADMIN_TOKEN},
                timeout=15
            )
            d = r.json()
            c = d.get("codes", {})
            s = d.get("sessions", {})
            tg_send(chat_id,
                f"📊 <b>الإحصائيات</b>\n\n"
                f"🎯 الأكواد:\n"
                f"  إجمالي: <b>{c.get('total',0)}</b>\n"
                f"  متاح: <b>{c.get('available',0)}</b>\n"
                f"  استُخدم: <b>{c.get('used',0)}</b>\n\n"
                f"⚡ الجلسات:\n"
                f"  شغّالة: <b>{s.get('running',0)}</b>\n"
                f"  خلصت: <b>{s.get('done',0)}</b>\n"
                f"  أخطاء: <b>{s.get('error',0)}</b>"
            )

        elif text == "/help":
            tg_send(chat_id,
                "🎯 <b>عمك ميسي — الأوامر</b>\n\n"
                "/gen [n] — توليد n كود (افتراضي: 1)\n"
                "/list — آخر 20 كود وحالتهم\n"
                "/stats — إحصائيات كاملة\n"
                "/help — المساعدة"
            )

        else:
            tg_send(chat_id, "❓ أمر غير معروف — جرب /help")

    except Exception as e:
        log.error(f"Bot webhook error: {e}")
        tg_send(chat_id, f"❌ خطأ: {e}")

    return "ok", 200

# ── SOLVER THREAD ─────────────────────────────────────────────────────

def run_solver(session_id: str, student_id: str, password: str, subject: str):
    try:
        from solver import QureoClient, SPXClient

        def log_cb(msg: str):
            _log(session_id, msg)

        log_cb("🔐 جارٍ تسجيل الدخول على Qureo...")
        qureo = QureoClient(log_callback=log_cb)
        qureo.login(student_id, password)

        grade_two = qureo.is_grade_two()
        log_cb(f"✅ تم الدخول | {'Grade 2 — JS + Python + FL' if grade_two else 'Grade 1 — JavaScript'}")

        if not grade_two:
            js = qureo.find_course("javascript") or (qureo.courses[0] if qureo.courses else None)
            if js:
                log_cb("📚 بدأ JavaScript...")
                qureo.run_course(js, "JavaScript")
            else:
                log_cb("⚠️ مش لاقي كورس JavaScript")
        else:
            if subject in ("js", "all"):
                js = qureo.find_course("javascript")
                if js:
                    log_cb("📚 بدأ JavaScript...")
                    qureo.run_course(js, "JavaScript")
                else:
                    log_cb("⚠️ مش لاقي JavaScript")

            if subject in ("py", "all"):
                py = qureo.find_course("python")
                if py:
                    log_cb("📚 بدأ Python...")
                    qureo.run_course(py, "Python")
                else:
                    log_cb("⚠️ مش لاقي Python")

            if subject in ("fl", "all"):
                log_cb("📚 بدأ Financial Literacy (SPX)...")
                try:
                    spx = SPXClient(log_callback=log_cb)
                    spx.login(student_id, password)
                    spx.run_all()
                except Exception as spx_err:
                    log_cb(f"⚠️ SPX خطأ: {spx_err}")

        _log(session_id, "✅ خلص كل حاجة بنجاح!")
        _set_status(session_id, "done")

        tg_send(ADMIN_ID,
            f"✅ <b>اكتمل!</b>\n"
            f"ID: <code>{student_id}</code>\n"
            f"المادة: <b>{subject}</b>"
        )
        log.info(f"Session done: {session_id}")

    except Exception as e:
        err_msg = str(e)
        _log(session_id, f"❌ خطأ: {err_msg}")
        _set_status(session_id, "error")

        tg_send(ADMIN_ID,
            f"❌ <b>خطأ في الجلسة</b>\n"
            f"ID: <code>{student_id}</code>\n"
            f"الخطأ: {err_msg}"
        )
        log.error(f"Session error {session_id}: {err_msg}")


# ── ENTRY ─────────────────────────────────────────────────────────────
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
