#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Bot Telegram @topnodreff_bot — Open Jasa Reff TopNod.

Satu order = 1 kode referral milik pembeli, Rp1.000/reff.
Admin mendaftarkan akun pakai kode itu (10 atau 30 reff). Stok 5 order/hari (WIB).
Satu order dikerjakan sampai selesai, baru lanjut berikutnya;
pembeli masuk antrean tanpa bayar, baru bayar saat gilirannya tiba.
Bayar QRIS Otomatis Karuhun (ShopeePay). Stdlib saja, tanpa
library telegram. Pola polling/Karuhun meniru bot GSuite.
"""
import fcntl
import html
import json
import os
import secrets
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

BASE_DIR = os.environ.get("TOPNOD_DATA_DIR") or os.path.dirname(os.path.abspath(__file__))
LOG_FILE = os.path.join(BASE_DIR, "topnod_bot.log")
ORDERS_FILE = os.path.join(BASE_DIR, "orders.json")
OFFSET_FILE = os.path.join(BASE_DIR, "offset.json")
HEARTBEAT_FILE = os.path.join(BASE_DIR, "heartbeat.json")
USERS_FILE = os.path.join(BASE_DIR, "users.json")
SEEN_USERS_FILE = os.path.join(BASE_DIR, "seen_users.json")
PAUSED_FILE = os.path.join(BASE_DIR, "paused.json")
PAUSE_WAITERS_FILE = os.path.join(BASE_DIR, "pause_waiters.json")
MAX_PAUSE_WAITERS = 500
QUEUE_WAITERS_FILE = os.path.join(BASE_DIR, "queue_waiters.json")
MAX_QUEUE_WAITERS = 500
ENTRY_HOLD_FILE = os.path.join(BASE_DIR, "entry_hold.json")
FEEDBACKS_FILE = os.path.join(BASE_DIR, "feedbacks.json")
VOTE_FILE = os.path.join(BASE_DIR, "vote.json")
FEEDBACK_MAX_LEN = 500  # maksimal karakter feedback pembeli
TNOD_ENTRY_WINDOW = 600  # kunci 10 menit untuk kirim kode referral
PID_FILE = os.path.join(BASE_DIR, "topnod_bot.pid")

PRICE_PER_REF = 1000
REPEAT_30_PRICE = 25000  # repeat order 30 reff bagi yang sudah pernah beli 30
QUANTITY_CHOICES = (10, 30)

def has_bought_30(chat_id, orders=None):
    """True kalau chat_id sudah pernah BAYAR order 30 reff (working/done
    atau ada bukti bayar). Order batal dan QRIS belum dibayar tidak dihitung."""
    for o in (orders if orders is not None else load_orders()):
        if not isinstance(o, dict):
            continue
        if int(o.get("buyer_chat_id") or 0) != int(chat_id):
            continue
        if int(o.get("quantity") or 0) != 30:
            continue
        if o.get("status") in ("working", "done") or o.get("karuhun_paid_amount") or o.get("paid_at"):
            return True
    return False

def price_for(chat_id, quantity, orders=None):
    """Harga order: 30 reff repeat (sudah pernah beli 30) Rp25.000,
    selebihnya Rp1.000/reff."""
    if int(quantity) == 30 and has_bought_30(chat_id, orders):
        return REPEAT_30_PRICE
    return int(quantity) * PRICE_PER_REF
DAILY_SLOTS = 5
ADMIN_CHAT_ID = 581445854
KARUHUN_BASE = "https://kqris.web.id"
KARUHUN_PROVIDER = "shopee:shopee-1"
KARUHUN_QRIS_TTL = 900
PAYMENT_GRACE_SECONDS = 300
POLL_TIMEOUT = 30
RECONCILE_INTERVAL = 600
WIB = 7 * 3600

PRODUCT_NAME = "Open Jasa Reff TopNod x USDC Spin"

DATA_LOCK = threading.RLock()
_LAST_HB = [0.0]
_GETUPDATES_LAST_OK = [0]
_409_NOTIFIED = [False]

# ---------------------------------------------------------------- config
def _load_env():
    cfg = {}
    path = os.path.join(BASE_DIR, ".env")
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return cfg

CFG = _load_env()
BOT_TOKEN = CFG.get("BOT_TOKEN", "")
KARUHUN_API_KEY = CFG.get("KARUHUN_API_KEY", "")
KARUHUN_PROVIDER = CFG.get("KARUHUN_PROVIDER", KARUHUN_PROVIDER) or KARUHUN_PROVIDER
TG_BASE = "https://api.telegram.org/bot" + BOT_TOKEN

# ---------------------------------------------------------------- util
def log(msg):
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + WIB)), msg)
    try:
        print(line, flush=True)
    except Exception:
        pass
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass

def wib_today():
    return time.strftime("%Y-%m-%d", time.gmtime(time.time() + WIB))

# Hari kerja TopNod mulai jam 12:00 siang WIB (Sendy mulai garap jam
# 12 siang), jadi "hari ini" untuk slot/kode/order adalah 12:00 siang
# sampai 12:00 siang besok, BUKAN 00:00-23:59. Contoh: order jam 11:00
# pagi masih hari kerja kemarin, order jam 12:00 siang sudah hari baru.
DAY_START_HOUR = 12

def business_day(ts=None):
    """Tanggal hari kerja (YYYY-MM-DD) untuk satu timestamp: WIB
    dikurangi 12 jam, jadi 00:00-11:59 WIB masih hari kemarin."""
    if ts is None:
        ts = time.time()
    return time.strftime("%Y-%m-%d", time.gmtime(int(ts) + WIB - DAY_START_HOUR * 3600))

def business_today():
    return business_day()

def wib_str(ts, fmt="%d %b %H:%M"):
    return time.strftime(fmt, time.gmtime(ts + WIB))

def _load_json(path, default):
    with DATA_LOCK:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, type(default)) else default
        except Exception:
            return default

def _load_json_with_backup(path, default):
    """Muat JSON; pulih dari .bak HANYA kalau file utama gagal diparse
    atau tipenya salah. Dict/list kosong yang valid ({}/[]) adalah
    data sah (mis. users.json memang kosong kalau tidak ada yang
    sedang isi kode) — bukan file rusak, jadi jangan beri peringatan
    dan jangan sentuh .bak untuk kasus itu."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, type(default)):
            return data
    except FileNotFoundError:
        return default
    except Exception:
        pass
    if not os.path.exists(path):
        return default
    bak = _load_json(path + ".bak", default)
    if bak is not None and bak is not default and isinstance(bak, type(default)):
        log("PERINGATAN %s rusak, pulih dari cadangan" % path)
        return bak
    return default

def _save_json_raw(path, data):
    with DATA_LOCK:
        tmp = "%s.tmp.%s.%s" % (path, os.getpid(), secrets.token_hex(4))
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            try:
                os.fsync(f.fileno())
            except Exception:
                pass
        os.replace(tmp, path)

def _save_json(path, data):
    _save_json_raw(path, data)
    try:
        _save_json_raw(path + ".bak", data)
    except Exception:
        pass

def load_orders():
    return _load_json_with_backup(ORDERS_FILE, [])

def save_orders(orders):
    _save_json(ORDERS_FILE, orders)

def save_one_order(order):
    orders = load_orders()
    for i, o in enumerate(orders):
        if isinstance(o, dict) and o.get("order_id") == order.get("order_id"):
            orders[i] = order
            save_orders(orders)
            return True
    orders.append(order)
    save_orders(orders)
    return True

def find_order(orders, order_id):
    for o in orders:
        if isinstance(o, dict) and o.get("order_id") == order_id:
            return o
    return None

def load_users():
    return _load_json_with_backup(USERS_FILE, {})

def save_users(users):
    _save_json(USERS_FILE, users)

def load_seen_users():
    return _load_json_with_backup(SEEN_USERS_FILE, {})

def save_seen_users(seen):
    _save_json(SEEN_USERS_FILE, seen)

def user_label(username, first_name):
    """Label pengguna untuk notif admin, pola bot GSuite:
    @username kalau ada, kalau tidak first_name, kalau tidak ada juga '-'."""
    if username:
        return "@" + str(username)
    if first_name:
        return str(first_name)
    return "-"

def censor_name(name):
    """Sensor nama/username untuk pesan ke pembeli lain:
    >=5 huruf: 2 awal + *** + 2 akhir; 3-4 huruf: 1 awal + *** + 1 akhir;
    2 huruf: 1 awal + ***; 1 huruf: huruf + ***."""
    name = str(name or "").strip()
    if not name:
        return ""
    if len(name) >= 5:
        return name[:2] + "***" + name[-2:]
    if len(name) >= 3:
        return name[0] + "***" + name[-1]
    if len(name) == 2:
        return name[0] + "***"
    return name + "***"

def censored_buyer_label(chat_id=None, order=None):
    """Label pembeli yang sedang order, disensor, untuk pesan ke pembeli
    lain. Username dari order dulu, lalu seen_users.json; kalau tidak ada,
    pakai first_name disensor; kalau tidak ada juga, 'pembeli lain'."""
    username = ""
    first_name = ""
    if isinstance(order, dict):
        username = order.get("buyer_username") or ""
        first_name = order.get("buyer_first_name") or ""
    if not username and not first_name and chat_id is not None:
        seen = load_seen_users()
        rec = seen.get(str(chat_id)) or {}
        username = rec.get("username") or ""
        first_name = rec.get("first_name") or ""
    if username:
        return "@" + censor_name(username)
    if first_name:
        return censor_name(first_name)
    return "pembeli lain"

def current_buyer_censored_label(orders=None):
    """Username disensor dari pembeli yang sedang memegang giliran:
    order aktif (awaiting_karuhun/working, jadi tetap sama setelah bayar
    dan saat dikerjakan), kalau tidak ada, pemegang entry 10 menit."""
    act = active_order(orders)
    if act is not None:
        return censored_buyer_label(act.get("buyer_chat_id"), act)
    entry = load_entry_hold()
    if entry:
        return censored_buyer_label(entry.get("chat_id"))
    return "pembeli lain"

def record_seen_user(chat_id, username=None, first_name=None):
    """Catat pengguna yang pertama kali berinteraksi. Balik True kalau
    ini pertama kalinya (dan bukan admin). Disimpan di seen_users.json
    terpisah dari users.json, karena users.json di-pop saat /start
    (state isi kode / feedback) sehingga tidak bisa dipakai untuk
    pelacakan pengguna baru."""
    try:
        cid = int(chat_id)
    except Exception:
        return False
    if cid == ADMIN_CHAT_ID:
        return False
    with DATA_LOCK:
        seen = load_seen_users()
        key = str(cid)
        if key in seen:
            return False
        seen[key] = {"username": username or "", "first_name": first_name or "",
                     "first_seen": int(time.time())}
        save_seen_users(seen)
        return True

def notify_new_user(chat_id, username=None, first_name=None):
    """Notif pengguna baru ke admin, sekali per orang. Balik True kalau
    notif dikirim."""
    if record_seen_user(chat_id, username, first_name):
        send_message(ADMIN_CHAT_ID, "👤 Pengguna baru bot TopNod\n%s\nID: %s" % (
            user_label(username, first_name), chat_id))
        return True
    return False

def load_feedbacks():
    return _load_json_with_backup(FEEDBACKS_FILE, [])

def save_feedbacks(feedbacks):
    _save_json(FEEDBACKS_FILE, feedbacks)

def feedback_for_order(order_id):
    for f in load_feedbacks():
        if isinstance(f, dict) and f.get("order_id") == order_id:
            return f
    return None

def is_paused():
    data = _load_json_with_backup(PAUSED_FILE, {})
    return bool((data or {}).get("paused"))

