# main.py — Flask API | Python 3.11+ | Railway
# DB: Neon PostgreSQL via pg8000 (no compiler needed)

import os, threading, secrets, logging
from flask import Flask, request, jsonify
from flask_cors import CORS
import requests as req
import pg8000.native

# ── LOGGING ──────────────────────────────────────────────────────────
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger(__name__)

# ── APP ───────────────────────────────────────────────────────────────
app = Flask(__name__)
CORS(app, origins="*")

# ── CONFIG ────────────────────────────────────────────────────────────
BOT_TOKEN    = os.environ.get("BOT_TOKEN",   "")
ADMIN_ID     = int(os.environ.get("ADMIN_ID", "0"))
ADMIN_TOKEN  = os.environ.get("ADMIN_TOKEN", "CHANGE_ME")
RENDER_HOST  = os.environ.get("RENDER_HOST", "")
DATABASE_URL = os.environ.get("DATABASE_URL", "")
BOT_API      = f"https://api.telegram.org/bot{BOT_TOKEN}"

# ── DATABASE ──────────────────────────────────────────────────────────
import urllib.parse
t error: {e}")
        return jsonify({"ok": False}), 500
    finally:
        release_conn(conn)

    result = []
    for r in rows:
        result.append({
            "code": r["code"],
            "used": r["used"],
            "used_by": r["used_by"],
            "used_at": str(r["used_at"]) if r["used_at"] else None,
            "created_at": str(r["created_at"])
        })
    return jsonify({"ok": True, "codes": result})


@app.route("/api/admin/stats")
def admin_stats():
    if not _check_admin(request.args.get("token")):
        return jsonify({"ok": False}), 403

    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM codes")
            total = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM codes WHERE used=1")
            used = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM sessions WHERE status='running'")
            running = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM sessions WHERE status='done'")
            done = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM sessions WHERE status='error'")
            errors = cur.fetchone()[0]
    except Exception as e:
        return jsonify({"ok": False}), 500
    finally:
        release_conn(conn)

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
et("text") or "").strip()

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
