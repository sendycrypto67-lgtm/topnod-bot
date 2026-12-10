#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tes mock-only untuk topnod_bot.py. Tidak pernah memanggil
Telegram/Karuhun asli. Jalankan: python3 run_tests.py"""
import os
import sys
import tempfile
import time

TMP = tempfile.mkdtemp(prefix="topnod_test_")
os.environ["TOPNOD_DATA_DIR"] = TMP
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import topnod_bot as b  # noqa: E402

SENT = []          # (chat_id, text)
KB = []            # (chat_id, reply_markup) untuk sendMessage
PHOTOS = []        # (chat_id, path)
CREATE_BODIES = []  # body POST /v1/transaction
CHECK_MODE = {"mode": "unpaid"}  # paid | unpaid | unknown | error
CREATE_MODE = {"mode": "ok"}     # ok | fail

def fake_tg_call(method, params=None, timeout=30):
    if method == "sendMessage":
        SENT.append((params.get("chat_id"), params.get("text", "")))
        KB.append((params.get("chat_id"), params.get("reply_markup")))
        return {"ok": True, "result": {"message_id": 1}}
    if method in ("answerCallbackQuery", "editMessageText", "setMyCommands", "setChatMenuButton"):
        return {"ok": True, "result": True}
    return {"ok": True, "result": []}

def fake_send_photo(chat_id, path, caption=None, reply_markup=None):
    PHOTOS.append((chat_id, path))
    SENT.append((chat_id, caption or ""))
    return {"ok": True, "result": {"message_id": 2}}

def fake_karuhun_request(method, path, body=None, timeout=30, extra_headers=None):
    if path == "/v1/transaction":
        CREATE_BODIES.append(dict(body or {}))
        if CREATE_MODE["mode"] == "fail":
            return {"ok": False, "error": "karuhun HTTP 500: {}"}
        amt = (body or {}).get("amount") or 10000
        return {"ok": True, "json": {"QrString": "000201010212FAKEQR",
                                     "token": "tok-123",
                                     "amount": amt + 9}}
    if path == "/v1/payment/check":
        mode = CHECK_MODE["mode"]
        if mode == "paid":
            return {"ok": True, "json": {"status": "paid", "transactionId": "tx-1"}}
        if mode == "unpaid":
            return {"ok": True, "json": {"status": "pending"}}
        if mode == "unknown":
            return {"ok": True, "json": {"status": "weird-status-xyz"}}
        return {"ok": False, "error": "timeout"}
    return {"ok": False, "error": "path tidak dikenal"}

b.tg_call = fake_tg_call
b.send_photo = fake_send_photo
b.karuhun_request = fake_karuhun_request

PASS = 0
FAIL = 0
FAILURES = []

def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS %s" % name)
    else:
        FAIL += 1
        FAILURES.append(name)
        print("FAIL %s %s" % (name, detail))

def reset_data():
    for f in ("orders.json", "orders.json.bak", "users.json", "users.json.bak",
              "seen_users.json", "seen_users.json.bak",
              "feedbacks.json", "feedbacks.json.bak",
              "paused.json", "paused.json.bak",
              "pause_waiters.json", "pause_waiters.json.bak",
              "queue_waiters.json", "queue_waiters.json.bak",
              "entry_hold.json", "entry_hold.json.bak",
              "vote.json", "vote.json.bak"):
        try:
            os.remove(os.path.join(TMP, f))
        except FileNotFoundError:
            pass
    SENT.clear()
    KB.clear()
    PHOTOS.clear()
    CREATE_BODIES.clear()
    CHECK_MODE["mode"] = "unpaid"
    CREATE_MODE["mode"] = "ok"

def buyer_texts(chat_id):
    return [t for (c, t) in SENT if c == chat_id]

def kb_callbacks(chat_id):
    out = []
    for (c, kb) in KB:
        if c == chat_id and kb:
            for row in kb.get("inline_keyboard", []):
                for btn in row:
                    out.append(btn.get("callback_data"))
    return out

def buyer_order_flow(chat_id, code, qty=10, username=None, first_name=None):
    """Simulasi alur lengkap pembeli: tap Order -> pilih qty -> kirim kode."""
    b.ask_quantity(chat_id)
    b.handle_callback({"id": "cb-%s" % chat_id, "data": "qty:%d" % qty,
                       "message": {"chat": {"id": chat_id}, "message_id": 1}})
    b.handle_referral_code(chat_id, chat_id, code, username, first_name)

# 1-3 gateway_payment_state
check("gw paid status", b.gateway_payment_state({"status": "paid"})[0] == "paid")
check("gw paid nested", b.gateway_payment_state({"data": {"transaction": {"status": "completed", "transactionId": "x"}}}) == ("paid", "x"))
check("gw paid flag", b.gateway_payment_state({"paid": True})[0] == "paid")
check("gw unpaid", b.gateway_payment_state({"status": "pending"})[0] == "unpaid")
check("gw unpaid expired", b.gateway_payment_state({"status": "expired"})[0] == "unpaid")
check("gw unknown kosong", b.gateway_payment_state({})[0] == "unknown")
check("gw unknown status", b.gateway_payment_state({"status": "aneh"})[0] == "unknown")
check("gw unknown bukan dict", b.gateway_payment_state(None)[0] == "unknown")

# 4 karuhun_tx_fields
qr, tok = b.karuhun_tx_fields({"QrString": "QR1", "token": "T1"})
check("tx fields atas", qr == "QR1" and tok == "T1")
qr, tok = b.karuhun_tx_fields({"data": {"qrString": "QR2", "transactionId": "T2"}})
check("tx fields data", qr == "QR2" and tok == "T2")
check("tx fields kosong", b.karuhun_tx_fields({}) == (None, None))

# 5 slot 5/hari
reset_data()
made = []
for i in range(5):
    o, err = b.create_order(100 + i, 100 + i, "TRTN-KODE%d" % i)
    made.append(o)
    check("slot buat %d" % i, err is None, str(err))
check("slot habis", b.slots_remaining() == 0)
o6, err6 = b.create_order(999, 999, "TRTN-KODE6")
check("slot ke-6 ditolak", o6 is None and err6 and "habis" in err6, str(err6))

# 6 duplikat kode referral
reset_data()
o, err = b.create_order(111, 111, "TRTN-ABC123")
check("buat pertama ok", err is None, str(err))
o2, err2 = b.create_order(222, 222, " trtn-abc123 ")
check("duplikat kode ditolak", o2 is None and err2 and "sudah dipakai" in err2, str(err2))
check("slot tidak termakan duplikat", b.slots_remaining() == 4)

# 7 antrean baru: U1 order -> QRIS; U2 tap Order -> penunggu, bukan order
reset_data()
buyer_order_flow(201, "TRTN-REFA")
orders = b.load_orders()
check("order1 dibuat", len(orders) == 1)
check("order1 awaiting_karuhun", orders[0].get("status") == "awaiting_karuhun", str(orders[0].get("status")))
check("order1 token", orders[0].get("karuhun_token") == "tok-123")
check("order1 nominal 10009", orders[0].get("karuhun_amount") == 10009, str(orders[0].get("karuhun_amount")))
check("order1 TTL 900", orders[0].get("karuhun_expired_at") - orders[0].get("karuhun_created_at") == 900)
check("order1 teks silakan bayar", any("Silakan bayar" in t for t in buyer_texts(201)), str(buyer_texts(201)))
check("qr tidak dikirim sbg teks", not any("FAKEQR" in t for (_, t) in SENT))
SENT.clear()
b.ask_quantity(202)
check("U2 jadi penunggu #1", b.queue_waiter_position(202) == 1, str(b.load_queue_waiters()))
check("U2 dikabari antrean #1", any("antrean #1" in t for t in buyer_texts(202)), str(buyer_texts(202)))
check("U2 tidak lanjut pilih jumlah", not any("Pilih jumlah" in t for t in buyer_texts(202)), str(buyer_texts(202)))
check("U2 tidak buat order", len(b.load_orders()) == 1)
check("slot tidak berkurang U2", b.slots_remaining() == 4)
SENT.clear()
b.ask_quantity(202)
check("U2 tap lagi posisi sama", b.queue_waiter_position(202) == 1 and len(b.load_queue_waiters()) == 1)
check("U2 tap lagi pengingat posisi", any("antrean #1" in t for t in buyer_texts(202)))
SENT.clear()
b.handle_referral_code(202, 202, "TRTN-REFB")
check("U2 kirim kode langsung diingatkan posisi", any("antrean #1" in t for t in buyer_texts(202)), str(buyer_texts(202)))
check("U2 kirim kode tidak buat order", len(b.load_orders()) == 1)

# 8 bayar terdeteksi -> working; U2 tetap penunggu
CHECK_MODE["mode"] = "paid"
b.karuhun_poll_once()
orders = b.load_orders()
check("order1 working setelah bayar", orders[0].get("status") == "working", str(orders[0].get("status")))
check("order1 txid tersimpan", orders[0].get("karuhun_transaction_id") == "tx-1")
check("buyer dikabari bayar", any("Pembayaran order" in t and "terdeteksi" in t for t in buyer_texts(201)))
check("admin dikabari bayar", any("Pembayaran masuk!" in t for t in buyer_texts(b.ADMIN_CHAT_ID)))
check("U2 tetap penunggu", b.queue_waiter_position(202) == 1)

# 9 admin: mulai -> prog 5 -> done, lalu semua penunggu dikabari kunci terbuka (FCFS)
b.admin_action("mulai", orders[0]["order_id"], b.ADMIN_CHAT_ID)
o = b.find_order(b.load_orders(), orders[0]["order_id"])
check("mulai set started", o.get("started") is True)
check("buyer dikabari mulai", any("Pengerjaan order" in t and "dimulai" in t for t in buyer_texts(201)))
b.admin_action("prog", orders[0]["order_id"], b.ADMIN_CHAT_ID, step_arg=5)
o = b.find_order(b.load_orders(), orders[0]["order_id"])
check("prog5 = 5", o.get("progress") == 5)
check("buyer dikabari 5/10", any("5/10" in t for t in buyer_texts(201)))
SENT.clear()
b.admin_action("done", orders[0]["order_id"], b.ADMIN_CHAT_ID)
orders = b.load_orders()
o1 = b.find_order(orders, "TN-" + b.wib_today().replace("-", "") + "-001")
check("done status", o1.get("status") == "done" and o1.get("progress") == 10, str(o1))
check("buyer dikabari 10/10", any("10/10" in t for t in buyer_texts(201)))
check("tidak ada entry otomatis untuk U2", b.load_entry_hold() is None, str(b.load_entry_hold()))
check("U2 dikabari kunci terbuka", any("Kunci sudah terbuka" in t and "Siapa cepat dia dapat" in t for t in buyer_texts(202)), str(buyer_texts(202)))
check("U2 keluar dari daftar penunggu", b.load_queue_waiters() == [])
check("admin dikabari kunci terbuka", any("Kunci terbuka" in t and "Sisa penunggu: 0" in t for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
SENT.clear()
b.ask_quantity(202)
check("U2 tap Order duluan pegang entry", b.load_entry_hold() is not None and b.load_entry_hold().get("chat_id") == 202, str(b.load_entry_hold()))
check("U2 tap Order tampil pilih jumlah", any("Pilih jumlah" in t for t in buyer_texts(202)), str(buyer_texts(202)))
b.handle_callback({"id": "cb-202", "data": "qty:10", "message": {"chat": {"id": 202}, "message_id": 1}})
b.handle_referral_code(202, 202, "TRTN-REFB")
orders = b.load_orders()
o2 = orders[1]
check("order2 dibuat setelah kabar kunci terbuka", len(orders) == 2 and o2.get("referral_code") == "TRTN-REFB", str(orders))
check("order2 awaiting_karuhun", o2.get("status") == "awaiting_karuhun", str(o2.get("status")))
check("order2 dikabari silakan bayar", any("Silakan bayar" in t for t in buyer_texts(202)))
check("entry lepas setelah order", b.load_entry_hold() is None)

# 10 kedaluwarsa: order2 tidak bayar -> expired, U3 dikabari kunci terbuka (FCFS)
b.ask_quantity(203)
check("U3 penunggu #1", b.queue_waiter_position(203) == 1)
o2 = b.find_order(b.load_orders(), o2["order_id"])
o2["karuhun_expired_at"] = int(time.time()) - 400  # lewat TTL+grace
b.save_one_order(o2)
CHECK_MODE["mode"] = "unpaid"
SENT.clear()
b.karuhun_poll_once()
orders = b.load_orders()
o2 = b.find_order(orders, o2["order_id"])
check("order2 expired", o2.get("status") == "expired_karuhun", str(o2.get("status")))
check("buyer dikabari expired", any("kedaluwarsa" in t for t in buyer_texts(202)))
check("tidak ada entry otomatis untuk U3", b.load_entry_hold() is None, str(b.load_entry_hold()))
check("U3 dikabari kunci terbuka", any("Kunci sudah terbuka" in t and "Siapa cepat dia dapat" in t for t in buyer_texts(203)))
check("daftar penunggu kosong setelah kabar", b.load_queue_waiters() == [])
check("slot bebas setelah expired", b.slots_remaining() == 4)
b.ask_quantity(203)
b.handle_callback({"id": "cb-203", "data": "qty:10", "message": {"chat": {"id": 203}, "message_id": 1}})
b.handle_referral_code(203, 203, "TRTN-REFC")
orders = b.load_orders()
o3 = orders[2]
check("order3 dibuat setelah giliran", o3.get("referral_code") == "TRTN-REFC" and o3.get("status") == "awaiting_karuhun", str(o3))

# 11 unknown tidak kedaluwarsa
o3["karuhun_expired_at"] = int(time.time()) - 400
b.save_one_order(o3)
CHECK_MODE["mode"] = "unknown"
b.karuhun_poll_once()
o3 = b.find_order(b.load_orders(), o3["order_id"])
check("unknown tidak expired", o3.get("status") == "awaiting_karuhun", str(o3.get("status")))
CHECK_MODE["mode"] = "error"
b.karuhun_poll_once()
o3 = b.find_order(b.load_orders(), o3["order_id"])
check("error cek tidak expired", o3.get("status") == "awaiting_karuhun", str(o3.get("status")))

# 12 refund admin: order3 bayar dulu lalu refund, pembeli tidak punya tombol refund
CHECK_MODE["mode"] = "paid"
b.karuhun_poll_once()
o3 = b.find_order(b.load_orders(), o3["order_id"])
check("order3 working", o3.get("status") == "working")
check("admin panel ada Refund", any(
    "Refund" in btn.get("text", "") for row in b.admin_keyboard()["inline_keyboard"] for btn in row))
SENT.clear()
b.admin_action("refund", o3["order_id"], b.ADMIN_CHAT_ID)
o3 = b.find_order(b.load_orders(), o3["order_id"])
check("refund status", o3.get("status") == "refunded")
check("buyer refund tanpa kata refund fitur", any("dibatalkan dan dana dikembalikan admin" in t for t in buyer_texts(203)), str(buyer_texts(203)))
check("buyer start tanpa Refund", "Refund" not in b.start_text() and "refund" not in b.start_text().lower())

# 13 409 berhenti
check("409 stop", b.process_updates_result({"ok": False, "error_code": 409, "description": "Conflict"}) is False)
check("bukan 409 lanjut", b.process_updates_result({"ok": True, "result": []}) is True)
check("409 kabari admin sekali", any("409" in t for t in buyer_texts(b.ADMIN_CHAT_ID)))

# 14 simpan atomik + pulih dari .bak
reset_data()
b.save_orders([{"order_id": "X1", "status": "queued"}])
check("save/load", b.load_orders() == [{"order_id": "X1", "status": "queued"}])
with open(os.path.join(TMP, "orders.json"), "w", encoding="utf-8") as f:
    f.write("{rusak")
check("pulih dari bak", b.load_orders() == [{"order_id": "X1", "status": "queued"}])

# 15 konstanta + teks
check("harga per reff 1000", b.PRICE_PER_REF == 1000)
check("pilihan jumlah 10/30", b.QUANTITY_CHOICES == (10, 30))
check("slot 5", b.DAILY_SLOTS == 5)
check("start ada harga+slot+estimasi", "Rp10.000" in b.start_text() and "Rp30.000" in b.start_text() and "1-2 jam" in b.start_text() and "5" in b.start_text())
check("start ada tombol Order", any(btn.get("text") == "🛒 Order" for row in b.start_keyboard()["inline_keyboard"] for btn in row))
check("admin bukan admin ditolak", (lambda: (SENT.clear(), b.handle_admin(12345), any("Akses ditolak" in t for t in buyer_texts(12345))))()[2])
check("info ada antrean", "antrean" in b.info_text().lower())
check("qr image tanpa segno aman", b.karuhun_qr_image_local("", "T1") is None)

# 16 pilihan jumlah 10/30 + nominal QRIS
reset_data()
o10, err = b.create_order(401, 401, "TRTN-Q10", 10)
check("order 10 harga 10000", err is None and o10.get("price") == 10000 and o10.get("quantity") == 10, str(err))
o_bad, err_bad = b.create_order(403, 403, "TRTN-Q20", 20)
check("jumlah 20 ditolak", o_bad is None and err_bad and "10 atau 30" in err_bad, str(err_bad))
# QRIS order pertama (10) nominal 10000, lalu order 30 nominal 30000
b.advance_queue()
check("QRIS 10 nominal 10000", CREATE_BODIES and CREATE_BODIES[-1].get("amount") == 10000, str(CREATE_BODIES))
check("QRIS provider shopee", CREATE_BODIES and CREATE_BODIES[-1].get("provider") == "shopee:shopee-1")
orders = b.load_orders()
o10["status"] = "done"
b.save_one_order(o10)
o30, err = b.create_order(402, 402, "TRTN-Q30", 30)
check("order 30 harga 30000", err is None and o30.get("price") == 30000 and o30.get("quantity") == 30, str(err))
b.advance_queue()
check("QRIS 30 nominal 30000", CREATE_BODIES and CREATE_BODIES[-1].get("amount") == 30000, str(CREATE_BODIES))

# 17 slot tetap 5 walau campuran jumlah
reset_data()
for i, q in enumerate((10, 30, 10, 30, 30)):
    o, err = b.create_order(500 + i, 500 + i, "TRTN-MIX%d" % i, q)
    check("slot campur buat %d (%d reff)" % (i, q), err is None, str(err))
check("slot campur habis", b.slots_remaining() == 0)
o6, err6 = b.create_order(599, 599, "TRTN-MIX6", 30)
check("slot campur ke-6 ditolak", o6 is None and err6 and "habis" in err6)

# 18 progres order 30: 5/30 .. 25/30, selesai 30/30
reset_data()
b.handle_referral_code(601, 601, "TRTN-P30")
# pilih qty 30 lewat callback dulu? handle_referral_code default 10; buat 30 langsung:
reset_data()
o30, _ = b.create_order(601, 601, "TRTN-P30", 30)
o30["status"] = "working"
b.save_one_order(o30)
for step in (5, 10, 15, 20, 25):
    b.admin_action("prog", o30["order_id"], b.ADMIN_CHAT_ID, step_arg=step)
    o = b.find_order(b.load_orders(), o30["order_id"])
    check("prog 30 step %d" % step, o.get("progress") == step, str(o.get("progress")))
    check("buyer dikabari %d/30" % step, any("%d/30" % step in t for t in buyer_texts(601)))
b.admin_action("done", o30["order_id"], b.ADMIN_CHAT_ID)
o = b.find_order(b.load_orders(), o30["order_id"])
check("done 30/30", o.get("status") == "done" and o.get("progress") == 30, str(o))
check("buyer dikabari 30/30", any("30/30" in t for t in buyer_texts(601)))
# tombol admin progres menyesuaikan total
kb = b.admin_keyboard()
check("admin ada tombol jeda", any("Jeda layanan" in btn.get("text", "") for row in kb["inline_keyboard"] for btn in row))
reset_data()
o30, _ = b.create_order(602, 602, "TRTN-P30B", 30)
o30["status"] = "working"
b.save_one_order(o30)
kb = b.admin_keyboard()
texts = [btn.get("text", "") for row in kb["inline_keyboard"] for btn in row]
check("admin tombol 5/30", any("5/30" in t for t in texts), str(texts))
check("admin tombol 25/30", any("25/30" in t for t in texts), str(texts))
check("admin tombol selesai 30/30", any("30/30" in t for t in texts), str(texts))
check("admin tombol 10/10 tidak ada utk 30", not any("10/10" in t for t in texts), str(texts))

# 19 alur pilih jumlah lewat callback qty:30
reset_data()
b.ask_quantity(701)
b.handle_callback({"id": "cb1", "data": "qty:30",
                   "message": {"chat": {"id": 701}, "message_id": 1}})
check("qty:30 minta kode 30 reff", any("30 reff" in t for t in buyer_texts(701)), str(buyer_texts(701)))
b.handle_referral_code(701, 701, "TRTN-CB30")
o = b.load_orders()[0]
check("callback order 30", o.get("quantity") == 30 and o.get("price") == 30000, str(o))

# 20 fitur jeda
reset_data()
check("awal tidak jeda", b.is_paused() is False)
check("start tanpa jeda", "JEDA" not in b.start_text())
b.handle_callback({"id": "cb2", "data": "pause",
                   "message": {"chat": {"id": b.ADMIN_CHAT_ID}, "message_id": 2}})
check("pause via admin", b.is_paused() is True)
check("jeda tersimpan di file", os.path.exists(os.path.join(TMP, "paused.json")))
check("start tampil jeda", "JEDA" in b.start_text() or "jeda" in b.start_text())
check("admin tampil JEDA", "JEDA" in b.admin_text())
o, err = b.create_order(801, 801, "TRTN-JEDA1", 10)
check("order baru ditolak saat jeda", o is None and err and "jeda" in err.lower(), str(err))
# order yang sudah ada tetap tersimpan, antrean tidak maju saat jeda
b.set_paused(False)
o1, _ = b.create_order(801, 801, "TRTN-JEDA1", 10)
b.set_paused(True)
o2, err2 = b.create_order(802, 802, "TRTN-JEDA2", 30)
check("order kedua ditolak saat jeda", o2 is None, str(err2))
# buat order kedua manual (simulasi order masuk sebelum jeda) lalu cek advance tertahan
orders = b.load_orders()
o1["status"] = "queued"
orders.append({"order_id": "TN-TEST-2", "buyer_chat_id": 802, "buyer_id": 802,
               "referral_code": "TRTN-JEDA2", "quantity": 30, "price": 30000,
               "status": "queued", "progress": 0, "started": False,
               "created_at": int(time.time()) + 1, "karuhun_regen_count": 0})
b.save_orders(orders)
check("advance tertahan saat jeda", b.advance_queue() is None)
orders = b.load_orders()
check("order tetap queued saat jeda", orders[0].get("status") == "queued" and orders[1].get("status") == "queued")
# poll juga tertahan: QRIS kedaluwarsa tidak diproses saat jeda
orders[0]["status"] = "awaiting_karuhun"
orders[0]["karuhun_token"] = "tok-1"
orders[0]["karuhun_expired_at"] = int(time.time()) - 1000
b.save_orders(orders)
CHECK_MODE["mode"] = "unpaid"
b.karuhun_poll_once()
o = b.find_order(b.load_orders(), orders[0]["order_id"])
check("poll tertahan saat jeda", o.get("status") == "awaiting_karuhun", str(o.get("status")))
# buka lagi: antrean lanjut, QRIS terbit, poll jalan
b.handle_callback({"id": "cb3", "data": "unpause",
                   "message": {"chat": {"id": b.ADMIN_CHAT_ID}, "message_id": 3}})
check("unpause via admin", b.is_paused() is False)
b.karuhun_poll_once()
o = b.find_order(b.load_orders(), orders[0]["order_id"])
check("poll jalan setelah buka (expired)", o.get("status") == "expired_karuhun", str(o.get("status")))
o2 = b.find_order(b.load_orders(), "TN-TEST-2")
check("antrean lanjut setelah buka", o2.get("status") == "awaiting_karuhun", str(o2.get("status")))
check("QRIS 30 nominal 30000", CREATE_BODIES and CREATE_BODIES[-1].get("amount") == 30000, str(CREATE_BODIES))
# toggle jeda hanya admin
SENT.clear()
b.handle_callback({"id": "cb4", "data": "pause",
                   "message": {"chat": {"id": 999}, "message_id": 4}})
check("pause bukan admin ditolak", b.is_paused() is False and any("Akses ditolak" in t for t in buyer_texts(999)))

# 21 validasi kode referral harus diawali TRTN
reset_data()
o, err = b.create_order(901, 901, "TRTN1_EPYLE63BT", 10)
check("TRTN contoh diterima", err is None and o is not None, str(err))
o, err = b.create_order(902, 902, "trtn9_xyz123", 10)
check("trtn kecil diterima", err is None and o is not None, str(err))
o, err = b.create_order(903, 903, "ABC123", 10)
check("bukan TRTN ditolak", o is None and err and "TRTN" in err, str(err))
o, err = b.create_order(904, 904, "TRT123", 10)
check("TRT saja ditolak", o is None and err and "TRTN" in err, str(err))
o, err = b.create_order(905, 905, "XTRTN1_ABC", 10)
check("TRTN di tengah ditolak", o is None and err and "TRTN" in err, str(err))
check("slot tidak termakan kode ditolak", b.slots_remaining() == 3)
SENT.clear()
b.ask_quantity(906)
b.handle_callback({"id": "cb906", "data": "qty:10",
                   "message": {"chat": {"id": 906}, "message_id": 1}})
check("layar kirim kode ada contoh", "TRTN1_EPYLE63BT" in "".join(t for (_, t) in SENT))
SENT.clear()
b.handle_referral_code(907, 907, "SALAHKODE")
check("aljur kode salah ditolak sopan", any("TRTN" in t and "Cek lagi" in t for t in buyer_texts(907)), str(buyer_texts(907)))
check("order tidak dibuat utk kode salah", len(b.load_orders()) == 2)

# 22 kunci atomik: slot terakhir + kode ganda + race dua thread
reset_data()
for i in range(4):
    o, err = b.create_order(1000 + i, 1000 + i, "TRTN-LOCK%d" % i, 10)
    check("kunci isi slot %d" % i, err is None, str(err))
check("kunci sisa slot 1", b.slots_remaining() == 1)
o5, err5 = b.create_order(1005, 1005, "TRTN-LOCK5", 10)
check("kunci slot terakhir lolos", err5 is None and o5 is not None, str(err5))
o6, err6 = b.create_order(1006, 1006, "TRTN-LOCK6", 10)
check("kunci slot ke-6 ditolak", o6 is None and err6 and "habis" in err6, str(err6))
reset_data()
o, err = b.create_order(1010, 1010, "TRTN-DUP1", 10)
check("kunci kode pertama lolos", err is None, str(err))
o2, err2 = b.create_order(1011, 1011, "trtn-dup1", 30)
check("kunci kode sama ditolak", o2 is None and err2 and "sudah dipakai" in err2, str(err2))
# race: dua thread bersamaan saat sisa slot 1 — tepat satu yang lolos
reset_data()
for i in range(4):
    b.create_order(1020 + i, 1020 + i, "TRTN-RACE%d" % i, 10)
import threading as _th
_results = []
def _race_create(n):
    o, err = b.create_order(1030 + n, 1030 + n, "TRTN-RACEX%d" % n, 10)
    _results.append((o is not None, err))
_t1 = _th.Thread(target=_race_create, args=(1,))
_t2 = _th.Thread(target=_race_create, args=(2,))
_t1.start(); _t2.start(); _t1.join(); _t2.join()
check("race slot: tepat satu lolos", sum(1 for ok, _ in _results if ok) == 1, str(_results))
check("race slot: satu ditolak habis", sum(1 for ok, e in _results if not ok and e and "habis" in e) == 1, str(_results))
check("race slot: total tetap 5", len(b.load_orders()) == 5)
# race kode sama: dua thread kode identik — tepat satu yang lolos
reset_data()
_results.clear()
def _race_dup(n):
    o, err = b.create_order(1040 + n, 1040 + n, "TRTN-DUPX", 10)
    _results.append((o is not None, err))
_t1 = _th.Thread(target=_race_dup, args=(1,))
_t2 = _th.Thread(target=_race_dup, args=(2,))
_t1.start(); _t2.start(); _t1.join(); _t2.join()
check("race kode: tepat satu lolos", sum(1 for ok, _ in _results if ok) == 1, str(_results))
check("race kode: satu ditolak ganda", sum(1 for ok, e in _results if not ok and e and "sudah dipakai" in e) == 1, str(_results))
# advance_queue idempoten: dua panggilan berurutan hanya terbitkan satu QRIS
reset_data()
CREATE_BODIES.clear()
buyer_order_flow(1050, "TRTN-ADV1")
check("advance sekali terbit 1 QRIS", len(CREATE_BODIES) == 1, str(len(CREATE_BODIES)))
b.advance_queue()
check("advance kedua tidak terbit lagi", len(CREATE_BODIES) == 1, str(len(CREATE_BODIES)))

# 23 syarat & ketentuan di /info
_info = b.info_text()
check("info ada S&K", "Syarat & Ketentuan" in _info)
check("info maks 30 per kode", "Maksimal 30 referral per 1 kode referral" in _info)
check("info 1 kode 1 order/hari", "1 kode referral = 1 order per hari" in _info and "reset jam 12:00 siang besok" in _info)
check("info slot 5", "5 order per hari" in _info)
check("info kode TRTN", "TRTN" in _info)
check("info pilihan 10/30", "10 reff Rp10.000" in _info and "30 reff Rp30.000" in _info)
check("info antrean bayar giliran", "bayar saat gilirannya tiba" in _info)
check("info QRIS 15 menit", "QRIS berlaku 15 menit" in _info and "nominal yang tepat" in _info)
check("info estimasi bukan janji", "bukan janji pasti" in _info)
check("info progres per 5", "per 5 referral" in _info)
check("info jeda aman", "dijeda sementara" in _info and "tetap aman" in _info)
check("info tanpa data pribadi", "tidak diminta data pribadi lain" in _info)
check("info kunci 10 menit", "10 menit" in _info and "kunci" in _info.lower())
check("info kunci terbuka FCFS", "siapa cepat dia dapat" in _info.lower(), _info)
check("info batal /batal", "/batal" in _info and "/cancel" in _info)
check("info tanpa Sendy", "sendy" not in _info.lower() and "sennn" not in _info.lower())
check("info tanpa TopWin", "topwin" not in _info.lower())
check("info tanpa refund", "refund" not in _info.lower())

# 24 notifikasi ke pembeli yang mencoba order saat jeda
reset_data()
b.set_paused(True)
SENT.clear()
b.ask_quantity(1101)
check("jeda catat penunggu", b.load_pause_waiters() == [1101], str(b.load_pause_waiters()))
check("jeda pesan janji kabar buka", any("dikabari" in t and "buka lagi" in t for t in buyer_texts(1101)), str(buyer_texts(1101)))
b.ask_quantity(1101)
check("penunggu tidak ganda", b.load_pause_waiters() == [1101], str(b.load_pause_waiters()))
b.ask_quantity(1102)
check("penunggu kedua tercatat", b.load_pause_waiters() == [1101, 1102], str(b.load_pause_waiters()))
check("penunggu tersimpan di file", os.path.exists(os.path.join(TMP, "pause_waiters.json")))
b.ask_quantity(b.ADMIN_CHAT_ID)
check("admin bukan penunggu", b.ADMIN_CHAT_ID not in b.load_pause_waiters(), str(b.load_pause_waiters()))
SENT.clear()
b.handle_callback({"id": "cb5", "data": "unpause",
                   "message": {"chat": {"id": b.ADMIN_CHAT_ID}, "message_id": 5}})
check("unpause kirim kabar buka ke penunggu", any("sudah buka lagi" in t for t in buyer_texts(1101)) and any("sudah buka lagi" in t for t in buyer_texts(1102)), str(SENT))
check("daftar penunggu kosong setelah buka", b.load_pause_waiters() == [], str(b.load_pause_waiters()))
check("admin tahu jumlah dikabari", any("2 pembeli" in t for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
SENT.clear()
b.set_paused(True)
b.handle_callback({"id": "cb6", "data": "unpause",
                   "message": {"chat": {"id": b.ADMIN_CHAT_ID}, "message_id": 6}})
check("unpause tanpa penunggu diam", not any("sudah buka lagi" in t for (_, t) in SENT), str(SENT))
_all = " ".join(t for (_, t) in SENT)
check("notifikasi tanpa Sendy/TopWin/refund", "sendy" not in _all.lower() and "topwin" not in _all.lower() and "refund" not in _all.lower(), _all)
check("info janji kabar buka", "akan dikabari begitu layanan buka lagi" in b.info_text())

# 25 teks /start baru: lebih banyak emoji, slot harian diperjelas (per ORDER)
reset_data()
b.set_paused(False)
_st = b.start_text()
check("start: slot harian 5 order per hari", "5 order per hari" in _st, _st)
check("start: sisa stock 5 ✅", "Sisa stock: 5 ✅" in _st, _st)
check("start: harga 10/30 reff", "10 reff = Rp10.000" in _st and "30 reff = Rp30.000" in _st, _st)
check("start: estimasi + manual satu per satu", "1-2 jam" in _st and "Dikerjakan manual" in _st and "satu per satu" in _st and "antrean" in _st, _st)
check("start: tanpa 'bukan janji pasti'", "bukan janji pasti" not in _st, _st)
check("start: 1 order 1 kode + progres per 5", "1 order = 1 kode referral" in _st and "Progres dilaporkan per 5 reff" in _st, _st)
check("start: tanpa Sendy/TopWin/refund", "sendy" not in _st.lower() and "topwin" not in _st.lower() and "refund" not in _st.lower(), _st)
check("start: tanpa jeda saat buka", "JEDA" not in _st, _st)
o, err = b.create_order(1201, 1201, "TRTN-SLOT1", 10)
check("start: sisa stock berkurang jadi 4 ✅", o is not None and "Sisa stock: 4 ✅" in b.start_text(), b.start_text())
b.set_paused(True)
_stp = b.start_text()
check("start saat jeda: janji kabar buka lagi", "JEDA" in _stp and "dikabari begitu layanan buka lagi" in _stp, _stp)
check("start saat jeda: slot tetap tampil", "5 order per hari" in _stp and "Sisa stock:" in _stp, _stp)
b.set_paused(False)

# 26 kunci entry 10 menit
reset_data()
SENT.clear()
b.ask_quantity(1301)
ent = b.load_entry_hold()
check("entry dipegang saat tap Order", ent is not None and ent.get("chat_id") == 1301, str(ent))
check("entry window 600 detik", ent is not None and ent.get("expires_at") - ent.get("created_at") == 600, str(ent))
check("entry tersimpan di file", os.path.exists(os.path.join(TMP, "entry_hold.json")))
check("entry bisa dibaca ulang dari file", b.load_entry_hold() == ent)
exp0 = ent.get("expires_at")
SENT.clear()
b.ask_quantity(1301)
check("tap Order lagi hanya pengingat", any("masih pegang kunci" in t and "menit" in t for t in buyer_texts(1301)), str(buyer_texts(1301)))
check("tap Order lagi tidak reset timer", b.load_entry_hold().get("expires_at") == exp0)
check("tap Order lagi tanpa prompt kedua", not any("Pilih jumlah" in t for t in buyer_texts(1301)))
b.handle_callback({"id": "cb1301", "data": "qty:10", "message": {"chat": {"id": 1301}, "message_id": 1}})
b.handle_referral_code(1301, 1301, "TRTN-ENTRY1")
orders = b.load_orders()
check("kode dalam window jadi order", len(orders) == 1 and orders[0].get("status") == "awaiting_karuhun", str(orders))
check("entry lepas setelah order", b.load_entry_hold() is None)

# 27 penunggu antrean + /batal asli membebaskan slot/kode
reset_data()
buyer_order_flow(1401, "TRTN-Q1")  # U1 aktif
b.ask_quantity(1402)
check("U2 penunggu", b.queue_waiter_position(1402) == 1)
SENT.clear()
b.handle_message({"chat": {"id": 1401}, "from": {"id": 1401}, "text": "/batal"})
o1 = b.find_order(b.load_orders(), "TN-" + b.wib_today().replace("-", "") + "-001")
check("U1 /batal benar-benar cancelled", o1.get("status") == "cancelled", str(o1.get("status")))
check("slot lepas setelah batal", b.slots_remaining() == 5)
check("U1 dikabari batal", any("dibatalkan" in t for t in buyer_texts(1401)), str(buyer_texts(1401)))
check("tidak ada entry otomatis untuk U2", b.load_entry_hold() is None, str(b.load_entry_hold()))
check("U2 dikabari kunci terbuka", any("Kunci sudah terbuka" in t and "Siapa cepat dia dapat" in t for t in buyer_texts(1402)), str(buyer_texts(1402)))
check("daftar penunggu kosong setelah kabar", b.load_queue_waiters() == [])
check("admin dikabari kunci terbuka", any("Kunci terbuka" in t and "Sisa penunggu: 0" in t for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
SENT.clear()
b.ask_quantity(1402)
b.handle_callback({"id": "cb1402", "data": "qty:10", "message": {"chat": {"id": 1402}, "message_id": 1}})
b.handle_referral_code(1402, 1402, "TRTN-Q1")
orders = b.load_orders()
check("kode bebas dipakai lagi hari itu", len(orders) == 2 and orders[1].get("referral_code") == "TRTN-Q1" and orders[1].get("status") == "awaiting_karuhun", str(orders))

# 28 /cancel sama dengan /batal; /batal working ditolak; /batal sudah-bayar tidak batal
reset_data()
buyer_order_flow(1501, "TRTN-C1")
SENT.clear()
b.handle_message({"chat": {"id": 1501}, "from": {"id": 1501}, "text": "/cancel"})
o1 = b.load_orders()[0]
check("/cancel batalkan order belum bayar", o1.get("status") == "cancelled", str(o1.get("status")))
check("/cancel slot kembali", b.slots_remaining() == 5)
reset_data()
buyer_order_flow(1502, "TRTN-C2")
CHECK_MODE["mode"] = "paid"
b.karuhun_poll_once()
o = b.load_orders()[0]
check("setup working", o.get("status") == "working")
SENT.clear()
b.handle_message({"chat": {"id": 1502}, "from": {"id": 1502}, "text": "/batal"})
o = b.load_orders()[0]
check("/batal working ditolak", o.get("status") == "working" and any("tidak bisa dibatalkan" in t for t in buyer_texts(1502)), str(buyer_texts(1502)))
reset_data()
buyer_order_flow(1503, "TRTN-C3")
CHECK_MODE["mode"] = "paid"
SENT.clear()
b.handle_message({"chat": {"id": 1503}, "from": {"id": 1503}, "text": "/batal"})
o = b.load_orders()[0]
check("/batal sudah-bayar tidak batal", o.get("status") == "awaiting_karuhun" and any("sudah masuk" in t for t in buyer_texts(1503)), str(buyer_texts(1503)))
CHECK_MODE["mode"] = "unpaid"
SENT.clear()
b.handle_message({"chat": {"id": 1599}, "from": {"id": 1599}, "text": "/batal"})
check("/batal tanpa order pesan jelas", any("Tidak ada order aktif" in t for t in buyer_texts(1599)), str(buyer_texts(1599)))

# 29 entry kedaluwarsa: lepas + SEMUA penunggu dikabari kunci terbuka (FCFS); kode setelah window ditolak
reset_data()
buyer_order_flow(1601, "TRTN-E1")  # U1 aktif
b.ask_quantity(1602)  # U2 penunggu #1
b.ask_quantity(1603)  # U3 penunggu #2
CHECK_MODE["mode"] = "paid"
b.karuhun_poll_once()
o1 = b.load_orders()[0]
b.admin_action("mulai", o1["order_id"], b.ADMIN_CHAT_ID)
SENT.clear()
b.admin_action("done", o1["order_id"], b.ADMIN_CHAT_ID)
check("U2+U3 dikabari kunci terbuka setelah done",
      any("Kunci sudah terbuka" in t and "Siapa cepat dia dapat" in t for t in buyer_texts(1602))
      and any("Kunci sudah terbuka" in t and "Siapa cepat dia dapat" in t for t in buyer_texts(1603)), str(SENT))
check("tidak ada entry otomatis setelah done", b.load_entry_hold() is None, str(b.load_entry_hold()))
check("daftar penunggu kosong setelah kabar", b.load_queue_waiters() == [])
# U2 paling cepat ketuk Order -> pegang entry; U3 ketuk sesudahnya -> penunggu lagi
SENT.clear()
b.ask_quantity(1602)
check("U2 tercepat pegang entry", b.load_entry_hold() is not None and b.load_entry_hold().get("chat_id") == 1602, str(b.load_entry_hold()))
b.ask_quantity(1603)
check("U3 kalah cepat jadi penunggu lagi", b.queue_waiter_position(1603) == 1, str(b.load_queue_waiters()))
ent = b.load_entry_hold()
ent["expires_at"] = int(time.time()) - 5
b.save_entry_hold(ent)
SENT.clear()
b.sweep_entry_hold()
check("entry U2 kedaluwarsa (bukan lagi milik U2)", b.load_entry_hold() is None or b.load_entry_hold().get("chat_id") != 1602, str(b.load_entry_hold()))
check("pemegang dikabari waktu habis", any("sudah habis" in t for t in buyer_texts(1602)), str(buyer_texts(1602)))
check("U3 dikabari kunci terbuka setelah expiry", any("Kunci sudah terbuka" in t for t in buyer_texts(1603)), str(buyer_texts(1603)))
check("daftar penunggu kosong setelah expiry", b.load_queue_waiters() == [])
SENT.clear()
b.handle_referral_code(1602, 1602, "TRTN-E2")
check("kode setelah window ditolak jelas", any("belum mulai order" in t for t in buyer_texts(1602)), str(buyer_texts(1602)))
check("kode kedaluwarsa tidak buat order", len(b.load_orders()) == 1)
# entry kedaluwarsa saat sudah pilih qty
reset_data()
b.ask_quantity(1611)
b.handle_callback({"id": "cb1611", "data": "qty:10", "message": {"chat": {"id": 1611}, "message_id": 1}})
ent = b.load_entry_hold()
ent["expires_at"] = int(time.time()) - 5
b.save_entry_hold(ent)
SENT.clear()
b.handle_referral_code(1611, 1611, "TRTN-E3")
check("kode saat entry habis ditolak", any("sudah habis" in t for t in buyer_texts(1611)), str(buyer_texts(1611)))
check("entry habis tidak buat order", len(b.load_orders()) == 0)

# 30 kode tanpa alur -> panduan, bukan /start; huruf kecil diterima dalam alur
reset_data()
SENT.clear()
b.handle_message({"chat": {"id": 1701}, "from": {"id": 1701}, "text": "TRTN1_XYZABC"})
check("kode tanpa alur panduan", any("belum mulai order" in t for t in buyer_texts(1701)) and not any("Tekan /start" in t for t in buyer_texts(1701)), str(buyer_texts(1701)))
SENT.clear()
b.handle_message({"chat": {"id": 1702}, "from": {"id": 1702}, "text": "halo"})
check("teks biasa tetap /start", any("Tekan /start" in t for t in buyer_texts(1702)))
reset_data()
b.ask_quantity(1703)
b.handle_callback({"id": "cb1703", "data": "qty:10", "message": {"chat": {"id": 1703}, "message_id": 1}})
b.handle_referral_code(1703, 1703, "trtn1_kecil123")
orders = b.load_orders()
check("kode huruf kecil diterima", len(orders) == 1 and orders[0].get("referral_code") == "trtn1_kecil123", str(orders))
reset_data()
b.ask_quantity(1704)
b.handle_callback({"id": "cb1704", "data": "qty:10", "message": {"chat": {"id": 1704}, "message_id": 1}})
SENT.clear()
b.handle_referral_code(1704, 1704, "SALAHKODE")
check("kode salah ditolak sopan", any("TRTN" in t for t in buyer_texts(1704)))
check("entry tetap setelah kode ditolak", b.load_entry_hold() is not None and b.load_entry_hold().get("chat_id") == 1704)
check("state tetap setelah kode ditolak", (b.load_users().get("1704") or {}).get("awaiting_code") is True)
b.handle_referral_code(1704, 1704, "TRTN-BENAR1")
check("kode benar setelahnya berhasil", len(b.load_orders()) == 1 and b.load_orders()[0].get("status") == "awaiting_karuhun")

# 31 panel admin: hanya order sudah bayar; baris ringkas + batal untuk belum bayar
reset_data()
buyer_order_flow(1801, "TRTN-ADM1")  # belum bayar, awaiting_karuhun
txt = b.admin_text()
check("panel tidak tampilkan order belum bayar", "TRTN-ADM1" not in txt, txt)
check("panel ada baris ringkas menunggu bayar", "menunggu bayar" in txt, txt)
kb = b.admin_keyboard()
texts = [btn.get("text", "") for row in kb["inline_keyboard"] for btn in row]
check("panel ada tombol Batalkan order", any("Batalkan order" in t for t in texts), str(texts))
check("panel belum bayar tanpa tombol Mulai", not any(t.startswith("▶️ Mulai") for t in texts), str(texts))
check("slot panel tetap hitung belum bayar", "Sisa stock: 4 ✅" in txt, txt)
CHECK_MODE["mode"] = "paid"
b.karuhun_poll_once()
txt = b.admin_text()
check("panel tampilkan order sudah bayar", "TRTN-ADM1" in txt, txt)
kb = b.admin_keyboard()
texts = [btn.get("text", "") for row in kb["inline_keyboard"] for btn in row]
check("panel ada Mulai/Progres/Selesai/Refund", any("Mulai" in t for t in texts) and any("Refund" in t for t in texts), str(texts))
check("baris ringkas hilang setelah bayar", "menunggu bayar" not in b.admin_text())
reset_data()
buyer_order_flow(1802, "TRTN-ADM2")
b.ask_quantity(1803)  # penunggu
SENT.clear()
b.handle_callback({"id": "cb-adm", "data": "cancel_unpaid",
                   "message": {"chat": {"id": b.ADMIN_CHAT_ID}, "message_id": 9}})
o = b.load_orders()[0]
check("admin batalkan belum bayar", o.get("status") == "cancelled", str(o.get("status")))
check("slot kembali setelah admin batal", b.slots_remaining() == 5)
check("pembeli dikabari admin batal", any("dibatalkan admin" in t for t in buyer_texts(1802)), str(buyer_texts(1802)))
check("admin dikabari slot kembali", any("Sisa stock: 5 ✅" in t for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
check("tidak ada entry otomatis untuk penunggu", b.load_entry_hold() is None, str(b.load_entry_hold()))
check("penunggu dikabari kunci terbuka", any("Kunci sudah terbuka" in t for t in buyer_texts(1803)), str(buyer_texts(1803)))
check("daftar penunggu kosong setelah kabar", b.load_queue_waiters() == [])
b.ask_quantity(1803)
check("penunggu tercepat pegang entry setelah admin batal", b.load_entry_hold() is not None and b.load_entry_hold().get("chat_id") == 1803, str(b.load_entry_hold()))
reset_data()
buyer_order_flow(1804, "TRTN-ADM3")
CHECK_MODE["mode"] = "paid"
b.karuhun_poll_once()
o = b.load_orders()[0]
SENT.clear()
b.admin_cancel_order(o["order_id"], b.ADMIN_CHAT_ID)
o = b.load_orders()[0]
check("admin batal working ditolak", o.get("status") == "working" and any("Refund" in t for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
reset_data()
buyer_order_flow(1805, "TRTN-ADM4")
o = b.load_orders()[0]
o["karuhun_expired_at"] = int(time.time()) - 400
b.save_one_order(o)
CHECK_MODE["mode"] = "unpaid"
b.karuhun_poll_once()
o = b.load_orders()[0]
check("expired otomatis batal", o.get("status") == "expired_karuhun", str(o.get("status")))
check("slot kembali setelah expired", b.slots_remaining() == 5)
o2, err2 = b.create_order(1806, 1806, "TRTN-ADM4", 10)
check("kode bebas setelah expired", err2 is None and o2 is not None, str(err2))

# 32 kunci terbuka = FCFS untuk semua penunggu, tanpa reservasi entry
reset_data()
buyer_order_flow(1901, "TRTN-SW1")  # U1 aktif
b.ask_quantity(1902)  # penunggu #1
b.ask_quantity(1903)  # penunggu #2
CHECK_MODE["mode"] = "paid"
b.karuhun_poll_once()
o1 = b.load_orders()[0]
b.admin_action("mulai", o1["order_id"], b.ADMIN_CHAT_ID)
SENT.clear()
b.admin_action("done", o1["order_id"], b.ADMIN_CHAT_ID)
check("kunci lepas: kedua penunggu dikabari kunci terbuka",
      any("Kunci sudah terbuka" in t and "Siapa cepat dia dapat" in t for t in buyer_texts(1902))
      and any("Kunci sudah terbuka" in t and "Siapa cepat dia dapat" in t for t in buyer_texts(1903)), str(SENT))
check("kunci lepas: daftar penunggu kosong", b.load_queue_waiters() == [])
check("kunci lepas: tidak ada yang otomatis pegang entry", b.load_entry_hold() is None, str(b.load_entry_hold()))
check("kunci lepas: admin dikabari", any("Kunci terbuka" in t and "Sisa penunggu: 0" in t for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
# balapan: U2 duluan pegang entry, U3 kalah jadi penunggu lagi
SENT.clear()
b.ask_quantity(1902)
check("balapan: U2 duluan pegang entry", b.load_entry_hold() is not None and b.load_entry_hold().get("chat_id") == 1902, str(b.load_entry_hold()))
b.ask_quantity(1903)
check("balapan: U3 kalah cepat jadi penunggu lagi", b.queue_waiter_position(1903) == 1, str(b.load_queue_waiters()))
check("balapan: U3 tidak lanjut pilih jumlah", not any("Pilih jumlah" in t for t in buyer_texts(1903)), str(buyer_texts(1903)))
# U2 selesaikan order; U2 batal -> kunci lepas lagi -> U3 dikabari kunci terbuka
b.handle_callback({"id": "cb-1902", "data": "qty:10", "message": {"chat": {"id": 1902}, "message_id": 1}})
b.handle_referral_code(1902, 1902, "TRTN-SW2")
o2 = b.load_orders()[1]
check("balapan: order U2 dibuat", o2.get("referral_code") == "TRTN-SW2" and o2.get("status") == "awaiting_karuhun", str(o2))
CHECK_MODE["mode"] = "unpaid"
SENT.clear()
b.handle_message({"chat": {"id": 1902}, "from": {"id": 1902}, "text": "/batal"})
check("balapan: U2 batal, U3 dikabari kunci terbuka", any("Kunci sudah terbuka" in t for t in buyer_texts(1903)), str(buyer_texts(1903)))
check("balapan: tidak ada entry otomatis setelah batal", b.load_entry_hold() is None, str(b.load_entry_hold()))
check("balapan: daftar penunggu kosong setelah kabar", b.load_queue_waiters() == [])
# feedback pembeli: tombol di pesan selesai -> isi teks -> diteruskan ke admin
reset_data()
buyer_order_flow(777, "TRTN-FB1", 10)
CHECK_MODE["mode"] = "paid"
b.karuhun_poll_once()
fb_oid = b.load_orders()[0]["order_id"]
check("fb setup working", b.load_orders()[0].get("status") == "working", str(b.load_orders()[0].get("status")))
SENT.clear()
KB.clear()
b.admin_action("mulai", fb_oid, b.ADMIN_CHAT_ID)
b.admin_action("done", fb_oid, b.ADMIN_CHAT_ID)
check("fb pesan selesai ke pembeli", any("Selesai!" in t for t in buyer_texts(777)), str(buyer_texts(777)))
check("fb tombol di pesan selesai", ("feedback:%s" % fb_oid) in kb_callbacks(777), str(kb_callbacks(777)))
# bukan pemilik order tidak bisa masuk mode feedback
SENT.clear()
b.handle_callback({"id": "cb-888", "data": "feedback:%s" % fb_oid, "message": {"chat": {"id": 888}, "message_id": 1}})
check("fb bukan pemilik ditolak sopan", any("hanya bisa dikirim untuk order kamu" in t for t in buyer_texts(888)), str(buyer_texts(888)))
check("fb bukan pemilik tanpa state", not (b.load_users().get("888") or {}).get("awaiting_feedback"))
# pemilik ketuk tombol -> prompt + state
SENT.clear()
b.handle_callback({"id": "cb-777", "data": "feedback:%s" % fb_oid, "message": {"chat": {"id": 777}, "message_id": 1}})
check("fb prompt minta ketik", any("Ceritakan pengalaman" in t for t in buyer_texts(777)), str(buyer_texts(777)))
check("fb state awaiting_feedback", (b.load_users().get("777") or {}).get("awaiting_feedback") == fb_oid)
# teks kosong ditolak, state tetap
SENT.clear()
b.handle_message({"chat": {"id": 777}, "from": {"id": 777}, "text": "   "})
check("fb kosong diminta ulang", any("masih kosong" in t for t in buyer_texts(777)), str(buyer_texts(777)))
check("fb kosong state tetap", (b.load_users().get("777") or {}).get("awaiting_feedback") == fb_oid)
check("fb kosong belum tersimpan", b.load_feedbacks() == [])
# teks >500 karakter ditolak, state tetap
SENT.clear()
b.handle_message({"chat": {"id": 777}, "from": {"id": 777}, "text": "x" * 501})
check("fb >500 diminta singkat", any("terlalu panjang" in t and "500" in t for t in buyer_texts(777)), str(buyer_texts(777)))
check("fb >500 state tetap", (b.load_users().get("777") or {}).get("awaiting_feedback") == fb_oid)
check("fb >500 belum tersimpan", b.load_feedbacks() == [])
# teks valid -> tersimpan, diteruskan ke admin, ucapan terima kasih, state hapus
SENT.clear()
b.handle_message({"chat": {"id": 777}, "from": {"id": 777}, "text": "Pelayanannya cepat, mantap!"})
fbs = b.load_feedbacks()
check("fb tersimpan 1", len(fbs) == 1 and fbs[0].get("order_id") == fb_oid and fbs[0].get("buyer_chat_id") == 777 and fbs[0].get("text") == "Pelayanannya cepat, mantap!", str(fbs))
check("fb diteruskan ke admin", any("Feedback baru" in t and fb_oid in t and "Pelayanannya cepat" in t for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
check("fb ucapan terima kasih", any("Terima kasih atas feedbacknya" in t for t in buyer_texts(777)), str(buyer_texts(777)))
check("fb state hapus setelah kirim", not (b.load_users().get("777") or {}).get("awaiting_feedback"))
# feedback kedua untuk order sama ditolak sopan
SENT.clear()
b.handle_callback({"id": "cb-777b", "data": "feedback:%s" % fb_oid, "message": {"chat": {"id": 777}, "message_id": 1}})
check("fb kedua ditolak sopan", any("sudah diterima" in t for t in buyer_texts(777)), str(buyer_texts(777)))
check("fb kedua tidak dobel", len(b.load_feedbacks()) == 1)
# teks bebas tanpa state tetap ke fallback default
SENT.clear()
b.handle_message({"chat": {"id": 999}, "from": {"id": 999}, "text": "halo"})
check("fb tanpa state fallback default", any("Tekan /start untuk menu utama" in t for t in buyer_texts(999)), str(buyer_texts(999)))

# Fitur A: notif pengguna baru (sekali saja, bukan admin)
reset_data()
SENT.clear()
b.handle_message({"chat": {"id": 2101}, "from": {"id": 2101, "username": "renbaru", "first_name": "Ren"}, "text": "/start"})
check("baru notif admin sekali", sum(1 for t in buyer_texts(b.ADMIN_CHAT_ID) if "Pengguna baru bot TopNod" in t) == 1, str(buyer_texts(b.ADMIN_CHAT_ID)))
check("baru format persis", any(t == "👤 Pengguna baru bot TopNod\n@renbaru\nID: 2101" for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
check("baru tercatat di seen", b.load_seen_users().get("2101", {}).get("username") == "renbaru")
SENT.clear()
b.handle_message({"chat": {"id": 2101}, "from": {"id": 2101, "username": "renbaru", "first_name": "Ren"}, "text": "/start"})
b.handle_message({"chat": {"id": 2101}, "from": {"id": 2101, "username": "renbaru", "first_name": "Ren"}, "text": "/info"})
check("baru interaksi kedua tanpa notif", not any("Pengguna baru" in t for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
check("baru seen bertahan setelah pop start", "2101" in b.load_seen_users() and b.load_users().get("2101") is None)
SENT.clear()
b.handle_message({"chat": {"id": b.ADMIN_CHAT_ID}, "from": {"id": b.ADMIN_CHAT_ID, "username": "adminsendy"}, "text": "/start"})
check("baru admin sendiri tanpa notif", not any("Pengguna baru" in t for t in buyer_texts(b.ADMIN_CHAT_ID)))
SENT.clear()
b.handle_message({"chat": {"id": 2102}, "from": {"id": 2102, "first_name": "Budi"}, "text": "/start"})
check("baru label first_name", any(t == "👤 Pengguna baru bot TopNod\nBudi\nID: 2102" for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
SENT.clear()
b.handle_message({"chat": {"id": 2103}, "from": {"id": 2103}, "text": "/start"})
check("baru label strip", any(t == "👤 Pengguna baru bot TopNod\n-\nID: 2103" for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
SENT.clear()
b.handle_callback({"id": "cb-2104", "from": {"id": 2104, "username": "tapaja"}, "data": "info",
                   "message": {"chat": {"id": 2104}, "message_id": 1}})
check("baru via tombol callback", any(t == "👤 Pengguna baru bot TopNod\n@tapaja\nID: 2104" for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))

# Fitur A: notif order baru + sudah dibayar format baru
reset_data()
SENT.clear()
buyer_order_flow(2105, "TRTN-NEW1", 30, username="pembeli1")
oid = b.load_orders()[0]["order_id"]
check("order baru notif admin format", any(t == "🎉 Order baru masuk!\n🎡 Kode referral:\nTRTN-NEW1\n🆔 %s\n📦 30 reff — Rp30.000\n👤 Pembeli: @pembeli1" % oid for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
check("order baru sekali saja", sum(1 for t in buyer_texts(b.ADMIN_CHAT_ID) if "Order baru masuk!" in t) == 1)
check("order baru tanpa teks lama", not any("🆕 Order baru" in t for (_, t) in SENT))
CHECK_MODE["mode"] = "paid"
SENT.clear()
b.karuhun_poll_once()
check("bayar notif admin format", any(t == "💰 Pembayaran masuk!\n🎡 Kode referral:\nTRTN-NEW1\n🆔 %s — Rp30.009\n▶️ Tekan Mulai kalau sudah mulai kerjakan." % oid for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
check("bayar tanpa teks lama", not any("sudah dibayar" in t for (_, t) in SENT))

# Fitur B: /broadcast (admin saja)
reset_data()
SENT.clear()
b.handle_message({"chat": {"id": 2201}, "from": {"id": 2201}, "text": "/broadcast halo semua"})
check("bc bukan admin ditolak", any("⛔ Akses ditolak" in t for t in buyer_texts(2201)))
check("bc bukan admin tidak terkirim", not any(t == "halo semua" for (_, t) in SENT))
SENT.clear()
b.handle_message({"chat": {"id": b.ADMIN_CHAT_ID}, "from": {"id": b.ADMIN_CHAT_ID}, "text": "/broadcast"})
check("bc kosong petunjuk", any(t == "Cara pakai: /broadcast <teks>" for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
SENT.clear()
b.handle_message({"chat": {"id": b.ADMIN_CHAT_ID}, "from": {"id": b.ADMIN_CHAT_ID}, "text": "/broadcast   "})
check("bc spasi saja petunjuk", any(t == "Cara pakai: /broadcast <teks>" for t in buyer_texts(b.ADMIN_CHAT_ID)))
reset_data()
SENT.clear()
_now = int(time.time())
b.save_orders([
    {"order_id": "TN-20261209-001", "buyer_chat_id": 2210, "referral_code": "TRTN-BC1", "quantity": 10, "price": 10000, "status": "done", "created_at": _now},
    {"order_id": "TN-20261209-002", "buyer_chat_id": 2211, "referral_code": "TRTN-BC2", "quantity": 30, "price": 30000, "status": "working", "created_at": _now},
    {"order_id": "TN-20261209-003", "buyer_chat_id": b.ADMIN_CHAT_ID, "referral_code": "TRTN-BC3", "quantity": 10, "price": 10000, "status": "done", "created_at": _now},
])
b.add_queue_waiter(2210)   # duplikat dengan pembeli 2210
b.add_queue_waiter(2212)
b.add_pause_waiter(2213)
b.set_entry_hold(2214, 2214, 10)
b.handle_message({"chat": {"id": b.ADMIN_CHAT_ID}, "from": {"id": b.ADMIN_CHAT_ID}, "text": "/broadcast Layanan buka lagi ya!"})
check("bc terkirim ke semua kontak", all(any(t == "Layanan buka lagi ya!" for t in buyer_texts(c)) for c in (2210, 2211, 2212, 2213, 2214)), str(SENT))
check("bc duplikat sekali", sum(1 for (c, t) in SENT if c == 2210 and t == "Layanan buka lagi ya!") == 1)
check("bc admin tidak ikut", not any(t == "Layanan buka lagi ya!" for t in buyer_texts(b.ADMIN_CHAT_ID)))
check("bc ringkasan benar", any(t == "Broadcast terkirim ke 5 orang, 0 gagal." for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
# Fitur B2: /broadcast ke SEMUA pengguna (seen_users), bukan cuma pembeli
reset_data()
SENT.clear()
b.save_seen_users({"2215": {"username": "Modularbase", "first_name": "Modular", "first_seen": 1},
                   "2216": {"username": "Candra0xyzz", "first_name": "Candra", "first_seen": 1},
                   str(b.ADMIN_CHAT_ID): {"username": "adminsendy", "first_name": "Admin", "first_seen": 1}})
b.save_orders([
    {"order_id": "TN-20261209-001", "buyer_chat_id": 2210, "referral_code": "TRTN-BC1", "quantity": 10, "price": 10000, "status": "done", "created_at": _now},
])
b.handle_message({"chat": {"id": b.ADMIN_CHAT_ID}, "from": {"id": b.ADMIN_CHAT_ID}, "text": "/broadcast Layanan buka lagi ya!"})
check("bc seen-only ikut dapat", any(t == "Layanan buka lagi ya!" for t in buyer_texts(2215)), str(SENT))
check("bc seen-only kedua ikut dapat", any(t == "Layanan buka lagi ya!" for t in buyer_texts(2216)), str(SENT))
check("bc pembeli tetap dapat", any(t == "Layanan buka lagi ya!" for t in buyer_texts(2210)), str(SENT))
check("bc ringkasan semua pengguna", any(t == "Broadcast terkirim ke 3 orang, 0 gagal." for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))

# Fitur J: harga repeat order 30 reff Rp25.000 (pertama Rp30.000, seterusnya Rp25.000)
reset_data()
_now = int(time.time())
b.save_orders([
    {"order_id": "TN-20261209-002", "buyer_chat_id": 2310, "referral_code": "TRTN-RPT1", "quantity": 30, "price": 30000, "status": "done", "created_at": _now},
    {"order_id": "TN-20261209-003", "buyer_chat_id": 2311, "referral_code": "TRTN-RPT2", "quantity": 10, "price": 10000, "status": "done", "created_at": _now},
    {"order_id": "TN-20261209-004", "buyer_chat_id": 2312, "referral_code": "TRTN-RPT3", "quantity": 30, "price": 30000, "status": "cancelled", "created_at": _now},
    {"order_id": "TN-20261209-005", "buyer_chat_id": 2313, "referral_code": "TRTN-RPT4", "quantity": 30, "price": 30000, "status": "awaiting_karuhun", "created_at": _now},
])
check("repeat: sudah beli 30 selesai -> layak", b.has_bought_30(2310) is True)
check("repeat: cuma beli 10 -> tidak layak", b.has_bought_30(2311) is False)
check("repeat: 30 batal -> tidak layak", b.has_bought_30(2312) is False)
check("repeat: 30 belum bayar -> tidak layak", b.has_bought_30(2313) is False)
check("repeat: harga 30 repeat 25000", b.price_for(2310, 30) == 25000, str(b.price_for(2310, 30)))
check("repeat: harga 30 pertama 30000", b.price_for(2311, 30) == 30000, str(b.price_for(2311, 30)))
check("repeat: harga 10 tetap 10000", b.price_for(2310, 10) == 10000, str(b.price_for(2310, 10)))
check("repeat: /start repeat tampil 25.000", "Rp25.000" in b.start_text(2310) and "Rp30.000" not in b.start_text(2310), b.start_text(2310))
check("repeat: /start baru tampil 30.000", "Rp30.000" in b.start_text(2311) and "Rp25.000" not in b.start_text(2311), b.start_text(2311))
check("repeat: info repeat tampil 25.000", "Rp25.000" in b.info_text(2310), b.info_text(2310))
SENT.clear()
b._show_qty_picker(2310)
check("repeat: tombol 30 repeat 25.000", any("30 reff — Rp25.000 (repeat)" in str(m) for m in KB), str(KB))
SENT.clear()
KB.clear()
b._show_qty_picker(2311)
check("repeat: tombol 30 baru 30.000", any("30 reff — Rp30.000" in str(m) for m in KB), str(KB))
# create_order repeat 30 harganya 25000
reset_data()
b.save_orders([
    {"order_id": "TN-20261209-002", "buyer_chat_id": 2310, "referral_code": "TRTN-RPT1", "quantity": 30, "price": 30000, "status": "done", "created_at": _now},
])
o, err = b.create_order(2310, 2310, "TRTN1_REPEAT30", 30)
check("repeat: create order 30 repeat harga 25000", o is not None and o.get("price") == 25000, str(o))
o2, err2 = b.create_order(2311, 2311, "TRTN1_BARU30XX", 30)
check("repeat: create order 30 pertama harga 30000", o2 is not None and o2.get("price") == 30000, str(o2))

# satu penerima gagal -> tetap lanjut, dihitung gagal
reset_data()
b.save_orders([
    {"order_id": "TN-20261209-001", "buyer_chat_id": 2220, "referral_code": "TRTN-BC1", "quantity": 10, "price": 10000, "status": "done", "created_at": _now},
    {"order_id": "TN-20261209-002", "buyer_chat_id": 2221, "referral_code": "TRTN-BC2", "quantity": 10, "price": 10000, "status": "done", "created_at": _now},
])
_orig_tg = b.tg_call
def _flaky_tg_call(method, params=None, timeout=30):
    if method == "sendMessage" and (params or {}).get("chat_id") == 2221:
        return {"ok": False, "description": "bot diblokir"}
    return _orig_tg(method, params, timeout)
b.tg_call = _flaky_tg_call
try:
    SENT.clear()
    b.handle_message({"chat": {"id": b.ADMIN_CHAT_ID}, "from": {"id": b.ADMIN_CHAT_ID}, "text": "/broadcast Tes gagal satu"})
finally:
    b.tg_call = _orig_tg
check("bc gagal satu tetap kirim lain", any(t == "Tes gagal satu" for t in buyer_texts(2220)))
check("bc gagal satu tidak terkirim", not any(t == "Tes gagal satu" for t in buyer_texts(2221)))
check("bc gagal satu ringkasan", any(t == "Broadcast terkirim ke 1 orang, 1 gagal." for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))

# Fitur C: layanan sedang diorder orang lain -> username disensor, tetap sama setelah bayar/dikerjakan
check("sensor Modularbase", b.censor_name("Modularbase") == "Mo***se", b.censor_name("Modularbase"))
check("sensor Abofoboha02", b.censor_name("Abofoboha02") == "Ab***02", b.censor_name("Abofoboha02"))
check("sensor Ren pendek", b.censor_name("Ren") == "R***n", b.censor_name("Ren"))
check("sensor Budi 4 huruf", b.censor_name("Budi") == "B***i", b.censor_name("Budi"))
check("sensor Ab 2 huruf", b.censor_name("Ab") == "A***", b.censor_name("Ab"))
check("sensor kosong", b.censor_name("") == "")
reset_data()
b.save_seen_users({"2300": {"username": "Modularbase", "first_name": "Modular", "first_seen": 1}})
check("label sensor dari seen", b.censored_buyer_label(2300) == "@Mo***se", b.censored_buyer_label(2300))
b.save_seen_users({"2300": {"username": "", "first_name": "Budi", "first_seen": 1}})
check("label sensor first_name", b.censored_buyer_label(2300) == "B***i", b.censored_buyer_label(2300))
b.save_seen_users({})
check("label tanpa nama jadi pembeli lain", b.censored_buyer_label(2300) == "pembeli lain", b.censored_buyer_label(2300))
# U1 order (username tersimpan di order), U2 tap Order -> dikabari nama disensor
reset_data()
buyer_order_flow(2301, "TRTN-CEN1", 10, username="Modularbase", first_name="Modular")
check("order simpan username pembeli", b.load_orders()[0].get("buyer_username") == "Modularbase", str(b.load_orders()[0]))
SENT.clear()
b.ask_quantity(2302)
check("penunggu dikabari diorder @Mo***se", any("Layanan sedang diorder oleh @Mo***se" in t for t in buyer_texts(2302)), str(buyer_texts(2302)))
check("penunggu tidak lihat username utuh", not any("Modularbase" in t for t in buyer_texts(2302)), str(buyer_texts(2302)))
check("penunggu tanpa teks lama", not any("Ada order lain" in t for t in buyer_texts(2302)), str(buyer_texts(2302)))
check("penunggu tetap antrean #1", any("antrean #1" in t for t in buyer_texts(2302)), str(buyer_texts(2302)))
# U1 bayar -> working, U3 tap Order -> pesan tetap sama (nama disensor yang sama)
CHECK_MODE["mode"] = "paid"
b.karuhun_poll_once()
check("setup working utk sensor", b.load_orders()[0].get("status") == "working", str(b.load_orders()[0].get("status")))
SENT.clear()
b.ask_quantity(2303)
check("setelah bayar pesan tetap sama", any("Layanan sedang diorder oleh @Mo***se" in t for t in buyer_texts(2303)), str(buyer_texts(2303)))
check("setelah bayar username utuh tetap disensor", not any("Modularbase" in t for t in buyer_texts(2303)), str(buyer_texts(2303)))
# kirim kode saat ada order aktif -> error berisi nama disensor yang sama
o_cen, err_cen = b.create_order(2304, 2304, "TRTN-CEN2", 10)
check("kirim kode ditolak dgn nama disensor", o_cen is None and err_cen and "Layanan sedang diorder oleh @Mo***se" in err_cen, str(err_cen))
check("kirim kode tanpa username utuh", o_cen is None and err_cen and "Modularbase" not in err_cen, str(err_cen))
CHECK_MODE["mode"] = "unpaid"
# pemegang entry 10 menit (belum buat order) juga tampil disensor
reset_data()
b.save_seen_users({"2401": {"username": "Abofoboha02", "first_name": "Han", "first_seen": 1}})
b.ask_quantity(2401)
check("entry dipegang 2401", b.load_entry_hold() is not None and b.load_entry_hold().get("chat_id") == 2401)
SENT.clear()
b.ask_quantity(2402)
check("penunggu entry dikabari @Ab***02", any("Layanan sedang diorder oleh @Ab***02" in t for t in buyer_texts(2402)), str(buyer_texts(2402)))
# tanpa username/seen sama sekali -> 'pembeli lain'
reset_data()
_now = int(time.time())
b.save_orders([{"order_id": "TN-20261209-001", "buyer_chat_id": 2501, "referral_code": "TRTN-CEN9", "quantity": 10, "price": 10000, "status": "awaiting_karuhun", "created_at": _now}])
SENT.clear()
b.ask_quantity(2502)
check("tanpa nama jadi pembeli lain", any("Layanan sedang diorder oleh pembeli lain" in t for t in buyer_texts(2502)), str(buyer_texts(2502)))

# Fitur D: sisa stock simpel, tanpa "dari 5"
reset_data()
check("stock_line 5 ✅", b.stock_line() == "Sisa stock: 5 ✅", b.stock_line())
check("start admin hanya terima 5", "Admin hanya menerima 5 order per hari" in b.start_text(), b.start_text())
check("start tanpa dari 5", "dari 5" not in b.start_text(), b.start_text())
check("info admin hanya terima 5", "Admin hanya menerima 5 order per hari" in b.info_text(), b.info_text())
check("info tanpa dari 5", "dari 5" not in b.info_text(), b.info_text())
for i in range(5):
    b.create_order(2600 + i, 2600 + i, "TRTN-STK%d" % i, 10)
check("stock_line 0 ❌", b.stock_line() == "Sisa stock: 0 ❌", b.stock_line())
check("start habis 0 ❌", "Sisa stock: 0 ❌" in b.start_text(), b.start_text())
check("start habis tanpa dari 5", "dari 5" not in b.start_text(), b.start_text())
check("admin panel habis 0 ❌", "Sisa stock: 0 ❌" in b.admin_text(), b.admin_text())

# Fitur E: notif jeda otomatis saat admin ketuk Jeda (tanpa jam)
reset_data()
check("notif jeda tanpa jam", "19:30" not in b.pause_notification_text() and "19.30" not in b.pause_notification_text(), b.pause_notification_text())
check("notif jeda ada ishoma", "ishoma" in b.pause_notification_text().lower() and "Istirahat, Sholat, Makan" in b.pause_notification_text(), b.pause_notification_text())
check("notif jeda ada selesai kalau tidak ada order", "sudah diselesaikan" in b.pause_notification_text(), b.pause_notification_text())
check("notif jeda ada ajakan order saat jeda", "Tekan 🛒 Order saat jeda" in b.pause_notification_text(), b.pause_notification_text())
reset_data()
b.create_order(3101, 3101, "TRTN-PND1", 10)
check("notif jeda tanpa selesai kalau ada order antre", "sudah diselesaikan" not in b.pause_notification_text(), b.pause_notification_text())
reset_data()
b.save_seen_users({"3001": {"username": "UserSatu", "first_name": "Satu", "first_seen": 1},
                   "3002": {"username": "", "first_name": "Dua", "first_seen": 1},
                   str(b.ADMIN_CHAT_ID): {"username": "adminsendy", "first_name": "Admin", "first_seen": 1}})
SENT.clear()
b.handle_callback({"id": "cb-p1", "data": "pause", "message": {"chat": {"id": b.ADMIN_CHAT_ID}, "message_id": 10}})
check("jeda otomatis: layanan jeda", b.is_paused() is True)
check("jeda otomatis: pengguna 3001 dikabari", any("Layanan dijeda sebentar" in t and "19:30" not in t for t in buyer_texts(3001)), str(buyer_texts(3001)))
check("jeda otomatis: pengguna 3002 dikabari", any("Layanan dijeda sebentar" in t for t in buyer_texts(3002)), str(buyer_texts(3002)))
check("jeda otomatis: admin tidak dikabari sebagai pengguna", not any("Layanan dijeda sebentar" in t for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
check("jeda otomatis: admin tahu jumlah terkirim", any("Notifikasi jeda terkirim ke 2 pengguna (0 gagal)" in t for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
_n1 = sum(1 for t in buyer_texts(3001) if "Layanan dijeda sebentar" in t)
SENT.clear()
b.handle_callback({"id": "cb-p2", "data": "pause", "message": {"chat": {"id": b.ADMIN_CHAT_ID}, "message_id": 11}})
check("jeda kedua tidak kirim ulang", not any("Layanan dijeda sebentar" in t for t in buyer_texts(3001)), str(buyer_texts(3001)))
check("jeda kedua admin tahu sudah jeda", any("sudah dijeda" in t for t in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
reset_data()
b.save_seen_users({"3003": {"username": "UserTiga", "first_name": "Tiga", "first_seen": 1}})
SENT.clear()
b.handle_callback({"id": "cb-p3", "data": "pause", "message": {"chat": {"id": 999}, "message_id": 12}})
check("jeda bukan admin ditolak", b.is_paused() is False and any("Akses ditolak" in t for t in buyer_texts(999)))
check("jeda bukan admin tanpa notif", not any("Layanan dijeda sebentar" in t for t in buyer_texts(3003)), str(buyer_texts(3003)))

# Fitur F: hari kerja reset jam 12:00 siang WIB, bukan 00:00
import calendar as _cal
def _ts(y, mo, d, h, mi=0):
    # timestamp UTC untuk jam WIB yang diminta (WIB = UTC+7)
    return _cal.timegm((y, mo, d, h - 7, mi, 0, 0, 0, 0))
check("hari kerja 11:00 pagi masih kemarin", b.business_day(_ts(2026, 12, 10, 11)) == "2026-12-09", b.business_day(_ts(2026, 12, 10, 11)))
check("hari kerja 12:00 siang sudah hari baru", b.business_day(_ts(2026, 12, 10, 12)) == "2026-12-10", b.business_day(_ts(2026, 12, 10, 12)))
check("hari kerja 00:30 pagi masih kemarin", b.business_day(_ts(2026, 12, 10, 0, 30)) == "2026-12-09", b.business_day(_ts(2026, 12, 10, 0, 30)))
check("hari kerja 13:00 siang hari itu", b.business_day(_ts(2026, 12, 9, 13)) == "2026-12-09", b.business_day(_ts(2026, 12, 9, 13)))
# order jam 11:00 pagi tidak makan slot hari kerja siang itu (hari ini siang, tes jalan setelah jam 12 siang WIB)
reset_data()
_now = int(time.time())
b.save_orders([
    {"order_id": "TN-PAGI", "buyer_chat_id": 3201, "referral_code": "TRTN-PAGI", "quantity": 10, "price": 10000, "status": "done", "created_at": _ts(2026, 12, 9, 11)},
    {"order_id": "TN-SIANG", "buyer_chat_id": 3202, "referral_code": "TRTN-SIANG", "quantity": 10, "price": 10000, "status": "done", "created_at": _ts(2026, 12, 9, 13)},
])
# hanya berlaku kalau tes jalan di hari kerja 9 Des siang; kalau tanggal tes beda, lewati hitungan ini
if b.business_today() == "2026-12-09":
    check("slot: order pagi tidak dihitung hari ini", b.slots_remaining() == 4, str(b.slots_remaining()))
    check("slot: order siang dihitung hari ini", len(b.orders_today()) == 1, str(b.orders_today()))

# Fitur G: tombol salin kode referral di notif admin (salah salin 9 Des 2026, 10 akun digarap kode lain)
def _admin_copy_texts(chat_id):
    out = []
    for (c, kb) in KB:
        if c == chat_id and kb:
            for row in kb.get("inline_keyboard", []):
                for btn in row:
                    if isinstance(btn.get("copy_text"), dict):
                        out.append(btn["copy_text"].get("text"))
    return out
check("tombol salin kode isinya kode", b.copy_code_keyboard("TRTN-SALIN1")["inline_keyboard"][0][0]["copy_text"]["text"] == "TRTN-SALIN1", str(b.copy_code_keyboard("TRTN-SALIN1")))
reset_data()
SENT.clear()
KB.clear()
buyer_order_flow(3301, "TRTN-SALIN1", 10, "UserSalin", "Salin")
_admin_new = [x for x in buyer_texts(b.ADMIN_CHAT_ID) if "Order baru masuk" in x]
check("notif order baru: kode paling atas", len(_admin_new) == 1 and "Kode referral:\nTRTN-SALIN1" in _admin_new[0] and _admin_new[0].index("TRTN-SALIN1") < _admin_new[0].index("TN-"), str(_admin_new))
check("notif order baru: tombol salin kode", "TRTN-SALIN1" in _admin_copy_texts(b.ADMIN_CHAT_ID), str(_admin_copy_texts(b.ADMIN_CHAT_ID)))
SENT.clear()
KB.clear()
CHECK_MODE["mode"] = "paid"
b.karuhun_poll_once()
_admin_paid = [x for x in buyer_texts(b.ADMIN_CHAT_ID) if "Pembayaran masuk" in x]
check("notif bayar: kode paling atas", len(_admin_paid) == 1 and "Kode referral:\nTRTN-SALIN1" in _admin_paid[0] and _admin_paid[0].index("TRTN-SALIN1") < _admin_paid[0].index("TN-"), str(_admin_paid))
check("notif bayar: tombol salin kode", "TRTN-SALIN1" in _admin_copy_texts(b.ADMIN_CHAT_ID), str(_admin_copy_texts(b.ADMIN_CHAT_ID)))

# Fitur H: ID order tidak boleh dobel (bug 9 Des 2026 19:55 WIB, TN-003 dobel, Karuhun 409, order Han tertimpa hilang)
if b.business_today() == "2026-12-09":
    _o = [
        {"order_id": "TN-20261209-001", "status": "cancelled", "created_at": 1796774198},
        {"order_id": "TN-20261209-002", "status": "done", "created_at": 1796798707},
        {"order_id": "TN-20261209-003", "status": "done", "created_at": 1796811065},
    ]
    check("ID order setelah 001-003 jadi 004, bukan 003 lagi", b.next_order_id(_o) == "TN-20261209-004", b.next_order_id(_o))
    check("ID order loncat tetap 004", b.next_order_id([_o[0], _o[2]]) == "TN-20261209-004", b.next_order_id([_o[0], _o[2]]))
    check("ID order dobel di daftar tetap unik", b.next_order_id(_o + [_o[2]]) == "TN-20261209-004", b.next_order_id(_o + [_o[2]]))

# Fitur I: voting buka layanan (1 orang 1 suara, boleh ganti, hasil ke admin)
def _vote_cbs(chat_id):
    out = []
    for (c, kb) in KB:
        if c == chat_id and kb:
            for row in kb.get("inline_keyboard", []):
                for btn in row:
                    if btn.get("callback_data"):
                        out.append(btn["callback_data"])
    return out
check("voting: pertanyaan ada $3.5-$5.4", "$3.5 sampai $5.4" in b.VOTE_QUESTION and "Layanan dibuka atau tidak" in b.VOTE_QUESTION, b.VOTE_QUESTION)
reset_data()
b.save_seen_users({"4001": {"username": "UserSatu", "first_name": "Satu", "first_seen": 1},
                   "4002": {"username": "", "first_name": "Dua", "first_seen": 1},
                   str(b.ADMIN_CHAT_ID): {"username": "adminsendy", "first_name": "Admin", "first_seen": 1}})
SENT.clear()
KB.clear()
_ok, _fail = b.start_vote(b.ADMIN_CHAT_ID)
check("voting: dikirim ke 2 pengguna", (_ok, _fail) == (2, 0), str((_ok, _fail)))
check("voting: pengguna 4001 terima pertanyaan", any("Voting: Layanan TopNod hari ini" in x for x in buyer_texts(4001)), str(buyer_texts(4001)))
check("voting: tombol buka dan jangan buka", "vote:open" in _vote_cbs(4001) and "vote:closed" in _vote_cbs(4001), str(_vote_cbs(4001)))
check("voting: admin tidak terima voting", not any("Voting: Layanan TopNod hari ini" in x for x in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
check("voting: admin tahu jumlah terkirim", any("Voting dikirim ke 2 pengguna (0 gagal)" in x for x in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
SENT.clear()
b.handle_callback({"id": "cb-v1", "data": "vote:open", "from": {"username": "UserSatu", "first_name": "Satu"}, "message": {"chat": {"id": 4001}, "message_id": 5}})
check("voting: suara 4001 tercatat buka", b.load_vote().get("votes", {}).get("4001") == "open", str(b.load_vote()))
check("voting: admin dikabari hasil 1-0", any("Buka layanan: 1 suara" in x and "Jangan buka dulu: 0 suara" in x for x in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
b.handle_callback({"id": "cb-v2", "data": "vote:closed", "from": {"username": "", "first_name": "Dua"}, "message": {"chat": {"id": 4002}, "message_id": 6}})
check("voting: hasil 1-1", b.vote_tally() == (1, 1), str(b.vote_tally()))
b.handle_callback({"id": "cb-v3", "data": "vote:open", "from": {"username": "", "first_name": "Dua"}, "message": {"chat": {"id": 4002}, "message_id": 6}})
check("voting: ganti pilihan jadi 2-0", b.vote_tally() == (2, 0) and b.load_vote().get("votes", {}).get("4002") == "open", str(b.vote_tally()))
SENT.clear()
b.start_vote(999)
check("voting: bukan admin ditolak", not any("Voting dikirim" in x for x in buyer_texts(999)) and any("Akses ditolak" in x for x in buyer_texts(999)), str(buyer_texts(999)))
reset_data()
SENT.clear()
b.handle_callback({"id": "cb-v4", "data": "vote:open", "from": {}, "message": {"chat": {"id": 4001}, "message_id": 5}})
check("voting: tanpa voting aktif ditolak", any("Voting belum ada" in x for x in buyer_texts(4001)), str(buyer_texts(4001)))

# Fitur I2: hasil voting disembunyikan dari pelanggan (hanya pilih, tanpa tahu suara terbanyak)
check("voting: pelanggan tidak lihat hasil", "Hasil sementara" not in b.vote_text() and "suara" not in b.vote_text(), b.vote_text())
check("voting: setelah pilih cuma konfirmasi", "Terima kasih, suaramu tercatat." in b.vote_text(my_choice="open") and "Pilihanmu: ✅ Buka layanan" in b.vote_text(my_choice="open") and "Hasil sementara" not in b.vote_text(my_choice="open"), b.vote_text(my_choice="open"))
check("voting: setelah pilih tutup cuma konfirmasi", "Terima kasih, suaramu tercatat." in b.vote_text(my_choice="closed") and "Pilihanmu: ❌ Jangan buka dulu" in b.vote_text(my_choice="closed") and "Hasil sementara" not in b.vote_text(my_choice="closed"), b.vote_text(my_choice="closed"))

# Fitur I3: /voting bisa isi angka baru tiap kali (event sampai 15 Des 2026)
check("voting: angka default 3.5-5.4", "$3.5 sampai $5.4" in b.vote_question(), b.vote_question())
check("voting: angka baru 4.0-6.2", "$4.0 sampai $6.2" in b.vote_question("4.0", "6.2"), b.vote_question("4.0", "6.2"))
check("voting: parse kosong", b.parse_vote_args("") == (None, None), str(b.parse_vote_args("")))
check("voting: parse 4.0 6.2", b.parse_vote_args("4.0 6.2") == ("4.0", "6.2"), str(b.parse_vote_args("4.0 6.2")))
check("voting: parse $4,0 $6,2", b.parse_vote_args("$4,0 $6,2") == ("4.0", "6.2"), str(b.parse_vote_args("$4,0 $6,2")))
try:
    b.parse_vote_args("4.0")
    check("voting: parse satu angka ditolak", False, "tidak error")
except Exception:
    check("voting: parse satu angka ditolak", True)
reset_data()
b.save_seen_users({"4001": {"username": "UserSatu", "first_name": "Satu", "first_seen": 1},
                   str(b.ADMIN_CHAT_ID): {"username": "adminsendy", "first_name": "Admin", "first_seen": 1}})
SENT.clear()
KB.clear()
b.start_vote(b.ADMIN_CHAT_ID, "4.0", "6.2")
check("voting: angka baru terkirim ke pengguna", any("$4.0 sampai $6.2" in x for x in buyer_texts(4001)), str(buyer_texts(4001)))
check("voting: angka baru tersimpan", b.load_vote().get("low") == "4.0" and b.load_vote().get("high") == "6.2", str(b.load_vote()))
check("voting: admin tahu angka baru", any("Angka: $4.0 sampai $6.2" in x for x in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))
SENT.clear()
b.start_vote(b.ADMIN_CHAT_ID)
check("voting: tanpa angka pakai angka terakhir", any("$4.0 sampai $6.2" in x for x in buyer_texts(4001)), str(buyer_texts(4001)))
SENT.clear()
b.handle_message({"chat": {"id": b.ADMIN_CHAT_ID}, "from": {"id": b.ADMIN_CHAT_ID, "username": "adminsendy"}, "text": "/voting 5.0 7.0"})
check("voting: perintah /voting 5.0 7.0 jalan", any("$5.0 sampai $7.0" in x for x in buyer_texts(4001)), str(buyer_texts(4001)))
SENT.clear()
b.handle_message({"chat": {"id": b.ADMIN_CHAT_ID}, "from": {"id": b.ADMIN_CHAT_ID, "username": "adminsendy"}, "text": "/voting 5.0"})
check("voting: perintah /voting satu angka dibalas cara pakai", any("Cara pakai: /voting" in x for x in buyer_texts(b.ADMIN_CHAT_ID)), str(buyer_texts(b.ADMIN_CHAT_ID)))

# grep: pesan reservasi giliran dan fungsi promosi tidak ada lagi
_src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "topnod_bot.py")).read()
check("tidak ada teks Giliran kamu tiba", "Giliran kamu tiba" not in _src)
check("tidak ada fungsi maybe_promote_waiter", "maybe_promote_waiter" not in _src)
check("tidak ada file hold penunggu terpisah", not os.path.exists(os.path.join(TMP, "queue_hold.json")))

print("\n%d PASS, %d FAIL (tmp %s)" % (PASS, FAIL, TMP))
if FAILURES:
    print("Gagal: %s" % ", ".join(FAILURES))
sys.exit(1 if FAIL else 0)