def set_paused(value):
    _save_json(PAUSED_FILE, {"paused": bool(value), "at": int(time.time())})

def load_pause_waiters():
    """Daftar chat_id pembeli yang mencoba order saat layanan dijeda,
    supaya dikabari begitu layanan buka lagi."""
    data = _load_json_with_backup(PAUSE_WAITERS_FILE, [])
    return [c for c in (data or []) if isinstance(c, int)]

def save_pause_waiters(waiters):
    _save_json(PAUSE_WAITERS_FILE, list(waiters))

def add_pause_waiter(chat_id):
    """Catat pembeli yang mencoba order saat jeda. Tanpa duplikat,
    admin tidak dicatat, dibatasi MAX_PAUSE_WAITERS."""
    if chat_id is None:
        return False
    try:
        cid = int(chat_id)
    except Exception:
        return False
    if cid == ADMIN_CHAT_ID:
        return False
    with DATA_LOCK:
        waiters = load_pause_waiters()
        if cid in waiters:
            return False
        if len(waiters) >= MAX_PAUSE_WAITERS:
            return False
        waiters.append(cid)
        save_pause_waiters(waiters)
        return True

def notify_pause_waiters():
    """Kirim kabar buka ke semua penunggu jeda, lalu hapus mereka
    dari daftar (yang masuk selama pengiriman tetap tersimpan).
    Kirim gagal per orang dilewati saja. Balik jumlah yang dikabari."""
    waiters = load_pause_waiters()
    if not waiters:
        return 0
    sent = 0
    for cid in waiters:
        try:
            send_message(cid,
                         "▶️ Layanan sudah buka lagi!\n\n"
                         "Kamu tadi mencoba order saat layanan sedang jeda. "
                         "Sekarang sudah bisa order lagi — tekan 🛒 Order untuk mulai.",
                         reply_markup=start_keyboard())
            sent += 1
        except Exception:
            pass
    remaining = [c for c in load_pause_waiters() if c not in set(waiters)]
    save_pause_waiters(remaining)
    log("kabar buka ke %d penunggu jeda" % sent)
    return sent

def pause_notification_text():
    """Teks notif jeda otomatis, TANPA jam (jam hanya untuk broadcast
    satu kali, bukan untuk notif otomatis). Baris 'sudah diselesaikan'
    hanya muncul kalau memang tidak ada order yang sedang jalan/antre,
    supaya tidak klaim selesai padahal masih ada order di tengah jalan."""
    text = ("⏸ Layanan dijeda sebentar\n\n"
            "Admin sedang ishoma dulu. 🙏\n"
            "Istirahat, Sholat, Makan 🕵🏻‍♂️\n\n")
    pending = [o for o in load_orders()
               if isinstance(o, dict) and o.get("status") in ("queued", "awaiting_karuhun", "working")]
    if not pending:
        text += "Order yang sudah masuk sebelumnya sudah diselesaikan ✅\n\n"
    text += "Tekan 🛒 Order saat jeda, nanti kamu akan dikabari begitu admin buka layanan lagi."
    return text

def notify_pause_all():
    """Kirim notif jeda otomatis ke semua pengguna yang pernah /start
    (seen_users.json, admin tidak ikut). Kirim gagal per orang dilewati
    dan dihitung. Balik (terkirim, gagal)."""
    seen = load_seen_users()
    targets = []
    for key in seen:
        try:
            cid = int(key)
        except Exception:
            continue
        if cid != ADMIN_CHAT_ID:
            targets.append(cid)
    text = pause_notification_text()
    ok = 0
    fail = 0
    for cid in sorted(targets):
        try:
            res = send_message(cid, text)
            if isinstance(res, dict) and res.get("ok"):
                ok += 1
            else:
                fail += 1
        except Exception:
            fail += 1
    log("notif jeda otomatis ke %d orang (%d gagal)" % (ok, fail))
    return ok, fail

def vote_question(low=None, high=None):
    """Pertanyaan voting, angkanya bisa diisi baru tiap kali
    (/voting <bawah> <atas>); tanpa angka pakai angka terakhir,
    awalnya $3.5 sampai $5.4. Event TopNod ini sampai 15 Des 2026."""
    low = low or "3.5"
    high = high or "5.4"
    return ("📊 Voting: Layanan TopNod hari ini?\n"
            "Hari ini full 30 reff, rata-rata masih dapat $%s sampai $%s.\n"
            "Layanan dibuka atau tidak?" % (low, high))

VOTE_QUESTION = vote_question()

def parse_vote_args(args):
    """Balik (bawah, atas) dari argumen /voting, atau (None, None)
    kalau kosong. Terima '4.0 6.2', '$4,0 $6,2', '4.0-6.2'.
    Satu angka saja atau bukan angka -> ValueError."""
    import re
    args = (args or "").strip()
    if not args:
        return None, None
    nums = re.findall(r"\$?(\d+(?:[.,]\d+)?)", args)
    if len(nums) != 2:
        raise ValueError("butuh 2 angka")
    low = nums[0].replace(",", ".")
    high = nums[1].replace(",", ".")
    float(low)
    float(high)
    return low, high

def load_vote():
    return _load_json_with_backup(VOTE_FILE, {})

def save_vote(vote):
    _save_json(VOTE_FILE, vote or {})

def vote_tally(vote=None):
    votes = (vote or load_vote()).get("votes") or {}
    return (sum(1 for v in votes.values() if v == "open"),
            sum(1 for v in votes.values() if v == "closed"))

def vote_keyboard():
    return url_keyboard([[("✅ Buka layanan", "vote:open"),
                          ("❌ Jangan buka dulu", "vote:closed")]])

def vote_text(vote=None, my_choice=None):
    """Teks voting untuk pelanggan: HASIL DISEMBUNYIKAN, pelanggan
    hanya pilih tanpa tahu suara terbanyak. Hasil hanya ke admin
    (notif per suara masuk + panel admin)."""
    text = vote_question((vote or {}).get("low"), (vote or {}).get("high"))
    if my_choice == "open":
        text += "\n\nTerima kasih, suaramu tercatat.\nPilihanmu: ✅ Buka layanan"
    elif my_choice == "closed":
        text += "\n\nTerima kasih, suaramu tercatat.\nPilihanmu: ❌ Jangan buka dulu"
    return text

def start_vote(admin_id, low=None, high=None):
    """Admin kirim voting ke semua pengguna yang pernah /start
    (seen_users.json, admin tidak ikut). Voting baru menghapus suara
    lama. Angka baru (low, high) disimpan sebagai angka terakhir,
    jadi /voting tanpa angka pakai angka terakhir. Balik (terkirim, gagal)."""
    if admin_id != ADMIN_CHAT_ID:
        send_message(admin_id, "⛔ Akses ditolak.")
        return 0, 0
    prev = load_vote() or {}
    low = low or prev.get("low") or "3.5"
    high = high or prev.get("high") or "5.4"
    vote = {"active": True, "votes": {}, "sent_at": int(time.time()),
            "low": low, "high": high}
    save_vote(vote)
    seen = load_seen_users()
    targets = []
    for key in seen:
        try:
            cid = int(key)
        except Exception:
            continue
        if cid != ADMIN_CHAT_ID:
            targets.append(cid)
    ok = 0
    fail = 0
    for cid in sorted(targets):
        try:
            res = send_message(cid, vote_text(vote), reply_markup=vote_keyboard())
            if isinstance(res, dict) and res.get("ok"):
                ok += 1
            else:
                fail += 1
        except Exception:
            fail += 1
    send_message(admin_id, "📊 Voting dikirim ke %d pengguna (%d gagal). Angka: $%s sampai $%s. Hasil masuk dikabari ke kamu." % (ok, fail, low, high))
    log("voting dikirim ke %d pengguna (%d gagal)" % (ok, fail))
    return ok, fail

def handle_vote_button(chat_id, choice, msg_id):
    """Satu orang satu suara, boleh ganti pilihan. Hasil sementara
    tampil di pesan votingnya, admin dikabari hasil terbarunya."""
    vote = load_vote()
    if not vote.get("active"):
        send_message(chat_id, "Voting belum ada atau sudah ditutup.")
        return
    if choice not in ("open", "closed"):
        return
    votes = vote.get("votes") or {}
    votes[str(chat_id)] = choice
    vote["votes"] = votes
    save_vote(vote)
    open_n, closed_n = vote_tally(vote)
    try:
        edit_message(chat_id, msg_id, vote_text(vote, my_choice=choice),
                     reply_markup=vote_keyboard())
    except Exception:
        pass
    seen = load_seen_users().get(str(chat_id)) or {}
    label = ("@" + seen.get("username")) if seen.get("username") else (seen.get("first_name") or str(chat_id))
    send_message(ADMIN_CHAT_ID,
                 "📊 Voting: %s pilih %s.\nHasil sementara: ✅ Buka layanan: %d suara | ❌ Jangan buka dulu: %d suara (total %d)." % (
                     label, "✅ Buka layanan" if choice == "open" else "❌ Jangan buka dulu",
                     open_n, closed_n, open_n + closed_n))
    log("voting %s pilih %s (%d-%d)" % (chat_id, choice, open_n, closed_n))

# ---------------------------------------------------------------- kunci entry 10 menit + penunggu antrean
def load_entry_hold():
    """Kunci entry yang sedang dipegang satu pembeli (persisten di file,
    selamat dari restart bot). Balik dict atau None."""
    data = _load_json_with_backup(ENTRY_HOLD_FILE, {})
    if isinstance(data, dict) and data.get("chat_id"):
        return data
    return None

def save_entry_hold(entry):
    _save_json(ENTRY_HOLD_FILE, entry or {})

def clear_entry_hold():
    _save_json(ENTRY_HOLD_FILE, {})

def set_entry_hold(chat_id, user_id, quantity=None):
    """Pegang kunci 10 menit untuk satu pembeli. Tanpa dobel dengan
    antrean: pemegang entry dikeluarkan dari daftar penunggu."""
    with DATA_LOCK:
        remove_queue_waiter(chat_id)
        entry = {"chat_id": int(chat_id), "user_id": int(user_id or chat_id),
                 "quantity": quantity, "created_at": int(time.time()),
                 "expires_at": int(time.time()) + TNOD_ENTRY_WINDOW}
        save_entry_hold(entry)
        return entry

def entry_remaining(chat_id=None):
    """Sisa detik kunci entry (0 kalau tidak ada / bukan miliknya)."""
    entry = load_entry_hold()
    if not entry:
        return 0
    if chat_id is not None and int(entry.get("chat_id") or 0) != int(chat_id):
        return 0
    return max(0, int(entry.get("expires_at") or 0) - int(time.time()))

def _entry_status(chat_id):
    """Sweep dulu, lalu nilai kunci milik chat_id. Balik salah satu:
    "ok" (pegang kunci berlaku), "expired" (sudah habis dan sudah
    dikabari sweep), "none" (tidak pegang kunci)."""
    expired = sweep_entry_hold()
    if expired is not None and int(expired) == int(chat_id):
        return "expired"
    entry = load_entry_hold()
    if entry and int(entry.get("chat_id") or 0) == int(chat_id):
        if int(entry.get("expires_at") or 0) > int(time.time()):
            return "ok"
        return "expired"
    return "none"

def load_queue_waiters():
    """Penunggu antrean: pembeli yang ketuk Order saat giliran penuh,
    menunggu dikabari. List dict {chat_id, user_id, at}."""
    data = _load_json_with_backup(QUEUE_WAITERS_FILE, [])
    out = []
    for w in (data or []):
        if isinstance(w, dict) and w.get("chat_id"):
            out.append({"chat_id": int(w["chat_id"]),
                        "user_id": int(w.get("user_id") or w["chat_id"]),
                        "at": int(w.get("at") or 0)})
        elif isinstance(w, int):
            out.append({"chat_id": w, "user_id": w, "at": 0})
    return out

