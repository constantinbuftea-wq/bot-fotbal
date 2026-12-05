import io
import logging
import math
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
import requests
from PIL import Image, ImageDraw, ImageFont
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
logger = logging.getLogger("football_bot")

TELEGRAM_TOKEN = "9003461232:AAG5C2XYhHc5yqmBYgUDbJDUnCePop0a4eA"
FOOTBALL_API_KEY = "c5b3aa4d3ed846ff8d9d4462ba969f4e"
BASE_URL = "https://api.football-data.org/v4"

ADMIN_ID = 6199244294

PRET_LUNAR = "80 RON / luna"
INFO_PLATA = (
    "<b>Revolut:</b> @buftea_c\n"
    "<b>Aircash:</b> <code>5399 8207 0272 4518</code>\n\n"
    "La detalii plata treci ID-ul tau de Telegram.\n"
    "Dupa plata, apasa butonul <b>Am platit (trimite dovada)</b> si trimite captura sau detaliile."
)

DB_PATH = "abonamente.db"


def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            expires_at TEXT,
            waiting_proof INTEGER DEFAULT 0,
            lang TEXT DEFAULT 'ro'
        )
        """
    )
    for col_sql in [
        "ALTER TABLE users ADD COLUMN waiting_proof INTEGER DEFAULT 0",
        "ALTER TABLE users ADD COLUMN lang TEXT DEFAULT 'ro'",
    ]:
        try:
            cur.execute(col_sql)
        except Exception:
            pass
    conn.commit()
    conn.close()


def get_user_lang(user_id: int) -> str:
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT lang FROM users WHERE user_id = ?", (user_id,))
    row = cur.fetchone()
    conn.close()
    return row[0] if row and row[0] in ("ro", "en") else "ro"


def set_user_lang(user_id: int, lang: str):
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO users (user_id, username, expires_at, waiting_proof, lang)
        VALUES (?, '', '', 0, ?)
        ON CONFLICT(user_id) DO UPDATE SET lang = excluded.lang
        """,
        (user_id, lang),
    )
    conn.commit()
    conn.close()


