# Preview: tombol "🎡 TopNod" di menu utama bot GSuite

STATUS: PREVIEW SAJA — belum diterapkan, belum di-push, belum di-deploy.
File GSuite (`~/workspace/gsuite-bot-rebuild/gsuite_bot.py`) TIDAK diubah.

## Yang ditambahkan

Satu tombol menu di beranda (menu utama) bot GSuite @Bahangarapan_bot.
Ketuk tombol -> Telegram membuka bot baru @topnodreff_bot.

- Teks tombol persis: `🎡 TopNod`
- Jenis: tombol URL (bukan callback), target: `https://t.me/topnodreff_bot`
- Posisi: baris ke-2 menu utama, tepat di bawah tombol `◈ Order`
  (baris pertama tetap `◈ Order`; Pre-Order kalau ada tetap di bawahnya).
- Tidak ada perubahan teks, harga, atau alur lain di bot GSuite.
- Tidak ada handler callback baru yang dibutuhkan (tombol URL tidak
  mengirim callback ke bot GSuite).

## Potongan diff yang akan dipakai nanti

Fungsi `main_menu_keyboard` di `gsuite_bot.py` (sekitar baris 1296).
`inline_keyboard` GSuite sudah mendukung tombol URL lewat
bentuk `(teks, url, "url")` — dipakai juga oleh tombol `📢 Channel`.

```diff
     rows = [
         [("◈ Order", "order", "success")],
+        [("🎡 TopNod", "https://t.me/topnodreff_bot", "url")],
     ]
     if _regular_out_of_stock(products):
         rows.append([("⏳ Pre-Order", "preorder_list", "success")])
```

## Tampilan menu sesudahnya

```
◈ Order
🎡 TopNod            <- baru, buka https://t.me/topnodreff_bot
💰 Saldo Saya
🔁 Langganan   ◈ Info
👤 Akun Saya
```

## Catatan

- Perlu preview + persetujuan admin sebelum diterapkan, sesuai aturan
  semua edit bot GSuite wajib preview dulu.
- Setelah diterapkan: push ke repo `sendycrypto67-lgtm/gsuite-bot`,
  deploy ke VPS seperti biasa, lalu cek tombol muncul di /start.