def save_queue_waiters(waiters):
    _save_json(QUEUE_WAITERS_FILE, list(waiters))

def add_queue_waiter(chat_id, user_id=None):
    """Catat penunggu antrean. Tanpa duplikat, admin tidak dicatat,
    dibatasi MAX_QUEUE_WAITERS."""
    if chat_id is None:
        return False
    try:
        cid = int(chat_id)
    except Exception:
        return False
    if cid == ADMIN_CHAT_ID:
        return False
    with DATA_LOCK:
        waiters = load_queue_waiters()
        if any(w["chat_id"] == cid for w in waiters):
            return False
        if len(waiters) >= MAX_QUEUE_WAITERS:
            return False
        waiters.append({"chat_id": cid, "user_id": int(user_id or cid),
                        "at": int(time.time())})
        save_queue_waiters(waiters)
        return True

def remove_queue_waiter(chat_id):
    try:
        cid = int(chat_id)
    except Exception:
        return False
    with DATA_LOCK:
        waiters = load_queue_waiters()
        new = [w for w in waiters if w["chat_id"] != cid]
        if len(new) == len(waiters):
            return False
        save_queue_waiters(new)
        return True

def queue_waiter_position(chat_id):
    """Posisi antrean penunggu (1 = paling depan), -1 kalau bukan penunggu."""
    try:
        cid = int(chat_id)
    except Exception:
        return -1
    for i, w in enumerate(load_queue_waiters()):
        if w["chat_id"] == cid:
            return i + 1
    return -1

def get_offset():
    return int((_load_json(OFFSET_FILE, {}) or {}).get("offset") or 0)

def set_offset(value):
    _save_json(OFFSET_FILE, {"offset": int(value)})

def write_heartbeat():
    now = time.time()
    mono = time.monotonic()
    if mono - _LAST_HB[0] < 10:
        return
    _LAST_HB[0] = mono
    try:
        hb = {"ts": int(now), "pid": os.getpid(),
              "time": wib_str(int(now), "%Y-%m-%d %H:%M:%S")}
        if _GETUPDATES_LAST_OK[0] > 0:
            hb["last_getupdates_ok"] = int(_GETUPDATES_LAST_OK[0])
        _save_json(HEARTBEAT_FILE, hb)
    except Exception:
        pass

def _heartbeat_loop():
    while True:
        try:
            write_heartbeat()
        except Exception:
            pass
        time.sleep(10)

# ---------------------------------------------------------------- telegram
def tg_call(method, params=None, timeout=30):
    if not BOT_TOKEN:
        return {"ok": False, "description": "BOT_TOKEN kosong"}
    url = TG_BASE + "/" + method
    data = json.dumps(params or {}).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode() or "{}")
        except Exception:
            return {"ok": False, "error_code": e.code, "description": str(e)}
    except Exception as e:
        return {"ok": False, "description": str(e)}

def send_message(chat_id, text, reply_markup=None):
    params = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    if reply_markup:
        params["reply_markup"] = reply_markup
    return tg_call("sendMessage", params)

def answer_callback(callback_query_id, text=""):
    return tg_call("answerCallbackQuery", {"callback_query_id": callback_query_id, "text": text})

def edit_message(chat_id, message_id, text, reply_markup=None):
    params = {"chat_id": chat_id, "message_id": message_id, "text": text,
              "disable_web_page_preview": True}
    if reply_markup:
        params["reply_markup"] = reply_markup
    return tg_call("editMessageText", params)

def send_photo(chat_id, path, caption=None, reply_markup=None):
    try:
        with open(path, "rb") as f:
            data = f.read()
    except Exception as e:
        log("send_photo baca %s gagal: %s" % (path, e))
        return {"ok": False, "description": str(e)}
    import mimetypes, uuid
    boundary = uuid.uuid4().hex
    parts = []
    def field(name, value):
        parts.append(("--" + boundary).encode())
        parts.append(("Content-Disposition: form-data; name=\"%s\"" % name).encode())
        parts.append(b"")
        parts.append(value if isinstance(value, bytes) else str(value).encode())
    field("chat_id", chat_id)
    parts.append(("--" + boundary).encode())
    parts.append(("Content-Disposition: form-data; name=\"photo\"; filename=\"%s\"" % os.path.basename(path)).encode())
    parts.append(("Content-Type: %s" % (mimetypes.guess_type(path)[0] or "image/png")).encode())
    parts.append(b"")
    parts.append(data)
    if caption:
        field("caption", caption)
    if reply_markup:
        field("reply_markup", json.dumps(reply_markup))
    parts.append(("--" + boundary + "--").encode())
    parts.append(b"")
    body = b"\r\n".join(parts)
    url = TG_BASE + "/sendPhoto"
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "multipart/form-data; boundary=" + boundary)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode() or "{}")
        except Exception:
            return {"ok": False, "error_code": e.code, "description": str(e)}
    except Exception as e:
        return {"ok": False, "description": str(e)}

def url_keyboard(rows):
    """rows: list of (text, url) atau (text, callback_data). URL diawali http."""
    kb = []
    for row in rows:
        line = []
        for (t, c) in row:
            if c.startswith("http"):
                line.append({"text": t, "url": c})
            else:
                line.append({"text": t, "callback_data": c})
        kb.append(line)
    return {"inline_keyboard": kb}

def copy_code_keyboard(code):
    """Tombol salin satu ketuk untuk kode referral (Bot API 7.0+ copy_text).
    Di HP Android, blok teks biasa tidak bisa disalin satu ketuk, jadi
    tombol ini satu-satunya cara cepat dan aman menyalin kode tanpa
    salah salin seperti kejadian 9 Des 2026 (10 akun digarap pakai
    kode lain)."""
    return {"inline_keyboard": [[{"text": "📋 Salin Kode Referral",
                                  "copy_text": {"text": code or ""}}]]}

# ---------------------------------------------------------------- karuhun
_PAID_VALUES = ("paid", "berhasil", "success", "successful", "completed", "settled", "1")
_UNPAID_VALUES = ("pending", "unpaid", "expired", "failed", "cancelled", "cancel", "0")