def set_waiting_proof(user_id: int, waiting: int):
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO users (user_id, username, expires_at, waiting_proof)
        VALUES (?, '', '', ?)
        ON CONFLICT(user_id) DO UPDATE SET waiting_proof = excluded.waiting_proof
        """,
        (user_id, waiting),
    )
    conn.commit()
    conn.close()


def is_waiting_proof(user_id: int) -> bool:
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT waiting_proof FROM users WHERE user_id = ?", (user_id,))
    row = cur.fetchone()
    conn.close()
    return bool(row and row[0] == 1)


def set_subscription(user_id: int, days: int, username: str = ""):
    init_db()
    now = datetime.now(timezone.utc)
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT expires_at FROM users WHERE user_id = ?", (user_id,))
    row = cur.fetchone()
    base_dt = now
    if row and row[0]:
        try:
            old_dt = datetime.fromisoformat(row[0])
            if old_dt.tzinfo is None:
                old_dt = old_dt.replace(tzinfo=timezone.utc)
            if old_dt > now:
                base_dt = old_dt
        except Exception:
            base_dt = now
    new_exp = (base_dt + timedelta(days=days)).isoformat()
    cur.execute(
        """
        INSERT INTO users (user_id, username, expires_at, waiting_proof)
        VALUES (?, ?, ?, 0)
        ON CONFLICT(user_id) DO UPDATE SET
            username = COALESCE(NULLIF(excluded.username, ''), users.username),
            expires_at = excluded.expires_at,
            waiting_proof = 0
        """,
        (user_id, username, new_exp),
    )
    conn.commit()
    conn.close()
    return new_exp


def revoke_subscription(user_id: int):
    init_db()
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "UPDATE users SET expires_at = ?, waiting_proof = 0 WHERE user_id = ?",
        (past, user_id),
    )
    updated = cur.rowcount
    conn.commit()
    conn.close()
    return updated > 0


def has_active_subscription(user_id: int) -> tuple[bool, str]:
    if ADMIN_ID and user_id == ADMIN_ID:
        return True, "ADMIN"
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT expires_at FROM users WHERE user_id = ?", (user_id,))
    row = cur.fetchone()
    conn.close()
    if not row or not row[0]:
        return False, ""
    try:
        exp_dt = datetime.fromisoformat(row[0])
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        if exp_dt > now:
            return True, exp_dt.astimezone().strftime("%d.%m.%Y %H:%M")
    except Exception:
        return False, ""
    return False, ""


def list_active_users():
    init_db()
    now = datetime.now(timezone.utc)
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT user_id, username, expires_at FROM users")
    rows = cur.fetchall()
    conn.close()
    active = []
    for uid, uname, exp_s in rows:
        try:
            exp_dt = datetime.fromisoformat(exp_s)
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=timezone.utc)
            if exp_dt > now:
                active.append(
                    (uid, uname or "-", exp_dt.astimezone().strftime("%d.%m.%Y"))
                )
        except Exception:
            continue
    return active


def api_get(endpoint, params=None):
    r = requests.get(
        f"{BASE_URL}{endpoint}",
        headers={"X-Auth-Token": FOOTBALL_API_KEY},
        params=params,
        timeout=15,
    )
    r.raise_for_status()
    return r.json()


def poisson_pmf(k, lam):
    return (math.exp(-lam) * (lam**k)) / math.factorial(k)


def get_team_recent_stats(team_id, limit=10):
    matches = api_get(
        f"/teams/{team_id}/matches",
        params={"status": "FINISHED", "limit": limit},
    ).get("matches", [])
    if not matches:
        return {
            "count": 0,
            "gf": 0,
            "ga": 0,
            "avg_total": 1.2,
            "over25_pct": 0.0,
            "btts_pct": 0.0,
            "over25_cnt": 0,
            "btts_cnt": 0,
            "attack": 1.2,
            "defense": 1.2,
        }

    gf_t = ga_t = o25 = btts = 0
    for m in matches:
        s = m.get("score", {}).get("fullTime", {})
        hg, ag = s.get("home"), s.get("away")
        if hg is None or ag is None:
            continue
        is_h = m.get("homeTeam", {}).get("id") == team_id
        gf, ga = (hg, ag) if is_h else (ag, hg)
        gf_t += gf
        ga_t += ga
        if (gf + ga) >= 3:
            o25 += 1
        if gf > 0 and ga > 0:
            btts += 1

    n = len(matches)
    return {
        "count": n,
        "gf": gf_t,
        "ga": ga_t,
        "avg_total": (gf_t + ga_t) / n,
        "over25_pct": (o25 / n) * 100,
        "btts_pct": (btts / n) * 100,
        "over25_cnt": o25,
        "btts_cnt": btts,
        "attack": max(0.3, gf_t / n),
        "defense": max(0.3, ga_t / n),
    }


def estimate_top_scores(h_s, a_s):
    lh = max(0.25, min(4.5, (h_s["attack"] + a_s["defense"]) / 2.0))
    la = max(0.25, min(4.5, (a_s["attack"] + h_s["defense"]) / 2.0))
    scores, tot = [], 0.0
    mat = {}
    for h in range(7):
        for a in range(7):
            p = poisson_pmf(h, lh) * poisson_pmf(a, la)
            mat[(h, a)] = p
            tot += p
    for (h, a), p in mat.items():
        scores.append((h, a, (p / tot) * 100 if tot else 0.0))
    scores.sort(key=lambda x: x[2], reverse=True)
    return scores[:3]


def load_font(size: int, bold: bool = False):
    candidates = (
        [
            "C:/Windows/Fonts/segoeuib.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ]
        if bold
        else [
            "C:/Windows/Fonts/segoeui.ttf",
            "C:/Windows/Fonts/arial.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def fmt_ro_num(val: float) -> str:
    return f"{val:.2f}".replace(".", ",")


def draw_rounded_box(draw: ImageDraw.ImageDraw, xy, radius: int, fill, outline=None, width=1):
    draw.rounded_rectangle(xy, radius=radius, fill=fill, outline=outline, width=width)


def build_match_card_image(mid: int, lang: str = "ro") -> bytes:
    m = api_get(f"/matches/{mid}")
    comp = (m.get("competition", {}).get("name") or "Competitie").upper()
    area = (m.get("area", {}).get("name") or "").upper()
    try:
        dt_obj = datetime.fromisoformat(m.get("utcDate", "").replace("Z", "+00:00")).astimezone()
        dt_s = dt_obj.strftime("%d.%m.%Y")
    except Exception:
        dt_s = ""

    h, a = m.get("homeTeam", {}), m.get("awayTeam", {})
    hn = h.get("shortName") or h.get("name") or "Gazde"
    an = a.get("shortName") or a.get("name") or "Oaspeti"
    hs = get_team_recent_stats(h.get("id"), 10)
    as_ = get_team_recent_stats(a.get("id"), 10)
    top3 = estimate_top_scores(hs, as_)

    w, h_px = 900,1150
    img = Image.new("RGB", (w, h_px), (14, 21, 32))
    draw = ImageDraw.Draw(img)

    f_comp = load_font(30, bold=True)
    f_date = load_font(24, bold=False)
    f_role = load_font(22, bold=True)
    f_team = load_font(38, bold=True)
    f_vs = load_font(26, bold=False)
    f_disc = load_font(24, bold=False)
    f_sc_val = load_font(44, bold=True)
    f_sc_pct = load_font(36, bold=True)
    f_sec = load_font(36, bold=True)
    f_row_lbl = load_font(36, bold=False)
    f_row_val = load_font(28, bold=True)

    draw_rounded_box(
        draw, (28, 28, w - 28, h_px - 28), radius=26, fill=(22, 33, 49), outline=(44, 64, 92), width=2
    )

    header_top = f"{area} • {comp}" if area else comp
    draw.text((w // 2, 66), header_top, fill=(235, 242, 250), font=f_comp, anchor="mm")
    if dt_s:
        draw.text((w // 2, 98), dt_s, fill=(145, 165, 190), font=f_date, anchor="mm")

    draw_rounded_box(
        draw, (64, 126, w - 64, 232), radius=18, fill=(27, 46, 44), outline=(58, 125, 92), width=2
    )
    role_h = "GAZDE" if lang == "ro" else "HOME"
    role_a = "OASPEȚI" if lang == "ro" else "AWAY"
    draw.text((225, 152), role_h, fill=(116, 206, 154), font=f_role, anchor="mm")
    draw.text((w - 225, 152), role_a, fill=(116, 206, 154), font=f_role, anchor="mm")
    draw.text((225, 194), hn[:18], fill=(242, 248, 244), font=f_team, anchor="mm")
    draw.text((w // 2, 194), "vs", fill=(165, 185, 180), font=f_vs, anchor="mm")
    draw.text((w - 225, 194), an[:18], fill=(242, 248, 244), font=f_team, anchor="mm")

    disc = (
        "Estimări ale modelului • nu rezultate garantate"
        if lang == "ro"
        else "Model estimates • not guaranteed results"
    )
    draw.text((w // 2, 260), disc, fill=(140, 158, 182), font=f_disc, anchor="mm")

    box_w = 242
    gap = 20
    start_x = (w - (3 * box_w + 2 * gap)) // 2
    for idx, (gh, ga, pct) in enumerate(top3[:3]):
        bx1 = start_x + idx * (box_w + gap)
        bx2 = bx1 + box_w
        draw_rounded_box(
            draw, (bx1, 288, bx2, 384), radius=16, fill=(31, 45, 66), outline=(56, 78, 110), width=2
        )
        pct_str = fmt_ro_num(pct) if lang == "ro" else f"{pct:.2f}"
        draw.text((bx1 + box_w // 2, 322), f"{gh} - {ga}", fill=(245, 249, 255), font=f_sc_val, anchor="mm")
        draw.text((bx1 + box_w // 2, 358), f"{pct_str}%", fill=(120, 214, 162), font=f_sc_pct, anchor="mm")

    sec_title = (
        f"ULTIMELE {max(hs['count'], as_['count'], 10)} MECIURI"
        if lang == "ro"
        else f"LAST {max(hs['count'], as_['count'], 10)} MATCHES"
    )
    draw.text((w // 2, 424), sec_title, fill=(235, 242, 250), font=f_sec, anchor="mm")

    col_h_x = 615
    col_a_x = 775
    draw.text((col_h_x, 464), role_h, fill=(155, 175, 200), font=f_role, anchor="mm")
    draw.text((col_a_x, 464), role_a, fill=(155, 175, 200), font=f_role, anchor="mm")

    if lang == "ro":
        rows_data = [
            ("• Goluri marcate", str(hs["gf"]), str(as_["gf"])),
            ("• Goluri primite", str(hs["ga"]), str(as_["ga"])),
            ("• Media totalului de goluri", fmt_ro_num(hs["avg_total"]), fmt_ro_num(as_["avg_total"])),
            (
                "• Meciuri cu 3+ goluri",
                f"{hs['over25_cnt']}/{max(hs['count'], 1)} • {hs['over25_pct']:.0f}%",
                f"{as_['over25_cnt']}/{max(as_['count'], 1)} • {as_['over25_pct']:.0f}%",
            ),
            (
                "• Ambele echipe au marcat",
                f"{hs['btts_cnt']}/{max(hs['count'], 1)} • {hs['btts_pct']:.0f}%",
                f"{as_['btts_cnt']}/{max(as_['count'], 1)} • {as_['btts_pct']:.0f}%",
            ),
        ]
    else:
        rows_data = [
            ("• Goals scored", str(hs["gf"]), str(as_["gf"])),
            ("• Goals conceded", str(hs["ga"]), str(as_["ga"])),
            ("• Avg total goals", f"{hs['avg_total']:.2f}", f"{as_['avg_total']:.2f}"),
            (
                "• 3+ goals matches",
                f"{hs['over25_cnt']}/{max(hs['count'], 1)} • {hs['over25_pct']:.0f}%",
                f"{as_['over25_cnt']}/{max(as_['count'], 1)} • {as_['over25_pct']:.0f}%",
            ),
            (
                "• Both teams to score",
                f"{hs['btts_cnt']}/{max(hs['count'], 1)} • {hs['btts_pct']:.0f}%",
                f"{as_['btts_cnt']}/{max(as_['count'], 1)} • {as_['btts_pct']:.0f}%",
            ),
        ]

    y_start = 505
    row_step = 82
    for idx, (label, vh, va) in enumerate(rows_data):
        ry = y_start + idx * row_step
        if idx % 2 == 0:
            draw_rounded_box(draw, (64, ry - 26, w - 64, ry + 34), radius=10, fill=(27, 40, 59))
        draw.text((88, ry + 4), label, fill=(225, 234, 245), font=f_row_lbl, anchor="lm")
        draw.text((col_h_x, ry + 4), vh, fill=(245, 249, 255), font=f_row_val, anchor="mm")
        draw.text((col_a_x, ry + 4), va, fill=(245, 249, 255), font=f_row_val, anchor="mm")

    out = io.BytesIO()
    img.save(out, format="PNG")
    out.seek(0)
    return out.getvalue()


def main_kb(lang: str = "ro"):
    if lang == "en":
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("Calendar (Today)", callback_data="cal_today"),
                    InlineKeyboardButton("Search team", callback_data="ask_search"),
                ],
                [
                    InlineKeyboardButton("🌐 Language (RO/EN)", callback_data="toggle_lang"),
                ],
            ]
        )
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Calendar", callback_data="cal_today"),
                InlineKeyboardButton("Caută echipă", callback_data="ask_search"),
            ],
            [
                InlineKeyboardButton("🌐 Limbă (RO/EN)", callback_data="toggle_lang"),
            ],
        ]
    )


def paywall_kb():
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "Am platit (trimite dovada)", callback_data="send_proof"
                )
            ]
        ]
    )


def admin_proof_kb(target_user_id: int):
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "Aproba 30 zile", callback_data=f"approve_{target_user_id}_30"
                ),
                InlineKeyboardButton(
                    "Respinge", callback_data=f"reject_{target_user_id}"
                ),
            ]
        ]
    )


def find_matches(q, days=7):
    ql = q.strip().lower()
    now = datetime.now(timezone.utc)
    ms = api_get(
        "/matches",
        params={
            "dateFrom": (now - timedelta(days=1)).strftime("%Y-%m-%d"),
            "dateTo": (now + timedelta(days=days)).strftime("%Y-%m-%d"),
        },
    ).get("matches", [])
    return [
        m
        for m in ms
        if ql in ((m.get("homeTeam", {}).get("name") or "").lower())
        or ql in ((m.get("homeTeam", {}).get("shortName") or "").lower())
        or ql in ((m.get("awayTeam", {}).get("name") or "").lower())
        or ql in ((m.get("awayTeam", {}).get("shortName") or "").lower())
    ]


async def send_paywall(update: Update, is_callback: bool = False):
    uid = update.effective_user.id
    text = (
        f"Ai nevoie de un abonament activ (<b>{PRET_LUNAR}</b>) pentru a folosi botul.\n"
        f"ID-ul tau de Telegram: <code>{uid}</code>\n\n"
        f"{INFO_PLATA}"
    )
    if is_callback and update.callback_query:
        await update.callback_query.message.reply_text(
            text, parse_mode="HTML", reply_markup=paywall_kb()
        )
    elif update.message:
        await update.message.reply_text(
            text, parse_mode="HTML", reply_markup=paywall_kb()
        )


async def forward_proof_to_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not ADMIN_ID:
        await update.message.reply_text(
            "Administratorul nu a configurat inca ID-ul sau in bot."
        )
        return
    u = update.effective_user
    uname = f"@{u.username}" if u.username else "fara username"
    caption = (
        f"<b>Cerere activare abonament</b>\n"
        f"User: {u.full_name} ({uname})\n"
        f"ID: <code>{u.id}</code>"
    )
    if update.message.photo:
        photo_id = update.message.photo[-1].file_id
        extra_txt = (update.message.caption or "").strip()
        full_cap = f"{caption}\nDetalii: {extra_txt}" if extra_txt else caption
        await context.bot.send_photo(
            chat_id=ADMIN_ID,
            photo=photo_id,
            caption=full_cap,
            parse_mode="HTML",
            reply_markup=admin_proof_kb(u.id),
        )
    else:
        txt = (update.message.text or "").strip()
        await context.bot.send_message(
            chat_id=ADMIN_ID,
            text=f"{caption}\nMesaj / dovada: {txt}",
            parse_mode="HTML",
            reply_markup=admin_proof_kb(u.id),
        )
    set_waiting_proof(u.id, 0)
    await update.message.reply_text(
        "Am trimis dovada catre administrator. Vei primi mesaj imediat ce este verificata plata."
    )


async def id_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    await update.message.reply_text(
        f"ID-ul tau de Telegram este: <code>{uid}</code>", parse_mode="HTML"
    )


async def activare_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if len(context.args) < 1:
        await update.message.reply_text(
            "Foloseste: <code>/activare ID_USER zile</code> (ex: <code>/activare 123456789 30</code>)",
            parse_mode="HTML",
        )
        return
    try:
        target_id = int(context.args[0])
        days = int(context.args[1]) if len(context.args) > 1 else 30
    except ValueError:
        await update.message.reply_text("ID-ul si numarul de zile trebuie sa fie cifre.")
        return

    exp_iso = set_subscription(target_id, days)
    exp_fmt = datetime.fromisoformat(exp_iso).astimezone().strftime("%d.%m.%Y %H:%M")
    lang = get_user_lang(target_id)
    await update.message.reply_text(
        f"Abonament activat pentru <code>{target_id}</code> ({days} zile), pana la <b>{exp_fmt}</b>.",
        parse_mode="HTML",
    )
    try:
        await context.bot.send_message(
            chat_id=target_id,
            text=f"Abonamentul tau a fost activat pentru <b>{days} zile</b> (pana la <b>{exp_fmt}</b>). Acum poti folosi botul!",
            parse_mode="HTML",
            reply_markup=main_kb(lang),
        )
    except Exception:
        pass


async def scoate_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    if len(context.args) < 1:
        await update.message.reply_text(
            "Foloseste: <code>/scoate ID_USER</code>", parse_mode="HTML"
        )
        return
    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("ID-ul trebuie sa fie cifra.")
        return
    ok = revoke_subscription(target_id)
    await update.message.reply_text(
        "Abonament oprit." if ok else "Utilizatorul nu a fost gasit in baza de date."
    )


async def lista_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    active = list_active_users()
    if not active:
        await update.message.reply_text("Nu exista abonamente active momentan.")
        return
    lines = [
        f"- <code>{uid}</code> (@{uname}) -> pana la <b>{exp}</b>"
        for uid, uname, exp in active
    ]
    await update.message.reply_text(
        "<b>Abonamente active:</b>\n" + "\n".join(lines), parse_mode="HTML"
    )


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    uname = update.effective_user.username or ""
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "INSERT OR IGNORE INTO users (user_id, username, expires_at, waiting_proof, lang) VALUES (?, ?, '', 0, 'ro')",
        (uid, uname),
    )
    conn.commit()
    conn.close()

    ok, exp_info = has_active_subscription(uid)
    if not ok:
        await send_paywall(update, is_callback=False)
        return

    lang = get_user_lang(uid)
    extra = (
        "\nMod administrator activ."
        if exp_info == "ADMIN"
        else f"\nAbonament activ pana la: <b>{exp_info}</b>"
    )
    await update.message.reply_text(
        f"Salut! Scrie numele unei echipe (ex: <code>Liverpool</code>, <code>Manchester Utd</code>) sau apasă Calendar.{extra}",
        parse_mode="HTML",
        reply_markup=main_kb(lang),
    )


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ok, _ = has_active_subscription(uid)
    if not ok:
        if is_waiting_proof(uid):
            await forward_proof_to_admin(update, context)
        else:
            await send_paywall(update, is_callback=False)
        return

    lang = get_user_lang(uid)
    q = (update.message.text or "").strip()
    if not q:
        return
    msg = await update.message.reply_text(
        f"Caut meciuri pentru <b>{q}</b>...", parse_mode="HTML"
    )
    try:
        ms = find_matches(q, 7)
    except Exception as e:
        await msg.edit_text(f"Eroare la cautare: {e}")
        return
    if not ms:
        await msg.edit_text(
            f"Nu am gasit meciuri pentru <b>{q}</b> in urmatoarele 7 zile.",
            parse_mode="HTML",
            reply_markup=main_kb(lang),
        )
        return
    btns = []
    for m in ms[:12]:
        hn = m.get("homeTeam", {}).get("shortName") or m.get("homeTeam", {}).get("name")
        an = m.get("awayTeam", {}).get("shortName") or m.get("awayTeam", {}).get("name")
        try:
            tm = datetime.fromisoformat(
                m.get("utcDate", "").replace("Z", "+00:00")
            ).astimezone().strftime("%d.%m %H:%M")
        except Exception:
            tm = ""
        btns.append(
            [
                InlineKeyboardButton(
                    f"{tm} {hn} - {an}", callback_data=f"match_{m.get('id')}"
                )
            ]
        )
    btns.append([InlineKeyboardButton("Calendar", callback_data="cal_today")])
    await msg.edit_text(
        f"Meciuri gasite pentru <b>{q}</b> ({len(ms)}):",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(btns),
    )


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ok, _ = has_active_subscription(uid)
    if not ok:
        if is_waiting_proof(uid):
            await forward_proof_to_admin(update, context)
        else:
            await send_paywall(update, is_callback=False)


async def handle_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = update.effective_user.id
    d = q.data or ""

    if d.startswith("approve_") and uid == ADMIN_ID:
        parts = d.split("_")
        if len(parts) >= 3:
            target_id = int(parts[1])
            days = int(parts[2])
            exp_iso = set_subscription(target_id, days)
            exp_fmt = datetime.fromisoformat(exp_iso).astimezone().strftime(
                "%d.%m.%Y %H:%M"
            )
            t_lang = get_user_lang(target_id)
            await q.message.reply_text(
                f"Aprobat! User <code>{target_id}</code> are abonament pana la <b>{exp_fmt}</b>.",
                parse_mode="HTML",
            )
            try:
                await context.bot.send_message(
                    chat_id=target_id,
                    text=f"Plata ta a fost confirmata! Ai abonament activ pana la <b>{exp_fmt}</b>.",
                    parse_mode="HTML",
                    reply_markup=main_kb(t_lang),
                )
            except Exception:
                pass
        return

    if d.startswith("reject_") and uid == ADMIN_ID:
        parts = d.split("_")
        if len(parts) >= 2:
            target_id = int(parts[1])
            set_waiting_proof(target_id, 0)
            await q.message.reply_text(
                f"Respins pentru user <code>{target_id}</code>.", parse_mode="HTML"
            )
            try:
                await context.bot.send_message(
                    chat_id=target_id,
                    text="Plata nu a putut fi confirmata inca. Mai incearca sau contacteaza administratorul.",
                )
            except Exception:
                pass
        return

    if d == "send_proof":
        set_waiting_proof(uid, 1)
        await q.message.reply_text(
            "Trimite acum o <b>poza cu dovada platii</b> (Revolut / Aircash) sau un mesaj cu numele/detaliile platii.",
            parse_mode="HTML",
        )
        return

    ok, _ = has_active_subscription(uid)
    if not ok:
        await send_paywall(update, is_callback=True)
        return

    lang = get_user_lang(uid)

    if d == "toggle_lang":
        new_lang = "en" if lang == "ro" else "ro"
        set_user_lang(uid, new_lang)
        label = "Engleză (EN)" if new_lang == "en" else "Română (RO)"
        await q.message.reply_text(
            f"Limba setată: <b>{label}</b>",
            parse_mode="HTML",
            reply_markup=main_kb(new_lang),
        )
    elif d == "ask_search":
        await q.message.reply_text(
            "Scrie numele echipei (ex: <code>Liverpool</code>).", parse_mode="HTML"
        )
    elif d == "cal_today":
        td = datetime.now().strftime("%Y-%m-%d")
        await q.message.reply_text(
            f"Încarc meciurile pentru <b>{td}</b>...", parse_mode="HTML"
        )
        try:
            ms = api_get("/matches", params={"dateFrom": td, "dateTo": td}).get(
                "matches", []
            )
        except Exception as e:
            await q.message.reply_text(f"Eroare calendar: {e}")
            return
        if not ms:
            await q.message.reply_text(
                f"Nu sunt meciuri pe {td}.", reply_markup=main_kb(lang)
            )
            return
        btns = [
            [
                InlineKeyboardButton(
                    f"{(m.get('homeTeam',{}).get('shortName') or m.get('homeTeam',{}).get('name'))} - {(m.get('awayTeam',{}).get('shortName') or m.get('awayTeam',{}).get('name'))}",
                    callback_data=f"match_{m.get('id')}",
                )
            ]
            for m in ms[:15]
        ]
        await q.message.reply_text(
            f"<b>Meciuri ({td}):</b>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(btns),
        )
    elif d.startswith("match_"):
        wait_msg = await q.message.reply_text("Generez cardul de analiză...")
        try:
            mid = int(d.replace("match_", ""))
            img_bytes = build_match_card_image(mid, lang=lang)
            await wait_msg.delete()
            await q.message.reply_photo(
                photo=io.BytesIO(img_bytes),
                reply_markup=main_kb(lang),
            )
        except Exception as e:
            await wait_msg.edit_text(f"Eroare analiză: {e}", reply_markup=main_kb(lang))


def run_bot():
    init_db()
    app = ApplicationBuilder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("id", id_cmd))
    app.add_handler(CommandHandler("activare", activare_cmd))
    app.add_handler(CommandHandler("scoate", scoate_cmd))
    app.add_handler(CommandHandler("lista", lista_cmd))
    app.add_handler(CallbackQueryHandler(handle_cb))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    print("Botul a pornit...")
    app.run_polling()


if getattr(sys.modules.get("football_bot"), "run_bot", None) is None:
    run_bot()
