# topnod-bot

Bot Telegram @topnodreff_bot — Open Jasa Reff Topnod.

- 1 order = 1 kode referral milik pembeli, Rp10.000/order.
- Sendy mendaftarkan 10 akun pakai kode itu (progres 5/10, 10/10).
- Stok 5 order/hari (WIB), 1 kode referral = 1 order/hari.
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
