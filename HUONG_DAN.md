# Hướng dẫn chạy bot Smart Money Copy

Bot tự động copy ví "smart money" trên pump.fun, mua/bán bằng SOL thật.
Đã cài chạy **tự động 24/7**, không cần lệnh gì.

## Đang chạy hay không?

Xem log watchdog (file mới nhất ở cuối là đang chạy):

```powershell
Get-Content logs\watchdog.log -Tail 20
```

Thấy dòng `Starting bot` + `Bot pid=...` => đang chạy.

## Xem bot đang làm gì

```powershell
$f = Get-ChildItem logs\bot-smart-money-copy_*.log | Sort-Object LastWriteTime -Descending | Select-Object -First 1
Get-Content $f.FullName -Tail 30
```

- `First buy ... proven=True` => tìm thấy ví smart money mua.
- `Copy buy succeeded` => đã mua thành công.
- `Copy buy failed` => lệnh lỗi (xem lý do ngay sau đó).

## Bán khẩn tất cả

```powershell
python src/positions_cli.py sell-all bots/bot-smart-money-copy.yaml
```

## Xem ví đang giữ gì

```powershell
python src/positions_cli.py status bots/bot-smart-money-copy.yaml
```

## Dừng bot

```powershell
# Dừng watchdog
Stop-Process -Id 29908 -Force

# Diệt mọi tiến trình bot còn sót
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like '*bot_runner*' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
```

## Bật lại thủ công

```powershell
powershell -ExecutionPolicy Bypass -File tools\run_bot_forever.ps1
```

## Tắt tự động chạy khi mở máy

Xóa file:

```
%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\PumpBotWatchdog.vbs
```

## Cấu hình chính (bots\bot-smart-money-copy.yaml)

- `buy_amount`: 0.05 SOL mỗi lần mua.
- `take_profit_percentage`: 1.0 (chốt lời +100%).
- `stop_loss_percentage`: 0.15 (cắt lỗ -15%).
- `trailing_stop_percentage`: 0.10 (bám đáy 10%).
- `max_hold_time`: 300 giây.
- `max_balance_usage_pct`: 0.8 (tối đa 80% số SOL trong ví).
- `smart_money_wallets_file`: danh sách ví copy.

## Lưu ý an toàn

- Dùng **SOL thật**, không phải test.
- Nên để `buy_amount` nhỏ (0.005-0.01) vài ngày đầu để kiểm chứng.
- Ví rug (giá trị < 0.00001 SOL) sẽ tự burn + đóng account khi tắt bot.