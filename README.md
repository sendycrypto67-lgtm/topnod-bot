# topnod-bot

Bot Telegram @topnodreff_bot — Open Jasa Reff Topnod.

- 1 order = 1 kode referral milik pembeli, Rp1.000/reff.
- Pilihan jumlah: 10 reff = Rp10.000, 30 reff = Rp30.000.
- Admin mendaftarkan akun pakai kode itu, progres per 5
  (10 reff: 5/10, 10/10; 30 reff: 5/30 ... 30/30).
- Stok 5 order/hari (WIB), 1 kode referral = 1 order/hari.
  Order 30 reff tetap makan 1 slot.
- Fitur jeda: toggle Jeda/Buka di panel /admin (tersimpan di
  paused.json, tahan restart). Saat jeda: tidak ada order baru
  atau pembayaran baru; antrean dan order yang ada lanjut lagi
  begitu jeda dibuka.
- Antrean: satu order dikerjakan sampai selesai, baru lanjut berikutnya.
  Pembeli masuk antrean tanpa bayar, baru bayar saat gilirannya tiba.
- Bayar QRIS Otomatis Karuhun (ShopeePay). Refund hanya dari panel admin.
- Stdlib Python saja, polling getUpdates, tanpa library telegram.

## Jalankan

```bash
cp .env.example .env   # isi BOT_TOKEN dan KARUHUN_API_KEY
python3 topnod_bot.py
```

## Tes (mock-only, tanpa panggil Telegram/Karuhun asli)

```bash
python3 run_tests.py
```

## Deploy VPS

Lihat service systemd `topnod-bot.service` (WorkingDirectory
`/root/topnod-bot`, `Restart=always`).

## Rencana berikut (belum dibangun)

- **Tambah slot** (rencana Sendy, 9 Des 2026): fitur di panel /admin
  supaya admin bisa menambah slot harian di atas 5 kalau dibutuhkan.
  Fase berikut, setelah peluncuran lancar dan bot stabil. Jangan
  dibangun sebelum Sendy memintanya.