def karuhun_request(method, path, body=None, timeout=30, extra_headers=None):
    if not KARUHUN_API_KEY:
        return {"ok": False, "error": "Karuhun belum dikonfigurasi di .env"}
    url = KARUHUN_BASE + path
    data = None
    if body is not None:
        data = json.dumps(body, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("x-api-key", KARUHUN_API_KEY)
    if extra_headers:
        for k, v in extra_headers.items():
            req.add_header(k, v)
    req.add_header("User-Agent", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read().decode() or "{}")
        except Exception:
            payload = {}
        return {"ok": False, "error": "karuhun HTTP %s: %s" % (e.code, payload)}
    except Exception as e:
        return {"ok": False, "error": "karuhun request gagal: %s" % e}
    if isinstance(payload, dict):
        if payload.get("success") is False:
            return {"ok": False, "error": "karuhun: %s" % (payload.get("message") or payload.get("error") or "success=false")}
        if payload.get("error"):
            return {"ok": False, "error": "karuhun: %s" % payload.get("error")}
    return {"ok": True, "json": payload}

def karuhun_create_transaction(order):
    body = {"amount": int(order.get("price") or PRICE_PER_REF * 10), "provider": KARUHUN_PROVIDER,
            "description": "Order %s" % order.get("order_id")}
    regen_n = int(order.get("karuhun_regen_count") or 0)
    idem = "%s-regen-%s" % (order.get("order_id"), regen_n) if regen_n > 0 else order.get("order_id")
    return karuhun_request("POST", "/v1/transaction", body,
                           extra_headers={"Idempotency-Key": idem})

def karuhun_check_payment(token, timeout=10):
    return karuhun_request("POST", "/v1/payment/check", {"token": token, "wait": False}, timeout=timeout)

def gateway_payment_state(payload):
    """Balik (state, transaction_id): paid / unpaid / unknown."""
    if not isinstance(payload, dict):
        return "unknown", None
    dicts = [payload]
    inner = payload.get("data")
    if isinstance(inner, dict):
        dicts.append(inner)
    for d in list(dicts):
        tx = d.get("transaction")
        if isinstance(tx, dict):
            dicts.append(tx)
    txid = None
    for d in dicts:
        txid = d.get("transactionId") or d.get("transaction_id") or d.get("trxId") or d.get("trx_id")
        if txid:
            break
    paid_flag = None
    for d in dicts:
        if d.get("paid") is not None:
            paid_flag = d.get("paid")
            break
    for key in ("status", "Status", "payment_status", "PaymentStatus", "TrxStatus", "trxStatus"):
        v = None
        for d in dicts:
            if d.get(key) is not None:
                v = d.get(key)
                break
        if v is None:
            continue
        s = str(v).strip().lower()
        if s in _PAID_VALUES:
            return "paid", txid
        if s in _UNPAID_VALUES:
            return "unpaid", None
        log("gateway status tidak dikenal: %s=%r" % (key, v))
        return "unknown", None
    if paid_flag is True:
        return "paid", txid
    if paid_flag is False:
        return "unpaid", None
    return "unknown", None

def karuhun_check_any_paid(order, timeout=10):
    """Cek token aktif order. Balik (state, txid, paid_amount)."""
    token = order.get("karuhun_token")
    if not token:
        return "unknown", None, None
    res = karuhun_check_payment(token, timeout=timeout)
    if not res.get("ok"):
        return "unknown", None, None
    state, txid = gateway_payment_state(res.get("json") or {})
    amt = None
    if state == "paid":
        amt = order.get("karuhun_amount")
    return state, txid, (int(amt) if amt else None)

def karuhun_qr_image_local(qr_str, order_id):
    if not qr_str:
        return None
    try:
        import segno
    except ImportError:
        log("segno belum terpasang, gambar QR Karuhun tidak bisa dibuat")
        return None
    try:
        path = os.path.join(tempfile.gettempdir(), "topnod_qr_%s.png" % order_id)
        segno.make(qr_str, error="m").save(path, scale=8, border=2)
        return path
    except Exception as e:
        log("karuhun buat QR lokal %s gagal: %s" % (order_id, e))
        return None

def karuhun_tx_fields(payload):
    """Ambil QrString + token dari respons create transaction."""
    if not isinstance(payload, dict):
        return None, None
    dicts = [payload]
    for k in ("data", "transaction"):
        if isinstance(payload.get(k), dict):
            dicts.append(payload[k])
    qr = token = None
    for d in dicts:
        qr = qr or d.get("QrString") or d.get("qrString") or d.get("qr_string") or d.get("qris_string")
        token = token or d.get("token") or d.get("transactionId") or d.get("transaction_id")
    return qr, token

# ---------------------------------------------------------------- orders
ACTIVE_STATUSES = ("queued", "awaiting_karuhun", "working")
SLOT_STATUSES = ("queued", "awaiting_karuhun", "working", "done")

def orders_today(orders=None):
    today = business_today()
    out = []
    for o in (orders if orders is not None else load_orders()):
        if not isinstance(o, dict):
            continue
        if business_day(int(o.get("created_at") or 0)) == today:
            out.append(o)
    return out

def slots_remaining(orders=None):
    used = sum(1 for o in orders_today(orders) if o.get("status") in SLOT_STATUSES)
    return max(0, DAILY_SLOTS - used)

def stock_line(orders=None):
    """Baris sisa stock untuk /start dan panel admin, simpel dan jelas:
    'Sisa stock: 4 ✅' kalau masih ada, 'Sisa stock: 0 ❌' kalau habis.
    Tanpa 'dari 5' yang membingungkan."""
    rem = slots_remaining(orders)
    return "Sisa stock: %d %s" % (rem, "✅" if rem > 0 else "❌")

def next_order_id(orders=None):
    """ID order unik: nomor urut MAKSIMUM dari SEMUA order dengan prefix
    tanggal hari kerja yang sama, +1, dan dipastikan belum dipakai.
    JANGAN hitung hanya orders_today(): order yang dibuat sebelum jam
    12:00 siang masuk hari kerja kemarin dan tidak terhitung di hari
    ini, sehingga ID bisa DOBEL (kejadian 9 Des 2026 19:55 WIB: order
    baru dapat TN-20261209-003 yang sama dengan order Han yang sudah
    done, Karuhun tolak 409 Idempotency-Key sudah dipakai, dan
    save_one_order menimpa order Han sampai hilang dari orders.json)."""
    today = business_today()
    prefix = "TN-%s-" % today.replace("-", "")
    orders = load_orders() if orders is None else orders
    n = 1
    for o in (orders or []):
        oid = (o or {}).get("order_id") or ""
        if oid.startswith(prefix):
            try:
                num = int(oid.rsplit("-", 1)[1])
            except Exception:
                continue
            if num >= n:
                n = num + 1
    existing = {(o or {}).get("order_id") for o in (orders or [])}
    while ("%s%03d" % (prefix, n)) in existing:
        n += 1
    return "%s%03d" % (prefix, n)

def queue_position(order, orders=None):
    """Posisi antrean: 0 = sedang dikerjakan / giliran bayar, 1 = antrean #1, dst."""
    act = [o for o in (orders if orders is not None else load_orders())
           if isinstance(o, dict) and o.get("status") in ACTIVE_STATUSES]
    act.sort(key=lambda o: int(o.get("created_at") or 0))
    for i, o in enumerate(act):
        if o.get("order_id") == order.get("order_id"):
            return i
    return -1

def queue_text(order, orders=None):
    pos = queue_position(order, orders)
    if pos <= 0:
        return "Sedang dikerjakan."
    return "Sedang mengerjakan orderan lain, antrean #%d." % pos

def create_order(chat_id, user_id, referral_code, quantity=10, orders=None):
    """Buat order baru. Balik (order, error). error None kalau sukses."""
    with DATA_LOCK:
        code = (referral_code or "").strip()
        if not code:
            return None, "Kode referral tidak boleh kosong. Kirim kode referral TopNod kamu."
        if not code.upper().startswith("TRTN"):
            return None, ("Kode referral TopNod biasanya diawali TRTN "
                          "(contoh: TRTN1_EPYLE63BT). Cek lagi kodenya, ya — "
                          "kemungkinan salah ketik atau bukan kode referral TopNod.")
        if len(code) > 100:
            return None, "Kode referral terlalu panjang."
        try:
            quantity = int(quantity)
        except Exception:
            quantity = 10
        if quantity not in QUANTITY_CHOICES:
            return None, "Pilih jumlah 10 atau 30 reff."
        if is_paused():
            return None, "Layanan sedang jeda/istirahat. Coba lagi nanti, ya."
        act = active_order(orders)
        if act is not None:
            if int(act.get("buyer_chat_id") or 0) == int(chat_id):
                return None, "Kamu sudah punya order yang sedang diproses (%s). Tunggu sampai selesai ya." % act.get("order_id")
            return None, ("⏳ Layanan sedang diorder oleh %s. "
                          "Tekan 🛒 Order untuk masuk antrean — bot kabari begitu kunci terbuka, siapa cepat dia dapat." % censored_buyer_label(act.get("buyer_chat_id"), act))
        orders = load_orders() if orders is None else orders
        if slots_remaining(orders) <= 0:
            return None, "Stock hari ini sudah habis (5 order/hari). Coba lagi setelah jam 12:00 siang besok, ya."
        today = orders_today(orders)
        for o in today:
            if o.get("status") in SLOT_STATUSES and (o.get("referral_code") or "").strip().lower() == code.lower():
                return None, "Kode referral ini sudah dipakai order hari ini. 1 kode referral = 1 order per hari."
        now = int(time.time())
        order = {"order_id": next_order_id(orders), "buyer_chat_id": chat_id,
                 "buyer_id": user_id, "referral_code": code,
                 "quantity": quantity, "price": price_for(chat_id, quantity, orders),
                 "status": "queued", "progress": 0, "started": False,
                 "created_at": now, "karuhun_regen_count": 0}
        orders.append(order)
        save_orders(orders)
        return order, None


def active_order(orders=None):
    """Order yang sedang dikerjakan/dibayar (paling awal)."""
    act = [o for o in (orders if orders is not None else load_orders())
           if isinstance(o, dict) and o.get("status") in ("awaiting_karuhun", "working")]
    if not act:
        return None
    act.sort(key=lambda o: int(o.get("created_at") or 0))
    return act[0]

def issue_qris(order):
    """Buat QRIS Karuhun untuk order yang sudah di depan antrean. Balik True kalau QRIS terkirim."""
    if is_paused():
        return False
    now0 = int(time.time())
    order["karuhun_last_try_at"] = now0
    res = karuhun_create_transaction(order)
    if not res.get("ok"):
        save_one_order(order)
        log("karuhun create %s gagal: %s" % (order.get("order_id"), res.get("error")))
        send_message(ADMIN_CHAT_ID, "⚠️ QRIS order %s gagal dibuat: %s. Cek Karuhun, lalu order tetap di antrean." % (order.get("order_id"), res.get("error")))
        return False
    payload = res.get("json") or {}
    qr_str, token = karuhun_tx_fields(payload)
    if not qr_str or not token:
        log("karuhun create %s respons tanpa QrString/token: %s" % (order.get("order_id"), payload))
        send_message(ADMIN_CHAT_ID, "⚠️ QRIS order %s gagal: respons Karuhun tanpa QR/token." % order.get("order_id"))
        return False
    amount = None
    for d in (payload, payload.get("data") if isinstance(payload.get("data"), dict) else {}):
        if d.get("amount"):
            try:
                amount = int(d.get("amount"))
            except Exception:
                pass
    now = int(time.time())
    order["karuhun_token"] = token
    order["karuhun_amount"] = amount or int(order.get("price") or PRICE_PER_REF * 10)
    order["karuhun_created_at"] = now
    order["karuhun_expired_at"] = now + KARUHUN_QRIS_TTL
    order["status"] = "awaiting_karuhun"
    save_one_order(order)
    qty = int(order.get("quantity") or 10)
    caption = ("💳 Silakan bayar\n\n"
               "Order: %s\n"
               "Kode referral: %s\n"
               "Jumlah: %d reff\n"
               "Total bayar: Rp%s\n\n"
               "Scan QRIS di bawah ini. QRIS berlaku 15 menit.\n"
               "Bayar dengan nominal yang TEPAT (termasuk kode uniknya).\n"
               "Setelah bayar, bot mengecek otomatis." % (
                   order.get("order_id"), html.escape(order.get("referral_code") or ""),
                   qty,
                   "{:,}".format(order["karuhun_amount"]).replace(",", ".")))
    path = karuhun_qr_image_local(qr_str, order.get("order_id"))
    if path:
        send_photo(order.get("buyer_chat_id"), path, caption=caption)
    else:
        send_message(order.get("buyer_chat_id"), caption + "\n\nQRIS gagal dibuat, hubungi admin.")
    log("QRIS diterbitkan %s (Rp%s)" % (order.get("order_id"), order["karuhun_amount"]))
    return True

def advance_queue():
    """Kalau tidak ada order aktif, majukan order antrean paling depan ke QRIS.
    Saat jeda aktif, tidak ada QRIS baru yang diterbitkan."""
    with DATA_LOCK:
        if is_paused():
            return None
        orders = load_orders()
        if active_order(orders):
            return None
        queued = [o for o in orders if isinstance(o, dict) and o.get("status") == "queued"]
        if not queued:
            return None
        queued.sort(key=lambda o: int(o.get("created_at") or 0))
        nxt = queued[0]
        # Jangan hammer Karuhun kalau create baru saja gagal (retry maks 1x/2 menit).
        if int(nxt.get("karuhun_last_try_at") or 0) > int(time.time()) - 120:
            return None
        log("advance_queue: giliran %s" % nxt.get("order_id"))
        if issue_qris(nxt):
            return nxt
        return None

def notify_lock_open():
    """Kunci terbuka: kabari SEMUA penunggu antrean bahwa kunci sudah
    terbuka dan siapa cepat dia dapat (FCFS) — TANPA reservasi untuk
    siapa pun. Setelah dikabari, daftar penunggu dikosongkan.
    Balik jumlah penunggu yang dikabari."""
    with DATA_LOCK:
        if is_paused():
            return 0
        if active_order():
            return 0
        orders = load_orders()
        if any(isinstance(o, dict) and o.get("status") == "queued" for o in orders):
            return 0
        if load_entry_hold():
            return 0
        waiters = load_queue_waiters()
        if not waiters:
            return 0
        save_queue_waiters([])
        for w in waiters:
            try:
                send_message(w["chat_id"],
                             "🔓 Kunci sudah terbuka! Siapa cepat dia dapat — tekan 🛒 Order sekarang, lalu kirim kode referral kamu dalam 10 menit.",
                             reply_markup=start_keyboard())
            except Exception:
                pass
        try:
            send_message(ADMIN_CHAT_ID,
                         "🔓 Kunci terbuka — %d penunggu antrean sudah dikabari (siapa cepat dia dapat). Sisa penunggu: 0." % len(waiters))
        except Exception:
            pass
        log("kunci terbuka, kabar ke %d penunggu antrean" % len(waiters))
        return len(waiters)

def sweep_entry_hold():
    """Kedaluarsa kunci entry 10 menit: hapus entry + state kode
    pemegang, kabari pemegang, lalu kabari semua penunggu bahwa kunci
    sudah terbuka (FCFS, tanpa reservasi). Beku saat jeda (entry
    tidak kedaluwarsa selama layanan dijeda).
    Balik chat_id yang kedaluwarsa atau None."""
    with DATA_LOCK:
        if is_paused():
            return None
        entry = load_entry_hold()
        if not entry:
            return None
        if int(time.time()) < int(entry.get("expires_at") or 0):
            return None
        holder = entry.get("chat_id")
        clear_entry_hold()
        users = load_users()
        if str(holder) in users:
            users.pop(str(holder), None)
            save_users(users)
        try:
            send_message(holder,
                         "⏰ Waktu 10 menit untuk kirim kode referral sudah habis, kuncimu lepas. Tekan 🛒 Order lagi kalau mau antre.",
                         reply_markup=start_keyboard())
        except Exception:
            pass
        log("entry %s kedaluwarsa" % holder)
        notify_lock_open()
        return holder

def advance_turn():
    """Majukan giliran: order queued -> QRIS dulu; kalau tidak ada,
    kabari semua penunggu antrean bahwa kunci sudah terbuka (FCFS)."""
    advanced = advance_queue()
    if advanced is None:
        notify_lock_open()
    return advanced


def karuhun_poll_once():
    """Satu putaran cek bayar order awaiting_karuhun. Cek bayar DULU,
    baru kedaluwarsa; kalau cek tidak bisa dibaca (unknown), jangan
    kedaluwarsakan. Saat jeda aktif, poll dijeda juga: tidak ada
    pembayaran baru yang diproses dan tidak ada yang kedaluwarsa —
    semua lanjut lagi begitu jeda dibuka."""
    if is_paused():
        return
    orders = load_orders()
    now = int(time.time())
    for o in list(orders):
        try:
            if not isinstance(o, dict) or o.get("status") != "awaiting_karuhun":
                continue
            state, txid, paid_amt = karuhun_check_any_paid(o)
            if state == "paid":
                fresh = find_order(load_orders(), o["order_id"])
                if not fresh or fresh.get("status") != "awaiting_karuhun":
                    continue
                o = fresh
                o["status"] = "working"
                o["paid_at"] = now
                if txid:
                    o["karuhun_transaction_id"] = txid
                if paid_amt:
                    o["karuhun_paid_amount"] = paid_amt
                save_one_order(o)
                send_message(o["buyer_chat_id"],
                             "✅ Pembayaran order %s terdeteksi (Rp%s). Pengerjaan segera dimulai, estimasi 1-2 jam." % (
                                 o["order_id"], "{:,}".format(paid_amt or o.get("price") or 10000).replace(",", ".")))
                send_message(ADMIN_CHAT_ID,
                             "💰 Pembayaran masuk!\n🎡 Kode referral:\n%s\n🆔 %s — Rp%s\n▶️ Tekan Mulai kalau sudah mulai kerjakan." % (
                                 o.get("referral_code") or "-",
                                 o["order_id"], "{:,}".format(paid_amt or o.get("price") or 10000).replace(",", ".")),
                             reply_markup=copy_code_keyboard(o.get("referral_code") or ""))
                log("karuhun poll %s terbayar" % o["order_id"])
                continue
            if state == "unknown":
                log("karuhun poll %s: cek bayar tidak bisa dibaca, tunda kedaluwarsa" % o["order_id"])
                continue
            exp = int(o.get("karuhun_expired_at") or (int(o.get("created_at") or 0) + KARUHUN_QRIS_TTL))
            if now >= exp + PAYMENT_GRACE_SECONDS:
                fresh = find_order(load_orders(), o["order_id"])
                if not fresh or fresh.get("status") != "awaiting_karuhun":
                    continue
                o = fresh
                o["status"] = "expired_karuhun"
                save_one_order(o)
                send_message(o["buyer_chat_id"],
                             "⏰ QRIS order %s sudah kedaluwarsa (15 menit) dan belum dibayar. Order ditutup. Silakan order lagi kalau stock masih ada." % o["order_id"])
                send_message(ADMIN_CHAT_ID, "⏰ Order %s kedaluwarsa (tidak dibayar)." % o["order_id"])
                log("karuhun poll %s kedaluwarsa" % o["order_id"])
                advance_turn()
        except Exception as e:
            log("karuhun poll error: %s" % e)

def karuhun_reconcile_once():
    """Reconcile berkala: jalankan poll sekali lagi (cek bayar ulang
    order awaiting_karuhun). Dipisah supaya intervalnya beda."""
    karuhun_poll_once()

# ---------------------------------------------------------------- teks
def start_text(chat_id=None):
    repeat30 = bool(chat_id) and has_bought_30(chat_id)
    price30 = "Rp25.000 (harga repeat order, khusus kamu yang sudah pernah beli 30 reff)" if repeat30 else "Rp30.000"
    paused_note = ("\n⏸ Layanan sedang JEDA/istirahat 😴\n"
                   "   Order baru belum bisa dibuat, coba lagi nanti ya 🙏\n"
                   "   (Kamu akan dikabari begitu layanan buka lagi 🔔)\n"
                   if is_paused() else "")
    return ("🎡 Open Jasa Reff TopNod ✨\n"
            "💫 TopNod x USDC Spin 🎰\n"
            "\n"
            "💰 Harga: Rp1.000/reff\n"
            "   • ✨ 10 reff = Rp10.000\n"
            "   • ✨ 30 reff = %s\n"
            "\n"
            "🎟️ Admin hanya menerima 5 order per hari\n"
            "%s\n"
            "\n"
            "⏱️ Estimasi pengerjaan: 1-2 jam\n"
            "\n"
            "🙌 Dikerjakan manual oleh admin, satu per satu\n"
            "   Kalau ada antrean, order kamu dikerjakan setelah order sebelumnya selesai 🙏\n"
            "%s\n"
            "📩 1 order = 1 kode referral kamu\n"
            "👤 Admin akan daftarkan akun pakai kode itu\n"
            "📈 Progres dilaporkan per 5 reff" % (
                price30, stock_line(), paused_note))

def start_keyboard():
    return url_keyboard([
        [("🛒 Order", "order")],
        [("ℹ️ Info", "info"), ("👤 Akun Saya", "akun")],
    ])

def info_text(chat_id=None):
    repeat30 = bool(chat_id) and has_bought_30(chat_id)
    price30 = "Rp25.000 (harga repeat order kamu)" if repeat30 else "Rp30.000"
    return ("ℹ️ Info — Open Jasa Reff Topnod\n\n"
            "%s\n\n"
            "💰 Rp1.000/reff: 10 reff = Rp10.000, 30 reff = %s.\n"
            "🎟️ Admin hanya menerima 5 order per hari, 1 kode referral = 1 order/hari, reset jam 12:00 siang besok.\n"
            "⏱️ Estimasi pengerjaan 1-2 jam (estimasi saja, bukan janji pasti).\n"
            "📋 Antrean: satu order dikerjakan sampai selesai, baru lanjut "
            "berikutnya. Kalau ada order lain sedang dikerjakan, kamu masuk "
            "antrean tanpa bayar dulu, baru bayar saat giliranmu tiba.\n"
            "💳 Bayar pakai QRIS otomatis (ShopeePay).\n\n"
            "Cara order: tekan 🛒 Order, pilih jumlah, lalu kirim kode referral TopNod kamu.\n\n"
            "📜 Syarat & Ketentuan\n"
            "1. 1 kode referral = 1 order per hari, reset jam 12:00 siang besok.\n"
            "2. Maksimal 30 referral per 1 kode referral per hari.\n"
            "3. Pilihan order: 10 reff Rp10.000 atau 30 reff Rp30.000 (repeat order 30 reff Rp25.000 bagi yang sudah pernah beli 30 reff).\n"
            "4. Admin hanya menerima 5 order per hari; kalau habis, coba lagi setelah jam 12:00 siang besok.\n"
            "5. Kode referral harus diawali TRTN.\n"
            "6. Order dikerjakan satu per satu sesuai antrean; pembeli bayar "
            "saat gilirannya tiba.\n"
            "7. QRIS berlaku 15 menit, bayar dengan nominal yang tepat.\n"
            "8. Estimasi pengerjaan 1-2 jam, hanya estimasi bukan janji pasti.\n"
            "9. Progres pengerjaan dilaporkan per 5 referral.\n"
            "10. Layanan bisa dijeda sementara saat admin istirahat; order "
            "yang sudah masuk tetap aman dan lanjut setelah jeda dibuka. "
            "Pembeli yang mencoba order saat jeda akan dikabari begitu layanan buka lagi.\n"
            "11. Pembeli hanya diminta kode referral, tidak diminta data pribadi lain.\n"
            "12. Ketuk Order langsung pegang kunci 10 menit untuk kirim kode; kalau habis, kunci lepas otomatis dan semua penunggu dikabari kunci sudah terbuka, siapa cepat dia dapat. Order yang belum dibayar bisa dibatalkan dengan /batal atau /cancel." % (PRODUCT_NAME, price30))

def my_orders_text(chat_id):
    mine = [o for o in load_orders() if o.get("buyer_chat_id") == chat_id]
    mine.sort(key=lambda o: int(o.get("created_at") or 0), reverse=True)
    if not mine:
        return "👤 Akun Saya\n\nBelum ada order. Tekan 🛒 Order untuk mulai."
    lines = ["👤 Akun Saya — riwayat order:\n"]
    labels = {"queued": "⏳ Antrean", "awaiting_karuhun": "💳 Menunggu bayar",
              "working": "🔧 Dikerjakan", "done": "✅ Selesai",
              "expired_karuhun": "⏰ Kedaluwarsa", "refunded": "↩️ Dibatalkan/refund",
              "cancelled": "❌ Batal"}
    for o in mine[:10]:
        lines.append("%s — %s — %s/%s — %s" % (
            o.get("order_id"), labels.get(o.get("status"), o.get("status")),
            o.get("progress") or 0, o.get("quantity") or 10, html.escape(o.get("referral_code") or "")))
    return "\n".join(lines)

PAID_PANEL_STATUSES = ("working", "done", "refunded")

def unpaid_holding_orders(orders=None):
    """Order belum bayar yang menahan giliran/antrean (queued dan
    awaiting_karuhun). Tetap menahan slot + giliran selama QRIS
    berlaku, tapi TIDAK tampil di daftar order panel admin."""
    return [o for o in (orders if orders is not None else load_orders())
            if isinstance(o, dict) and o.get("status") in ("queued", "awaiting_karuhun")]

def admin_text():
    orders = orders_today()
    lines = ["🛠 Panel Admin — TopNod\n",
             "Layanan: %s\n" % ("⏸ JEDA/istirahat" if is_paused() else "✅ Buka"),
             stock_line(orders) + "\n"]
    unpaid = unpaid_holding_orders(orders)
    if unpaid:
        exps = [int(o.get("karuhun_expired_at") or 0) for o in unpaid if o.get("karuhun_expired_at")]
        exp_txt = ("QRIS berlaku sampai %s" % wib_str(min(exps), "%H:%M")) if exps else "menunggu bayar"
        lines.append("\n⏳ %d order menunggu bayar (%s)" % (len(unpaid), exp_txt))
    paid = [o for o in orders if o.get("status") in PAID_PANEL_STATUSES]
    paid.sort(key=lambda o: int(o.get("created_at") or 0))
    if not paid:
        lines.append("\nTidak ada order yang sudah dibayar hari ini.")
    labels = {"working": "🔧 dikerjakan", "done": "✅ selesai", "refunded": "↩️ refund"}
    for o in paid:
        lines.append("\n%s — %s" % (o.get("order_id"), labels.get(o.get("status"), o.get("status"))))
        lines.append("Kode: %s | %d reff | Progres: %s/%s | Rp%s" % (
            o.get("referral_code") or "-", o.get("quantity") or 10,
            o.get("progress") or 0, o.get("quantity") or 10,
            "{:,}".format(o.get("karuhun_paid_amount") or o.get("price") or 10000).replace(",", ".")))
    done = [o for o in orders if o.get("status") == "done"]
    if done:
        lines.append("\n✅ Selesai hari ini: %d order" % len(done))
    _vote = load_vote()
    if _vote.get("active"):
        _o, _c = vote_tally(_vote)
        lines.append("\n📊 Voting: ✅ Buka %d | ❌ Jangan buka %d (total %d suara)" % (_o, _c, _o + _c))
    return "\n".join(lines)

def admin_keyboard():
    orders = orders_today()
    working = [o for o in orders if o.get("status") == "working"]
    working.sort(key=lambda o: int(o.get("created_at") or 0))
    rows = []
    if is_paused():
        rows.append([("▶️ Buka layanan", "unpause")])
    else:
        rows.append([("⏸ Jeda layanan", "pause")])
    if unpaid_holding_orders(orders):
        rows.append([("❌ Batalkan order", "cancel_unpaid")])
    rows.append([("📊 Kirim Voting", "send_vote")])
    for o in working:
        oid = o.get("order_id")
        qty = int(o.get("quantity") or 10)
        rows.append([("▶️ Mulai %s" % oid, "mulai:%s" % oid)])
        steps = list(range(5, qty, 5))
        for i in range(0, len(steps), 2):
            rows.append([("📈 Progres %d/%d" % (n, qty), "prog:%s:%d" % (oid, n)) for n in steps[i:i + 2]])
        rows.append([("✅ Selesai (%d/%d) %s" % (qty, qty, oid), "done:%s" % oid)])
        rows.append([("↩️ Refund %s" % oid, "refund:%s" % oid)])
    rows.append([("🔄 Refresh", "admin")])
    return url_keyboard(rows)

# ---------------------------------------------------------------- handler
def handle_start(chat_id):
    send_message(chat_id, start_text(chat_id), reply_markup=start_keyboard())

def handle_info(chat_id):
    send_message(chat_id, info_text(chat_id), reply_markup=start_keyboard())

def handle_akun(chat_id):
    send_message(chat_id, my_orders_text(chat_id), reply_markup=start_keyboard())

def handle_admin(chat_id):
    if chat_id != ADMIN_CHAT_ID:
        send_message(chat_id, "⛔ Akses ditolak. Panel ini hanya untuk admin.")
        return
    send_message(chat_id, admin_text(), reply_markup=admin_keyboard())

def _turn_busy(orders=None):
    """True kalau giliran sedang dipegang orang lain: ada order aktif
    (awaiting_karuhun/working) atau entry 10 menit milik orang lain.
    Order queued saja tidak menghalangi — dia akan maju duluan secara FIFO."""
    if active_order(orders):
        return True
    entry = load_entry_hold()
    if entry:
        return True
    return False

def _show_qty_picker(chat_id):
    label30 = "30 reff — Rp25.000 (repeat)" if has_bought_30(chat_id) else "30 reff — Rp30.000"
    send_message(chat_id,
                 "🛒 Order — Open Jasa Reff Topnod\n\n"
                 "Pilih jumlah reff (Rp1.000/reff):",
                 reply_markup=url_keyboard([
                     [("10 reff — Rp10.000", "qty:10")],
                     [(label30, "qty:30")],
                 ]))

def ask_quantity(chat_id):
    sweep_entry_hold()
    if is_paused():
        add_pause_waiter(chat_id)
        send_message(chat_id,
                     "⏸ Layanan sedang jeda/istirahat. Order baru belum bisa dibuat.\n\n"
                     "Kamu akan dikabari begitu layanan buka lagi, jadi tidak perlu bolak-balik cek.",
                     reply_markup=start_keyboard())
        return
    orders = load_orders()
    mine_active = [o for o in orders if isinstance(o, dict) and o.get("buyer_chat_id") == chat_id and o.get("status") in ("awaiting_karuhun", "working")]
    if mine_active:
        mine_active.sort(key=lambda o: int(o.get("created_at") or 0))
        send_message(chat_id,
                     "🔧 Order kamu %s sedang diproses, progres dilaporkan per 5 ya." % mine_active[0].get("order_id"),
                     reply_markup=start_keyboard())
        return
    mine_queued = [o for o in orders if isinstance(o, dict) and o.get("buyer_chat_id") == chat_id and o.get("status") == "queued"]
    if mine_queued:
        pos = queue_position(mine_queued[0], orders)
        if pos <= 0:
            txt = "⏳ Order kamu sudah di depan antrean, QRIS segera diterbitkan. Bot kabari begitu QRIS kamu siap ya."
        else:
            txt = "⏳ Order kamu masih di antrean #%d. Bot kabari begitu QRIS kamu diterbitkan ya." % pos
        send_message(chat_id, txt, reply_markup=start_keyboard())
        return
    entry = load_entry_hold()
    if entry and int(entry.get("chat_id") or 0) == int(chat_id):
        if not entry.get("picker_shown"):
            entry["picker_shown"] = True
            save_entry_hold(entry)
            _show_qty_picker(chat_id)
            return
        mins = max(1, -(-entry_remaining(chat_id) // 60))
        send_message(chat_id,
                     "⏳ Kamu masih pegang kunci, sisa %d menit untuk kirim kode referral.\nKirim kodenya sekarang ya — contoh: TRTN1_EPYLE63BT." % mins,
                     reply_markup=start_keyboard())
        return
    pos = queue_waiter_position(chat_id)
    if pos > 0:
        send_message(chat_id,
                     "⏳ Kamu masih di antrean #%d. Bot kabari begitu kunci terbuka, siapa cepat dia dapat ya, jadi tidak perlu bolak-balik cek." % pos,
                     reply_markup=start_keyboard())
        return
    if _turn_busy(orders):
        add_queue_waiter(chat_id, chat_id)
        pos = queue_waiter_position(chat_id)
        send_message(chat_id,
                     "⏳ Layanan sedang diorder oleh %s. Kamu masuk antrean #%d — bot kabari begitu kunci terbuka, siapa cepat dia dapat ya, jadi tidak perlu bayar dulu." % (current_buyer_censored_label(orders), pos),
                     reply_markup=start_keyboard())
        return
    set_entry_hold(chat_id, chat_id)
    entry = load_entry_hold()
    if entry:
        entry["picker_shown"] = True
        save_entry_hold(entry)
    _show_qty_picker(chat_id)

def ask_referral(chat_id, quantity):
    if is_paused():
        send_message(chat_id,
                     "⏸ Layanan sedang jeda/istirahat. Order baru belum bisa dibuat, coba lagi nanti, ya.",
                     reply_markup=start_keyboard())
        return
    st = _entry_status(chat_id)
    if st == "expired":
        return  # sweep sudah kabari waktu habis
    if st != "ok":
        send_message(chat_id,
                     "⏰ Kuncimu sudah habis atau belum pegang kunci. Tekan 🛒 Order dulu untuk pegang kunci 10 menit ya.",
                     reply_markup=start_keyboard())
        return
    entry = load_entry_hold()
    entry["quantity"] = int(quantity)
    save_entry_hold(entry)
    users = load_users()
    users[str(chat_id)] = {"awaiting_code": True, "quantity": int(quantity)}
    save_users(users)
    send_message(chat_id,
                 "🛒 Order %d reff — Rp%s\n\n"
                 "Kirim kode referral TopNod kamu (teks).\n"
                 "Contoh: TRTN1_EPYLE63BT\n"
                 "Admin akan daftarkan %d akun pakai kode itu, progres dilaporkan per 5.\n\n"
                 "⏳ Kamu punya 10 menit untuk kirim kode.\n"
                 "Ketik /batal untuk batal." % (
                     quantity, "{:,}".format(price_for(chat_id, quantity)).replace(",", "."),
                     quantity))

def handle_referral_code(chat_id, user_id, code, username=None, first_name=None):
    users = load_users()
    state = users.get(str(chat_id)) or {}
    in_flow = bool(state.get("awaiting_code"))
    if not is_paused():
        expired = sweep_entry_hold()
        if expired is not None and int(expired) == int(chat_id):
            return  # sweep sudah kabari waktu habis + promosikan penunggu
    pos = queue_waiter_position(chat_id)
    if pos > 0:
        send_message(chat_id,
                     "⏳ Kamu masih di antrean #%d. Nanti begitu kunci terbuka bot kabari, siapa cepat dia dapat — baru kirim kode itu ya." % pos,
                     reply_markup=start_keyboard())
        return
    if not in_flow:
        # Kode dikirim tanpa alur: beri panduan, bukan fallback /start.
        if (code or "").strip().upper().startswith("TRTN"):
            send_message(chat_id,
                         "Kamu mengirim kode referral, tapi belum mulai order. Tekan 🛒 Order, pilih jumlah, lalu kirim kode itu lagi ya.",
                         reply_markup=start_keyboard())
        else:
            send_message(chat_id,
                         "Kode referral TopNod biasanya diawali TRTN (contoh: TRTN1_EPYLE63BT). Cek lagi kodenya, ya — kemungkinan salah ketik atau bukan kode referral TopNod.",
                         reply_markup=start_keyboard())
        return
    entry = load_entry_hold()
    if not entry or int(entry.get("chat_id") or 0) != int(chat_id):
        users.pop(str(chat_id), None)
        save_users(users)
        send_message(chat_id,
                     "⏰ Waktu 10 menit untuk kirim kode sudah habis. Tekan 🛒 Order lagi untuk antre.",
                     reply_markup=start_keyboard())
        return
    quantity = int(state.get("quantity") or entry.get("quantity") or 10)
    order, err = create_order(chat_id, user_id, code, quantity)
    if err:
        # Kode ditolak: kunci + kesempatan kirim ulang TETAP berlaku
        # sampai window 10 menit habis — state tidak dihapus.
        send_message(chat_id, "❌ %s\n\nKamu masih bisa kirim kode lain selama sisa waktu kunci ya." % err, reply_markup=start_keyboard())
        return
    # Simpan username pembeli di order, supaya penunggu berikutnya bisa
    # dikabari siapa yang sedang order (disensor) walau seen_users belum
    # mencatatnya. Notif admin tetap nama lengkap, tidak disensor.
    order["buyer_username"] = username or ""
    order["buyer_first_name"] = first_name or ""
    save_one_order(order)
    # Kabari admin sekali untuk SETIAP order baru, di sini (bukan di
    # akhir fungsi): order yang langsung ke QRIS kembali lebih awal
    # dari fungsi ini dan sebelumnya tidak pernah memicu notif ini.
    send_message(ADMIN_CHAT_ID, "🎉 Order baru masuk!\n🎡 Kode referral:\n%s\n🆔 %s\n📦 %d reff — Rp%s\n👤 Pembeli: %s" % (
        order.get("referral_code"), order.get("order_id"), quantity,
        "{:,}".format(int(order.get("price") or quantity * PRICE_PER_REF)).replace(",", "."),
        user_label(username, first_name)),
        reply_markup=copy_code_keyboard(order.get("referral_code")))
    users.pop(str(chat_id), None)
    save_users(users)
    clear_entry_hold()
    pos = queue_position(order)
    if pos <= 0 and order.get("status") == "queued":
        # Tidak ada order aktif: langsung giliran, terbitkan QRIS.
        if not active_order():
            if is_paused():
                send_message(chat_id, "✅ Order %s diterima (%d reff). Layanan sedang jeda, QRIS dikirim begitu jeda dibuka." % (
                    order.get("order_id"), quantity))
                return
            if issue_qris(order):
                return
            send_message(chat_id, "✅ Order %s diterima. QRIS gagal dibuat, admin akan cek. Kode: %s" % (
                order.get("order_id"), order.get("referral_code")))
            return
    if pos <= 0:
        text = ("✅ Order %s diterima.\nKode referral: %s\nJumlah: %d reff\n\n%s" % (
            order.get("order_id"), order.get("referral_code"), quantity, queue_text(order)))
    else:
        text = ("✅ Order %s diterima.\nKode referral: %s\nJumlah: %d reff\n\n%s\n"
                "Kamu belum perlu bayar. Bot kabari begitu QRIS kamu diterbitkan." % (
                    order.get("order_id"), order.get("referral_code"), quantity, queue_text(order)))
    send_message(chat_id, text, reply_markup=start_keyboard())

def admin_action(action, order_id, chat_id, step_arg=None):
    orders = load_orders()
    o = find_order(orders, order_id)
    if not o:
        send_message(chat_id, "Order %s tidak ditemukan." % order_id)
        return
    buyer = o.get("buyer_chat_id")
    if action == "mulai":
        if o.get("status") != "working":
            send_message(chat_id, "Order %s belum dibayar / bukan status dikerjakan." % order_id)
            return
        o["started"] = True
        save_one_order(o)
        qty = int(o.get("quantity") or 10)
        send_message(buyer, "🔧 Pengerjaan order %s dimulai. Progres dilaporkan per 5 sampai %d/%d." % (order_id, qty, qty))
        send_message(chat_id, "▶️ Pengerjaan %s dimulai, pembeli sudah dikabari." % order_id)
    elif action == "prog":
        if o.get("status") != "working":
            send_message(chat_id, "Order %s bukan status dikerjakan." % order_id)
            return
        qty = int(o.get("quantity") or 10)
        try:
            step = int(step_arg)
        except Exception:
            step = 5
        step = max(5, min(qty - 5 if qty > 5 else qty, step))
        step = (step // 5) * 5
        o["progress"] = step
        save_one_order(o)
        send_message(buyer, "📈 Progres order %s: %d/%d akun sudah didaftarkan." % (order_id, step, qty))
        send_message(chat_id, "📈 Progres %s jadi %d/%d." % (order_id, step, qty))
    elif action == "done":
        if o.get("status") != "working":
            send_message(chat_id, "Order %s bukan status dikerjakan." % order_id)
            return
        o["progress"] = int(o.get("quantity") or 10)
        o["status"] = "done"
        o["done_at"] = int(time.time())
        save_one_order(o)
        qty = int(o.get("quantity") or 10)
        send_message(buyer, "✅ Selesai! Order %s: %d/%d akun sudah didaftarkan pakai kode referral kamu. Terima kasih! 🎉" % (order_id, qty, qty),
                     reply_markup=url_keyboard([[("⭐ Beri Feedback", "feedback:%s" % order_id)]]))
        send_message(chat_id, "✅ Order %s selesai (%d/%d)." % (order_id, qty, qty))
        log("order %s selesai" % order_id)
        advance_turn()
    elif action == "refund":
        if o.get("status") not in ACTIVE_STATUSES:
            send_message(chat_id, "Order %s sudah tidak aktif, tidak bisa refund." % order_id)
            return
        o["status"] = "refunded"
        save_one_order(o)
        send_message(buyer, "↩️ Order %s dibatalkan dan dana dikembalikan admin. Terima kasih atas pengertiannya." % order_id)
        send_message(chat_id, "↩️ Order %s ditandai refunded, pembeli sudah dikabari." % order_id)
        log("order %s refunded (admin)" % order_id)
        advance_turn()

def _clear_buyer_flow_state(chat_id):
    """Hapus kunci entry + state isi kode milik pembeli (tanpa majukan antrean)."""
    entry = load_entry_hold()
    if entry and int(entry.get("chat_id") or 0) == int(chat_id):
        clear_entry_hold()
    users = load_users()
    if str(chat_id) in users:
        users.pop(str(chat_id), None)
        save_users(users)

def cancel_unpaid_order(order, actor="buyer"):
    """Batalkan order BELUM BAYAR (queued/awaiting_karuhun) secara nyata:
    status jadi cancelled (slot + kunci kode hari itu lepas), antrean
    maju. Kalau QRIS sudah terbit, CEK DULU ke Karuhun: kalau sudah
    dibayar, JANGAN batalkan. Balik (ok, teks_untuk_peminta). Pesan ke
    pembeli dikirim dari sini kalau berhasil."""
    with DATA_LOCK:
        fresh = find_order(load_orders(), order.get("order_id"))
        if not fresh:
            return False, "Order tidak ditemukan."
        order = fresh
        oid = order.get("order_id")
        if order.get("status") == "working":
            if actor == "admin":
                return False, ("Order %s sudah dibayar dan sedang dikerjakan — tidak bisa dibatalkan. Pakai Refund kalau memang harus dikembalikan." % oid)
            return False, ("Order %s sudah dibayar dan sedang dikerjakan admin, tidak bisa dibatalkan. Hubungi admin kalau ada kendala." % oid)
        if order.get("status") not in ("queued", "awaiting_karuhun"):
            return False, "Order %s sudah tidak aktif, tidak bisa dibatalkan." % oid
        if order.get("status") == "awaiting_karuhun" and order.get("karuhun_token"):
            state, _txid, _amt = karuhun_check_any_paid(order)
            if state == "paid":
                if actor == "admin":
                    return False, ("Order %s ternyata sudah dibayar — tidak bisa dibatalkan. Pakai Refund kalau memang harus dikembalikan." % oid)
                return False, ("Pembayaran order %s sudah masuk dan sedang diproses, jadi tidak bisa dibatalkan. Hubungi admin kalau ada kendala." % oid)
            if state == "unknown":
                if actor == "admin":
                    return False, "Status pembayaran order %s belum bisa dipastikan. Coba lagi sebentar lagi." % oid
                return False, ("Status pembayaran order %s belum bisa dipastikan sekarang. Coba lagi sebentar lagi, atau hubungi admin." % oid)
        order["status"] = "cancelled"
        order["cancelled_at"] = int(time.time())
        save_one_order(order)
        buyer = order.get("buyer_chat_id")
        if actor == "admin":
            send_message(buyer, "❌ Order %s dibatalkan admin. Stock dan kode referral kamu sudah bebas." % oid)
        else:
            send_message(buyer, "✅ Order %s dibatalkan. Stock dan kode referral kamu sudah bebas — silakan order lagi kalau mau." % oid)
        log("order %s dibatalkan (%s)" % (oid, actor))
        advance_turn()
        return True, "CANCELLED"

def cancel_buyer_order(chat_id):
    """/batal dan /cancel milik pembeli. Balik teks balasan untuk pembeli."""
    with DATA_LOCK:
        orders = load_orders()
        mine = [o for o in orders if isinstance(o, dict) and o.get("buyer_chat_id") == chat_id and o.get("status") in ("queued", "awaiting_karuhun")]
        if mine:
            mine.sort(key=lambda o: int(o.get("created_at") or 0))
            ok, text = cancel_unpaid_order(mine[0], actor="buyer")
            if ok:
                _clear_buyer_flow_state(chat_id)
            return text
        working = [o for o in orders if isinstance(o, dict) and o.get("buyer_chat_id") == chat_id and o.get("status") == "working"]
        if working:
            return "🔧 Order %s sudah dibayar dan sedang dikerjakan admin, tidak bisa dibatalkan. Hubungi admin kalau ada kendala." % working[0].get("order_id")
        entry = load_entry_hold()
        had_entry = bool(entry and int(entry.get("chat_id") or 0) == int(chat_id))
        users = load_users()
        had_state = users.pop(str(chat_id), None) is not None
        if had_state:
            save_users(users)
        if had_entry:
            clear_entry_hold()
            advance_turn()
            return "Order dibatalkan. Tekan 🛒 Order kalau mau mulai lagi."
        if had_state:
            return "Order dibatalkan. Tekan 🛒 Order kalau mau mulai lagi."
        if remove_queue_waiter(chat_id):
            return "✅ Kamu sudah keluar dari antrean. Tekan 🛒 Order kalau mau antre lagi."
        return "Tidak ada order aktif yang bisa dibatalkan. Tekan 🛒 Order kalau mau mulai."

def admin_cancel_order(order_id, chat_id):
    """Tombol 'Batalkan order' di panel admin: hanya untuk order BELUM
    BAYAR. Order working ditolak dan diarahkan pakai Refund."""
    order = find_order(load_orders(), order_id)
    if not order:
        send_message(chat_id, "Order %s tidak ditemukan." % order_id)
        return
    ok, text = cancel_unpaid_order(order, actor="admin")
    if ok:
        send_message(chat_id, "❌ Order %s dibatalkan. %s. Pembeli sudah dikabari." % (order_id, stock_line()))
    else:
        send_message(chat_id, text)

def handle_feedback_button(chat_id, order_id):
    """Tombol 'Beri Feedback' di pesan selesai. Hanya untuk pembeli
    pemilik order yang statusnya done; masuk mode isi feedback."""
    orders = load_orders()
    o = find_order(orders, order_id)
    if not o or o.get("buyer_chat_id") != chat_id or o.get("status") != "done":
        send_message(chat_id, "Feedback hanya bisa dikirim untuk order kamu yang sudah selesai.",
                     reply_markup=start_keyboard())
        return
    if feedback_for_order(order_id):
        send_message(chat_id, "Feedback untuk order ini sudah diterima, terima kasih! 🙏",
                     reply_markup=start_keyboard())
        return
    users = load_users()
    u = users.get(str(chat_id)) or {}
    u["awaiting_feedback"] = order_id
    users[str(chat_id)] = u
    save_users(users)
    send_message(chat_id, "⭐ Terima kasih! Ceritakan pengalaman order kamu di chat ini — ketik saja feedbacknya (maksimal 500 karakter).")

def handle_feedback_text(chat_id, user_id, text):
    """Tangkap teks feedback pembeli yang sedang mode isi feedback."""
    users = load_users()
    u = users.get(str(chat_id)) or {}
    order_id = u.get("awaiting_feedback")
    orders = load_orders()
    o = find_order(orders, order_id) if order_id else None
    if not o or o.get("buyer_chat_id") != chat_id or o.get("status") != "done":
        u.pop("awaiting_feedback", None)
        users[str(chat_id)] = u
        save_users(users)
        send_message(chat_id, "Maaf, order untuk feedback ini sudah tidak tersedia.",
                     reply_markup=start_keyboard())
        return
    if not text:
        send_message(chat_id, "Feedbacknya masih kosong, ketik feedback kamu ya.")
        return
    if len(text) > FEEDBACK_MAX_LEN:
        send_message(chat_id, "Feedbacknya terlalu panjang (maksimal 500 karakter). Tolong dipersingkat ya.")
        return
    if feedback_for_order(order_id):
        u.pop("awaiting_feedback", None)
        users[str(chat_id)] = u
        save_users(users)
        send_message(chat_id, "Feedback untuk order ini sudah diterima, terima kasih! 🙏",
                     reply_markup=start_keyboard())
        return
    fb = {"order_id": order_id, "buyer_chat_id": chat_id,
          "text": text, "at": int(time.time())}
    feedbacks = load_feedbacks()
    feedbacks.append(fb)
    save_feedbacks(feedbacks)
    u.pop("awaiting_feedback", None)
    users[str(chat_id)] = u
    save_users(users)
    send_message(ADMIN_CHAT_ID,
                 "⭐ Feedback baru\nOrder: %s\nPembeli: %s\nIsi:\n%s" % (order_id, chat_id, text))
    send_message(chat_id, "🙏 Terima kasih atas feedbacknya! Senang bisa membantu.",
                 reply_markup=start_keyboard())
    log("feedback %s dari %s" % (order_id, chat_id))

def handle_callback(cb):
    data = cb.get("data") or ""
    chat_id = (cb.get("message") or {}).get("chat", {}).get("id")
    msg_id = (cb.get("message") or {}).get("message_id")
    cq_id = cb.get("id")
    if chat_id is None:
        return
    answer_callback(cq_id)
    frm = cb.get("from") or {}
    notify_new_user(chat_id, frm.get("username"), frm.get("first_name"))
    if data == "order":
        ask_quantity(chat_id)
    elif data == "info":
        edit_message(chat_id, msg_id, info_text(chat_id), reply_markup=start_keyboard())
    elif data == "akun":
        edit_message(chat_id, msg_id, my_orders_text(chat_id), reply_markup=start_keyboard())
    elif data == "admin":
        if chat_id != ADMIN_CHAT_ID:
            send_message(chat_id, "⛔ Akses ditolak. Panel ini hanya untuk admin.")
            return
        edit_message(chat_id, msg_id, admin_text(), reply_markup=admin_keyboard())
    elif data == "pause":
        if chat_id != ADMIN_CHAT_ID:
            send_message(chat_id, "⛔ Akses ditolak.")
            return
        was_paused = is_paused()
        set_paused(True)
        if was_paused:
            send_message(chat_id, "⏸ Layanan sudah dijeda. Order baru dan pembayaran baru ditahan; antrean dan order yang ada tetap tersimpan.")
        else:
            ok, fail = notify_pause_all()
            send_message(chat_id, "⏸ Layanan dijeda. Order baru dan pembayaran baru ditahan; antrean dan order yang ada tetap tersimpan. Notifikasi jeda terkirim ke %d pengguna (%d gagal)." % (ok, fail))
        log("layanan dijeda admin")
        try:
            edit_message(chat_id, msg_id, admin_text(), reply_markup=admin_keyboard())
        except Exception:
            pass
    elif data == "unpause":
        if chat_id != ADMIN_CHAT_ID:
            send_message(chat_id, "⛔ Akses ditolak.")
            return
        set_paused(False)
        notified = notify_pause_waiters()
        if notified:
            send_message(chat_id, "▶️ Layanan dibuka lagi. %d pembeli yang menunggu saat jeda sudah dikabari." % notified)
        else:
            send_message(chat_id, "▶️ Layanan dibuka lagi.")
        log("layanan dibuka admin")
        try:
            edit_message(chat_id, msg_id, admin_text(), reply_markup=admin_keyboard())
        except Exception:
            pass
        try:
            sweep_entry_hold()
            advance_turn()
        except Exception as e:
            log("advance setelah buka gagal: %s" % e)
    elif data == "send_vote":
        if chat_id != ADMIN_CHAT_ID:
            send_message(chat_id, "⛔ Akses ditolak.")
            return
        start_vote(chat_id)
        try:
            edit_message(chat_id, msg_id, admin_text(), reply_markup=admin_keyboard())
        except Exception:
            pass
    elif data.startswith("vote:"):
        handle_vote_button(chat_id, data.split(":", 1)[1], msg_id)
    elif data == "cancel_unpaid":
        if chat_id != ADMIN_CHAT_ID:
            send_message(chat_id, "⛔ Akses ditolak.")
            return
        unpaid = unpaid_holding_orders()
        if not unpaid:
            send_message(chat_id, "Tidak ada order menunggu bayar.")
            return
        unpaid.sort(key=lambda o: int(o.get("created_at") or 0))
        admin_cancel_order(unpaid[0].get("order_id"), chat_id)
        try:
            edit_message(chat_id, msg_id, admin_text(), reply_markup=admin_keyboard())
        except Exception:
            pass
    elif data.startswith("qty:"):
        try:
            qty = int(data.split(":", 1)[1])
        except Exception:
            qty = 10
        if qty not in QUANTITY_CHOICES:
            qty = 10
        ask_referral(chat_id, qty)
    elif data.startswith("feedback:"):
        handle_feedback_button(chat_id, data.split(":", 1)[1])
    elif ":" in data:
        parts = data.split(":")
        action = parts[0]
        if action == "prog" and len(parts) == 3:
            if chat_id != ADMIN_CHAT_ID:
                send_message(chat_id, "⛔ Akses ditolak.")
                return
            admin_action("prog", parts[1], chat_id, step_arg=parts[2])
            try:
                edit_message(chat_id, msg_id, admin_text(), reply_markup=admin_keyboard())
            except Exception:
                pass
            return
        oid = parts[1] if len(parts) > 1 else ""
        if action in ("mulai", "done", "refund"):
            if chat_id != ADMIN_CHAT_ID:
                send_message(chat_id, "⛔ Akses ditolak.")
                return
            admin_action(action, oid, chat_id)
            try:
                edit_message(chat_id, msg_id, admin_text(), reply_markup=admin_keyboard())
            except Exception:
                pass

def handle_broadcast(chat_id, text):
    """Perintah /broadcast <teks> (admin saja). Kirim teks ke SEMUA
    pengguna yang pernah /start (seen_users.json) + pembeli dari
    orders.json + penunggu antrean + penunggu jeda + pemegang entry.
    Duplikat dihitung sekali, admin tidak ikut. Kirim gagal ke satu
    orang dilewati dan dihitung gagal. Balas ringkasan hitungan ke admin."""
    if chat_id != ADMIN_CHAT_ID:
        send_message(chat_id, "⛔ Akses ditolak.")
        return
    body = (text or "").strip()
    if not body:
        send_message(chat_id, "Cara pakai: /broadcast <teks>")
        return
    targets = set()
    for cid in load_seen_users():
        try:
            targets.add(int(cid))
        except Exception:
            pass
    for o in load_orders():
        if isinstance(o, dict) and o.get("buyer_chat_id"):
            try:
                targets.add(int(o["buyer_chat_id"]))
            except Exception:
                pass
    for w in load_queue_waiters():
        if isinstance(w, dict) and w.get("chat_id"):
            targets.add(int(w["chat_id"]))
    for cid in load_pause_waiters():
        try:
            targets.add(int(cid))
        except Exception:
            pass
    entry = load_entry_hold()
    if entry and entry.get("chat_id"):
        try:
            targets.add(int(entry["chat_id"]))
        except Exception:
            pass
    targets.discard(int(ADMIN_CHAT_ID))
    ok = 0
    fail = 0
    for cid in sorted(targets):
        try:
            res = send_message(cid, body)
            if isinstance(res, dict) and res.get("ok"):
                ok += 1
            else:
                fail += 1
        except Exception:
            fail += 1
    send_message(chat_id, "Broadcast terkirim ke %d orang, %d gagal." % (ok, fail))
    log("broadcast admin ke %d orang (%d gagal)" % (ok, fail))

def handle_message(msg):
    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    user_id = (msg.get("from") or {}).get("id") or chat_id
    frm = msg.get("from") or {}
    text = (msg.get("text") or "").strip()
    if chat_id is None:
        return
    notify_new_user(chat_id, frm.get("username"), frm.get("first_name"))
    if text.startswith("/start"):
        users = load_users()
        users.pop(str(chat_id), None)
        save_users(users)
        handle_start(chat_id)
        return
    if text.startswith("/info"):
        handle_info(chat_id)
        return
    if text.startswith("/admin"):
        handle_admin(chat_id)
        return
    if text.startswith("/voting"):
        try:
            _low, _high = parse_vote_args(text[len("/voting"):])
        except Exception:
            send_message(chat_id, "Cara pakai: /voting [angka bawah] [angka atas]\nContoh: /voting 4.0 6.2\nTanpa angka, pakai angka terakhir.")
            return
        start_vote(chat_id, _low, _high)
        return
    if text == "/broadcast" or text.startswith("/broadcast "):
        handle_broadcast(chat_id, text[len("/broadcast"):])
        return
    if text.startswith("/batal") or text.startswith("/cancel"):
        send_message(chat_id, cancel_buyer_order(chat_id), reply_markup=start_keyboard())
        return
    users = load_users()
    if (users.get(str(chat_id)) or {}).get("awaiting_code"):
        handle_referral_code(chat_id, user_id, text, frm.get("username"), frm.get("first_name"))
        return
    if (users.get(str(chat_id)) or {}).get("awaiting_feedback"):
        handle_feedback_text(chat_id, user_id, text)
        return
    if text.strip().upper().startswith("TRTN"):
        pos = queue_waiter_position(chat_id)
        if pos > 0:
            send_message(chat_id,
                         "⏳ Kamu masih di antrean #%d. Nanti begitu kunci terbuka bot kabari, siapa cepat dia dapat — baru kirim kode itu ya." % pos,
                         reply_markup=start_keyboard())
        else:
            send_message(chat_id,
                         "Kamu mengirim kode referral, tapi belum mulai order. Tekan 🛒 Order, pilih jumlah, lalu kirim kode itu lagi ya.",
                         reply_markup=start_keyboard())
        return
    send_message(chat_id, "Tekan /start untuk menu utama.", reply_markup=start_keyboard())

def handle_update(update):
    if "callback_query" in update:
        handle_callback(update["callback_query"])
    elif "message" in update:
        handle_message(update["message"])

def process_updates_result(res):
    """Balik False kalau polling harus berhenti (409 bentrok)."""
    if isinstance(res, dict) and res.get("error_code") == 409:
        if not _409_NOTIFIED[0]:
            _409_NOTIFIED[0] = True
            try:
                send_message(ADMIN_CHAT_ID, "⚠️ Bot TopNod: getUpdates 409 — ada bot lain dengan token yang sama. Bot berhenti, systemd akan restart.")
            except Exception:
                pass
        log("getUpdates 409, berhenti polling")
        return False
    return True

def _acquire_single_instance():
    try:
        f = open(PID_FILE, "w")
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        f.write(str(os.getpid()))
        f.flush()
        _acquire_single_instance._f = f
        return True
    except Exception:
        return False

def main():
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if len(sys.argv) > 1 and sys.argv[1] == "--test-config":
        print("BOT_TOKEN: %s" % ("ADA" if BOT_TOKEN else "KOSONG"))
        print("KARUHUN_API_KEY: %s" % ("ADA" if KARUHUN_API_KEY else "KOSONG"))
        print("KARUHUN_PROVIDER: %s" % KARUHUN_PROVIDER)
        print("ADMIN_CHAT_ID: %s" % ADMIN_CHAT_ID)
        return 0
    if not BOT_TOKEN:
        print("BOT_TOKEN belum diisi di .env.")
        return 2
    if not KARUHUN_API_KEY:
        print("KARUHUN_API_KEY belum diisi di .env.")
        return 2
    if not _acquire_single_instance():
        print("Bot sudah jalan (file %s terkunci)." % PID_FILE)
        return 2
    res = tg_call("setMyCommands", {"commands": [
        {"command": "start", "description": "Menu utama dan order TopNod"},
        {"command": "info", "description": "Tentang layanan & informasi"},
        {"command": "admin", "description": "Panel admin"},
        {"command": "broadcast", "description": "Kirim pengumuman ke semua pengguna (admin)"},
            {"command": "voting", "description": "Kirim voting buka layanan ke semua pengguna (admin)"},
    ]})
    if res.get("ok"):
        res2 = tg_call("setMyCommands", {"commands": [
            {"command": "start", "description": "Menu utama dan order TopNod"},
            {"command": "info", "description": "Tentang layanan & informasi"},
            {"command": "admin", "description": "Panel admin"},
            {"command": "broadcast", "description": "Kirim pengumuman ke semua pengguna (admin)"},
            {"command": "voting", "description": "Kirim voting buka layanan ke semua pengguna (admin)"},
        ], "scope": {"type": "all_private_chats"}})
        if res2.get("ok"):
            tg_call("setChatMenuButton", {"menu_button": {"type": "commands"}})
            log("setMyCommands OK: /start, /info, /admin")
        else:
            log("setMyCommands default OK, all_private_chats gagal: %s" % res2.get("description"))
    else:
        log("FAIL setMyCommands: %s" % res.get("description"))
    log("topnod-bot mulai, admin=%s, karuhun provider=%s" % (ADMIN_CHAT_ID, KARUHUN_PROVIDER))
    threading.Thread(target=_heartbeat_loop, daemon=True, name="heartbeat").start()
    last_reconcile = 0
    while True:
        try:
            write_heartbeat()
            res = tg_call("getUpdates", {"offset": get_offset(), "timeout": POLL_TIMEOUT}, timeout=POLL_TIMEOUT + 10)
            if isinstance(res, dict) and res.get("ok"):
                _GETUPDATES_LAST_OK[0] = int(time.time())
                for upd in res.get("result") or []:
                    try:
                        handle_update(upd)
                    except Exception as e:
                        log("handle_update gagal: %s" % e)
                    try:
                        set_offset(int(upd.get("update_id") or 0) + 1)
                    except Exception:
                        pass
            else:
                if not process_updates_result(res):
                    return 3
                log("getUpdates gagal: %s" % (res or {}).get("description"))
                time.sleep(5)
            karuhun_poll_once()
            try:
                sweep_entry_hold()
            except Exception as e:
                log("sweep entry gagal: %s" % e)
            try:
                advance_turn()
            except Exception as e:
                log("advance_turn gagal: %s" % e)
            now = int(time.time())
            if now - last_reconcile >= RECONCILE_INTERVAL:
                last_reconcile = now
                try:
                    karuhun_reconcile_once()
                except Exception as e:
                    log("reconcile gagal: %s" % e)
            write_heartbeat()
        except Exception as e:
            log("loop utama error: %s" % e)
            time.sleep(5)

if __name__ == "__main__":
    sys.exit(main())
