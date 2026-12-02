<img width="1200" alt="Labs" src="https://user-images.githubusercontent.com/99700157/213291931-5a822628-5b8a-4768-980d-65f324985d32.png">

<p>
  <h3 align="center">Chainstack là bộ dịch vụ hàng đầu kết nối các nhà phát triển với hạ tầng Web3</h3>
</p>

<p align="center">
  • <a target="_blank" href="https://chainstack.com/?utm_source=github&utm_medium=referral&utm_campaign=pumpfun-bonkfun-bot">Trang chủ</a> •
  <a target="_blank" href="https://chainstack.com/protocols/?utm_source=github&utm_medium=referral&utm_campaign=pumpfun-bonkfun-bot">Các protocol được hỗ trợ</a> •
  <a target="_blank" href="https://chainstack.com/blog/?utm_source=github&utm_medium=referral&utm_campaign=pumpfun-bonkfun-bot">Blog Chainstack</a> • <br> 
  • <a target="_blank" href="https://docs.chainstack.com/reference/blockchain-apis?utm_source=github&utm_medium=referral&utm_campaign=pumpfun-bonkfun-bot">Tài liệu tham khảo Blockchain API</a> • <br> 
  • <a target="_blank" href="https://console.chainstack.com/sign-up?utm_source=github&utm_medium=referral&utm_campaign=pumpfun-bonkfun-bot">Bắt đầu miễn phí</a> •
</p>

Bot giao dịch Solana cho **pump.fun** và các launchpad trên Raydium LaunchLab như **letsbonk.fun**, **StonkFun**. Bot theo dõi các coin mới tạo, mua chúng, và bán theo chiến lược bạn cấu hình. Ngoài chiến sniper truyền thống, bot còn có chiến lược **smart-money copy**: theo dõi các ví đã chứng minh lời nhuận, chọc theo chúng khi chúng mua coin mới, và thoát theo TP/SL hoặc thời gian. Thư mục [`cookbook/`](cookbook/) chứa các script độc lập cho từng hành động, hữu ích ngay cả khi bạn không chạy bot.

Để xem hướng dẫn từng bước, tham khảo [Solana: Tạo bot trading và sniping pump.fun](https://docs.chainstack.com/docs/solana-creating-a-pumpfun-bot?utm_source=github&utm_medium=referral&utm_campaign=pumpfun-bonkfun-bot). Nếu hướng dẫn và README này khác nhau, hãy theo dõi README.

> **Cũng bởi Chainstack** — nếu bạn thích giao diện terminal hoặc muốn cung cấp khả năng trading cho AI agent:
> - [**pumpfun-cli**](https://github.com/chainstacklabs/pumpfun-cli) — CLI để trade trên pump.fun và các launchpad Raydium LaunchLab (letsbonk.fun, StonkFun) và tạo coin pump.fun; định tuyến từng trade đến bonding curve, PumpSwap hoặc Raydium CPMM.
> - [**pumpclaw**](https://github.com/chainstacklabs/pumpclaw) — skill agent cho phép các AI assistant (OpenClaw, Claude Code, Cursor, Codex) sử dụng pumpfun-cli.

---

**🚨 Cảnh báo lừa đảo:** các bot lừa đảo đăng trong Issues với link đến các trang web rút tiền ví. **Không bao giờ chia sẻ private key**, và không click vào link trong comment issue. Các comment đã xóa là lừa đảo; người đóng góp thực sự được chào đón. Chainstack không có token và không chứng thực token nào. Các địa chỉ token trong repo này chỉ là ví dụ.

**⚠️ Không dùng cho production:** code này dành cho mục đích học tập. Chúng tôi không chịu trách nhiệm về code hoặc cách sử dụng. Giao dịch coin mới tạo có rủi ro cao, bạn có thể mất toàn bộ vốn. Hãy thử kỹ trên devnet và backtest trước khi dùng tiền thật.

---

## Bắt đầu

### 1. Yêu cầu cài đặt

Cài đặt [uv](https://github.com/astral-sh/uv), trình quản lý package Python nhanh. Dự án cần **Python 3.11+**; uv sẽ dùng Python đã cài nếu đủ mới, nếu không sẽ tự tải về.

### 2. Clone và cài đặt

```bash
git clone https://github.com/chainstacklabs/pumpfun-bonkfun-bot.git
cd pumpfun-bonkfun-bot

uv sync                        # tạo .venv và cài dependencies
source .venv/bin/activate      # Unix/macOS — Windows: .venv\Scripts\activate
uv pip install -e .            # cài bot như package editable
```

### 3. Cấu hình thông tin xác thực

```bash
cp .env.example .env
```

Điền thông tin vào `.env`:

| Biến | Mục đích |
|---|---|
| `SOLANA_NODE_RPC_ENDPOINT` | Endpoint RPC HTTPS |
| `SOLANA_NODE_WSS_ENDPOINT` | Endpoint WebSocket, cho listener `logs` và `blocks` |
| `SOLANA_PRIVATE_KEY` | Private key base58 của ví trading |
| `GEYSER_ENDPOINT`, `GEYSER_API_TOKEN` | Endpoint và token Geyser, cho listener `geyser` và `shreds`; bot lấy auth type từ `geyser.auth_type` trong YAML |
| `KEYSTORE_PASSWORD` | Tùy chọn: mật khẩu của [encrypted keystore](#encrypted-keystore), nếu dùng thay vì `SOLANA_PRIVATE_KEY` |

Endpoint RPC công cộng không thể đáp ứng tốc độ của bot. Xem [Thông lượng và giới hạn rate](#thông-lượng-và-giới-hạn-rate).

### 4. Cấu hình bot

Mỗi file YAML trong `bots/` là một bot, và các comment trong file giải thích các setting. Bắt đầu từ file tương ứng listener bạn muốn:

| File | Listener | Platform |
|---|---|---|
| `bot-sniper-1-geyser.yaml` | `geyser` — nhanh nhất, cần endpoint Geyser | `pump_fun` |
| `bot-sniper-2-logs.yaml` | `logs` — `logsSubscribe`, được mọi provider hỗ trợ | `pump_fun` |
| `bot-sniper-3-blocks.yaml` | `blocks` — `blockSubscribe`, không phải provider nào cũng hỗ trợ | `pump_fun` |
| `bot-sniper-5-shreds.yaml` | `shreds` — thấy coin trước `geyser`, nhưng bỏ lỡ coin tạo qua router | `pump_fun` |
| `bot-sniper-6-stonkfun.yaml` | `geyser` | `stonk_fun` |
| `bot-smart-money-copy.yaml` | `geyser` (mặc định) — theo dõi proven wallets qua WSS | `pump_fun` |

`platform` là `"pump_fun"`, `"launchlab"`, `"lets_bonk"` hoặc `"stonk_fun"`. pump.fun hoạt động với cả 4 listener; các platform LaunchLab hoạt động với `blocks`, `geyser` và `shreds`, **không** dùng `logs`. Bot sẽ từ chối cặp không hợp lệ khi khởi động.

`pump_bot` chạy mọi bot có `enabled: true`. Chỉ `bot-sniper-1-geyser.yaml` được ship enabled. Nếu không có endpoint Geyser, hãy disable nó và enable bot khác, hoặc chạy một file với `--config`.

### 5. Chạy

Chạy từ thư mục chứa `bots/`:

```bash
pump_bot                                        # mọi bot enabled
pump_bot --config bots/bot-sniper-2-logs.yaml   # chỉ bot này, dù enabled: false
pump_bot --verbose                              # mọi dòng log ra terminal, không chỉ event
uv run src/bot_runner.py                        # giống pump_bot, không cần command đã cài
```

Mỗi bot log địa chỉ ví khi khởi động. Sau đó terminal hiển thị một dòng ngắn có màu cho mỗi event: coin tìm thấy, mua, thoát, bán với lãi/lỗ, coin bỏ qua, cảnh báo. `--verbose` thêm chi tiết (giá, xác nhận, phí, cleanup). Đặt `NO_COLOR=1` để tắt màu.

Bot không thể khởi động (config sai, ví không mở khóa được, `rpc_endpoint` không phản hồi) sẽ bị bỏ qua với một dòng giải thích. Exit status: 0 khi mọi bot enabled chạy không lỗi, 1 ngược lại, 130 sau Ctrl+C và 143 sau SIGTERM. SIGTERM dừng bot giống như Ctrl+C.

## Output

Bot ghi các file sau trong thư mục chạy:

| Đường dẫn | Nội dung |
|---|---|
| `logs/<tên bot>_<timestamp>.log` | Mọi dòng log, đầy đủ |
| `trades/trades.log` | Một dòng JSON cho mỗi mua và bán |
| `trades/sessions.log` | Một dòng JSON cho mỗi tóm tắt session |
| `positions/<tên bot>.json` | Vị thế mở, [khôi phục lần chạy sau](#vị-thế-sống-sót-sau-khởi-động-lại) |

Các trường chính trong `trades/trades.log`:

- `bot` — bot thực hiện trade, để nhiều bot có thể dùng chung file (`null` cho bán `sell-all`).
- `platform` — nơi coin được launch.
- `venue` — nơi trade diễn ra: `bonding curve`, `PumpSwap` (pump.fun) hoặc `Raydium CPMM` (LaunchLab).
- `price` — cho mua: giá fill mà take profit và stop loss tính từ; cho bán: giá nhận được mỗi token.
- `quote_amount` — số lượng ví nhận được, âm khi chi, bao gồm phí protocol.
- `network_fee_sol`, `rent_deposit_sol`, `rent_refund_sol` — phí giao dịch, và rent gửi vào hoặc hoàn lại từ token account.
- `pnl` — khi bán, lãi/lỗ thực hiện của giao dịch đó tính bằng quote asset.
- `from_chain: false` — không đọc được giao dịch kịp thời, nên số liệu là ước lượng.

Lãi và lỗ đến từ giao dịch của từng trade. Mọi bán log PnL, và giao dịch bán làm rỗng vị thế log `Final PnL`, bao gồm phí mạng khi quote là SOL. Rent cho token account của ví không tính lỗ, vì cleanup trả lại. Rent cho account ví không đóng được (ví dụ vault phí creator của pump.fun) thì tính lỗ.

Khi bot dừng, nó in tóm tắt session — các trade, lý do thoát, PnL thực hiện theo quote asset, phí, rent, và vị thế còn lại cho lần chạy sau — và ghi thêm vào `trades/sessions.log`.

## Tham khảo cấu hình

File YAML có comment inline. Các section chính:

- **`private_key`** hoặc **`keystore`** — ví trading: key thô, hoặc đường dẫn đến [encrypted keystore](#encrypted-keystore).
- **`trade`** — `buy_amount` (SOL), slippage, `exit_strategy` (`time_based`, `tp_sl`, `manual`), [`entry`](#migration-entry), [`max_open_positions`](#nhiều-vị-thế-cùng-lúc) và [`extreme_fast_mode`](#extreme-fast-mode).
  - `min_wallet_balance` (SOL, tùy chọn) — dưới mức này bot ngừng mua; vị thế mở vẫn thoát. Mua tiếp khi số dư quay trở lại. Kiểm tra này không làm chậm mua.
- **`priority_fees`** — cố định hoặc động. Dynamic thêm một RPC call, làm chậm mua.
- **`filters`** — `listener_type`, khớp tên và creator (`match_string`, và `bro_address`, ví ký launch), `marry_mode` (chỉ mua, không bán) và `yolo_mode` (tiếp tục trade thay vì dừng sau một coin).
  - `max_token_age` (kiểm tra một lần, giây kể từ khi bot detect coin, không phải tuổi on-chain). Listener chậm để coin cũ đi qua; đặt `age_from: chain` để đếm từ slot coin được tạo. Không thêm RPC call cho mua.
  - `checks` (tùy chọn) — thêm kiểm tra trước khi mua: built-in `mayhem` và `top_holders`, hoặc tự viết. Xem [Pre-buy checks](docs/pre-buy-checks.md).
- **`retries`** — số lần thử submit, và các thời gian chờ sau tạo, sau mua, trước coin tiếp theo.
- **`timing.token_wait_timeout`** — với `yolo_mode: false` bot trade một coin rồi thoát; đây là thời gian chờ coin pass filters. Mặc định 120 giây.
- **`cleanup`** — khi nào đóng token account và lấy lại rent: `disabled`, `on_fail` (sau mua thất bại), `after_sell` (sau khi bán từng coin) hoặc `post_session` (khi session kết thúc).
  - `post_session` đóng account của coin đã trade, sau đó mọi token account trống khác trong ví. Không bao giờ đóng account quote-asset (wSOL, USDC) hoặc coin còn trong file positions.
  - `force_close_with_burn` — burn token còn lại trong account coin đã trade trước khi đóng. `post_session` không burn dưới `exit_strategy: manual` hoặc `marry_mode`, vì các coin này được giữ lại.
  - `burn_given_up_below` (SOL, tùy chọn; cần `after_sell` hoặc `post_session`) — cuối session, burn coin bot bỏ bán nếu giá trị dưới ngưỡng này, đóng account và xóa khỏi file positions. Chỉ coin quote SOL được burn.
  - `with_priority_fee` (mặc định `true`) — gửi đóng và burn với priority fee của bot.
- **`node.max_rps`** — request mỗi giây; khớp với plan provider. Mặc định 25.

### Extreme fast mode

Với `extreme_fast_mode: true`, bot mua số token cố định (`extreme_fast_token_amount`) **không đọc giá trước**. Mua nhanh hơn, nhưng bạn không biết giá mỗi token trước.

Thường thì bot **không gọi RPC** giữa detect coin và gửi mua. Nếu listener không decode đủ thông tin mua cần, bot đọc curve một lần trước:

- `curve_refresh_budget` (giây, mặc định 2.0) — thời gian cho phép đọc curve trước khi bot bỏ qua coin. Tăng để mua nhiều coin hơn trên endpoint chậm; giảm để bỏ qua nhanh hơn.
- `trust_create_event` (mặc định `true`) — đặt `false` để luôn đọc curve trước.

Coin đã graduate trade ở pool: PumpSwap cho pump.fun, Raydium CPMM cho LaunchLab. Mode này bỏ qua coin đó, vì pool buy được size từ pool. Tắt mode thì bot mua ở pool với đúng số lượng cấu hình.

### Migration entry

`trade.entry` quyết định bot mua gì:

- `new_launch` (mặc định) — coin mới, trên bonding curve.
- `migration` — coin khi graduate: coin pump.fun vào PumpSwap pool mới, coin LaunchLab vào Raydium CPMM pool. Coin LaunchLab chuyển sang Raydium AMM v4 **không hỗ trợ**.

```yaml
trade:
  entry: "migration"
  extreme_fast_mode: false   # bắt buộc: pool buy size từ pool
```

Mọi listener platform hỗ trợ đều report migration. Filters, `quote_amounts` và exit strategies hoạt động như launch, trừ:

- `match_string` check metadata on-chain của coin, và `bro_address` là creator mà curve ghi nhận.
- `max_token_age` kiểm tra một lần, đếm từ khi bot detect migration, không phải tạo coin.
- Bot đợi pool mới đọc được, rồi chờ `wait_after_creation` và mua.
- Coin LaunchLab chỉ được mua nếu curve dùng platform config bot trade.

### Nhiều vị thế cùng lúc

Mặc định bot giữ một coin tại một thời điểm. Với `yolo_mode: true`, `trade.max_open_positions` (1–100, mặc định 1) cho phép giữ nhiều hơn:

```yaml
trade:
  max_open_positions: 3
```

Mua vẫn đi từng cái một, và mỗi vị thế chạy exit strategy riêng. Khi mọi slot đã đầy, coin mới chờ trong queue, và `max_token_age` quyết định có còn mua không. Vị thế dưới `exit_strategy: manual` hoặc `marry_mode` không bao giờ bán, nên không chiếm slot. Khi tắt bot, vị thế mở ở lại ví và khôi phục lần chạy sau.

### Vị thế sống sót sau khởi động lại

Bot lưu từng vị thế monitor (`tp_sl` hoặc `time_based`) vào `positions/<tên bot>.json` ngay khi gửi mua, và xóa khi bán. Lần chạy sau nó khôi phục chúng trước khi lấy coin mới, dưới exit strategy hiện tại (không phải `manual` hay `marry_mode`, vốn không bán): `max_hold_time` và `wait_after_buy` đếm từ mua gốc, take profit và stop loss từ entry price. Vị thế `time_based` hết hạn khi bot down sẽ bán ngay.

- **Mua chờ xác nhận (Pending buys).** Mua có kết quả không xác định, sau timeout hoặc crash, lưu là `pending` với signature. Bot tra signature và giữ vị thế theo giao dịch cho thấy, hoặc xóa nếu mua thất bại.
- **Ví quyết định cái còn lại.** Nếu ví không còn coin (đã bán hoặc burn thủ công), vị thế bị xóa, không bán lại. Nếu giữ ít hơn đã mua, bot bán phần còn lại.
- **Vị thế bỏ qua (Given-up positions).** Khi bán hết attempts, vị thế đánh dấu `given_up` với lý do và liệt kê trong tóm tắt session. Nó ở lại file và thử lại lần chạy sau.
- **Ví và platform khác.** Mỗi vị thế ghi ví và platform mua nó. Bot chạy với ví hoặc `platform` khác để nguyên trong file. Không coin nào trong file được mua lại.

Để bot ngừng quản lý coin, dừng bot và xóa entry của coin khỏi file.

File đặt tên theo `name` của bot. Mỗi bot nên có name riêng: bot share name cùng được file riêng và cảnh báo. Nếu đổi tên bot, hãy đổi tên file. Chỉ một process dùng một positions file tại một thời điểm, nên bot có file đang dùng không khởi động. File bot không đọc được được chuyển sang `<name>.json.unreadable`.

### Kiểm tra và đóng vị thế

```bash
pump_bot_positions status bots/bot-sniper-1-geyser.yaml
pump_bot_positions sell-all bots/bot-sniper-1-geyser.yaml
```

- `status` liệt kê mỗi vị thế với venue, số lượng, entry price, giá hiện tại và PnL chưa thực hiện, và đánh dấu pending buys, vị thế given-up và vị thế từ ví/platform khác. Chỉ đọc, nên chạy được khi bot đang chạy và không cần keystore password.
- `sell-all` bán mọi vị thế ví này giữ, trừ pending buys và vị thế từ platform khác, đóng account đã rỗng và xóa khỏi file. Hỏi xác nhận trừ khi pass `--yes`, và không chạy khi bot đang dùng file. Không burn: cái bán không được ở lại ví và trong file, đánh dấu given up. Chạy lại để hoàn thành cái run trước để dang.

Nếu hai bot trong thư mục share name, pass file positions với `--positions`; file bot kia là `positions/<name>@<config file>.json`.

### Encrypted keystore

Thay vì `private_key` thô, bot có thể trade từ encrypted keystore (scrypt và AES-256-GCM), nên key không bao giờ nằm trên disk dạng plain text. Tạo bằng `pump_bot_wallet`:

```bash
pump_bot_wallet create bots/wallet.enc     # keypair mới
pump_bot_wallet import bots/wallet.enc     # key bạn có, nhập tại prompt ẩn
pump_bot_wallet import bots/wallet.enc --keypair-file ~/.config/solana/id.json
pump_bot_wallet show bots/wallet.enc       # in public key
```

Mật khẩu lấy từ `KEYSTORE_PASSWORD`, rồi `PUMPFUN_PASSWORD`, rồi prompt ẩn. Command không đọc `.env`, nên export biến trong shell hoặc dùng prompt. Key không bao giờ lấy làm command-line argument: dùng prompt, `--keypair-file` hoặc `--from-env VAR`. File cũ chỉ thay bằng `--force`. **Backup file và mật khẩu: mất một trong hai là mất ví.**

Sau đó thay `private_key` trong config bot bằng đường dẫn file, và đặt `KEYSTORE_PASSWORD` trong `env_file` của bot:

```yaml
keystore: "./wallet.enc"
```

Đường dẫn relative tìm bên cạnh config bot trước, rồi thư mục chạy bot. Bot unlock file khi khởi động và không start nếu unlock thất bại.

pumpfun-cli và pumpclaw dùng cùng file, nên một ví có thể phục vụ cả ba, ví dụ `keystore: "~/.config/pumpfun-cli/wallet.enc"`. CLI chỉ đọc `PUMPFUN_PASSWORD`, nên ví share hãy đặt biến đó.

### Quote asset không phải SOL

pump.fun hỗ trợ quote asset khác SOL, USDC là đầu tiên. Số lượng dùng đơn vị của asset đó, nên `usdc: 1.0` là 1 USDC và **không** so sánh được với `buy_amount`:

```yaml
trade:
  buy_amount: 0.0001    # coin pair SOL
  quote_amounts:
    usdc: 1.0           # coin pair USDC

filters:
  allowed_quote_mints: ["sol", "usdc"]   # bỏ qua để cho phép mọi quote đã cấu hình
```

Key chấp nhận `sol`, `wsol`, `usdc` hoặc mint base58 thô. Coin có quote asset không có amount ở đây bị bỏ qua, nên không entry nào nghĩa là bot chỉ trade coin pair SOL. Mua coin pair USDC cần USDC trong ví, cộng thêm SOL cho phí và rent token account.

### Launchpad LaunchLab

letsbonk.fun, StonkFun và nhiều launchpad nhỏ chạy trên một program, Raydium LaunchLab; mỗi launchpad là một set *platform configs*. `platform: "launchlab"` mua launch dưới bất kỳ config nào, và `lets_bonk` và `stonk_fun` giữ preset riêng. Để chọn launchpad, liệt kê platform configs của chúng:

```yaml
platform: "launchlab"
launchlab:
  platform_configs:                 # bỏ qua để lấy mọi launchpad
    - "5thqcDwKp5QQ8US4XRMoseGeGbmLKMmoKZmS6zHrQAsA"   # letsbonk.fun
    - "6BwHHDg3u1854jC8PDLXvR4spTcLNaoBxLJNGC4nTESt"   # StonkFun reward coins
```

Trên `lets_bonk` hoặc `stonk_fun` list chỉ thu hẹp preset. Không có list thì listener thấy mọi trade trên program, không chỉ launch. `trades/trades.log` ghi platform config của từng coin. Chỉ curve constant-product được mua; fixed-price và linear launch bị bỏ qua.

### StonkFun

Coin StonkFun là Raydium LaunchLab pool, và đa số pair với tokenized stocks (xStocks) thay vì SOL. Để mua, thêm mint của stock vào `quote_amounts` với amount theo đơn vị của nó và giữ asset đó trong ví; bán trả về asset đó. Không entry thì bot chỉ mua coin StonkFun pair SOL.

Coin *Reward* tính phí chuyển Token-2022 1% hoặc 3% mỗi transfer, cả mua lẫn bán. Bot set slippage limit net của phí đó và phí curve. Đặt `filters.max_transfer_fee_bps` để bỏ qua coin trên mức phí (`0` chỉ giữ coin chuẩn). Cách LaunchLab định giá và settle trade xem [docs/launchlab-protocol.md](docs/launchlab-protocol.md).

## Smart Money Copy Trading

Bot có chiến lược `smart_money_copy`: theo dõi các **proven wallet** (ví đã chứng minh lời nhuận trên pump.fun qua dữ liệu lịch sử), mua ngay khi chúng mua coin mới, và thoát theo TP/SL hoặc thời gian cố định.

### Cách hoạt động

1. Bot nạp danh sách ví từ `smart_money_wallets.txt` (mỗi dòng một địa chỉ base58).
2. Auto-discover thêm ví từ leaderboard API (mặc định 3ws) mỗi `refresh_seconds`.
3. Tính điểm cho mỗi ví qua `compute_wallet_score()` (win rate, PnL, số giao dịch, tuổi ví) và giữ top-N (`top`) có điểm ≥ `min_score`.
4. Lắng nghe WSS cho transaction mua từ các ví proven; khi phát hiện, bot mua cùng số lượng (`trade.buy_amount`) với slippage đã cấu hình.
5. Mỗi vị thế được quản lý bởi `PositionManager` với exit strategy `tp_sl` hoặc `time_based`; tuân theo `max_open_positions` và `smart_money_min_liquidity_sol`.

### Cấu hình mẫu

Xem `bots/bot-smart-money-copy.yaml` (ví dụ: TP 100%, SL 30%, Hold 60s, top 50, min_score 50, min_liquidity 2.0 SOL, max_open_positions 10).

### File proven wallet

`bots/smart_money_wallets.txt` chứa một địa chỉ ví mỗi dòng. Bạn có thể thay bằng danh sách ví riêng từ leaderboard copypumpfun.com hoặc nguồn khác. **Không bao giờ lưu private key trong file này.**

### Backtest

Chạy grid search TP/SL/hold trên dữ liệu ghi sẵn (`rec_*.jsonl`) bằng `tools/backtest_grid.py`. Kết quả backtest trên dữ liệu cũ không garantí lợi nhuận tương lai.

## Cookbook

[`cookbook/`](cookbook/) có một script cho từng việc bạn muốn làm. Mỗi script chạy độc lập với `uv run <path>`, đọc `.env` trực tiếp, không cần bot config. [`cookbook/README.md`](cookbook/README.md) là mục lục:

| Thư mục | Nội dung |
|---|---|
| `cookbook/pumpfun/listen/` | Mỗi script một phương pháp detect — `logs`, `blocks`, `geyser`, `shreds` — cộng theo dõi ví |
| `cookbook/pumpfun/read/` | Giá, trạng thái curve, tiến độ graduate, derive address |
| `cookbook/pumpfun/trade/` | Mua, bán, tạo, và hai biến thể sniping |
| `cookbook/pumpfun/graduation/` | Coin sắp graduate, và migration sang PumpSwap |
| `cookbook/pumpfun/decode/` | Dữ liệu account và transaction, đối chiếu fixture committed |
| `cookbook/solana/` | Cơ bản level chain: balance, trạng thái tx, Anchor discriminator |
| `cookbook/pumpswap/` | Khám phá pool và mua/bán thủ công trên AMM |
| `cookbook/letsbonk/` | Exact-in / exact-out mua bán trên letsbonk.fun |
| `cookbook/stonkfun/` | Coin StonkFun mới qua Geyser và `blockSubscribe`, trạng thái pool, mua bán mọi quote asset |
| `cookbook/legacy/` | Instruction pump.fun đã không dùng nữa |

Để bắt đầu:

```bash
uv run cookbook/solana/solana_read_balances.py               # bạn đang giữ gì
uv run cookbook/pumpfun/read/pumpfun_read_price.py <CURVE>   # giá bao nhiêu
uv run cookbook/pumpfun/trade/pumpfun_buy_token.py <MINT> --dry-run
```

Script trade gửi transaction thật; đọc docstring của script trước khi chạy. Script decode chạy không tham số, với fixture bên cạnh.

Hướng dẫn liên quan: [Lắng nghe migration pump.fun](https://docs.chainstack.com/docs/solana-listening-to-pumpfun-migrations-to-raydium?utm_source=github&utm_medium=referral&utm_campaign=pumpfun-bonkfun-bot) · [Sniping chỉ với logsSubscribe](https://docs.chainstack.com/docs/solana-listening-to-pumpfun-token-mint-using-only-logssubscribe?utm_source=github&utm_medium=referral&utm_campaign=pumpfun-bonkfun-bot)

## Health check server

Khi `health.port` > 0 trong config bot, bot khởi động HTTP server lắng nghe trên `127.0.0.1` với hai endpoint:

- `GET /health` — trả về `{"status":"ok"}` nếu bot đang chạy.
- `GET /status` — trả về tóm tắt bot (tên, platform, listener, vị thế mở, trade gần đây).

Không Secret (private key, endpoint API key) không bao giờ xuất hiện trong phản hồi.

## Regression checks

`tests/regression/` có một script offline cho mỗi bug đã fix, mỗi script ghi tên bug trong docstring. Chúng không di chuyển tiền. Chạy sau mọi thay đổi `src/`, và sau khi pump.fun upgrade program:

```bash
uv run tests/regression/run_all.py                      # toàn bộ
uv run tests/regression/verify_trader_settings_wiring.py
uv run tests/regression/verify_smart_money_history.py
uv run tests/regression/verify_smart_money_mako.py
uv run tests/regression/verify_collect_mako.py
uv run tests/regression/verify_smart_money_live_quotes.py
uv run tests/regression/verify_bitquery_historical_data.py
uv run tests/regression/verify_v2_account_layout.py     # layout account, PDA, encoding
uv run tests/regression/verify_curve_account_sizes.py   # curve 125/151/256-byte đều decode
uv run tests/regression/verify_tx_status_checks.py      # mọi path đọc meta.err
```

## Development tools

`tools/` chứa script dùng để test bot. Chúng import `src/`, và một số dùng tiền thật, nên đọc docstring module trước. Tải lịch sử Pump.fun từ Bitquery để backtest: [Historical data](docs/historical-data.md).

```bash
uv run tools/simulate_v2_trades.py <MINT>    # simulation mainnet, không di chuyển tiền
uv run tools/simulate_bot_buy_path.py        # buy path của bot với coin mới, không di chuyển tiền
uv run tools/compare_listeners.py            # đua listener pump.fun với nhau
uv run tools/compare_migration_listeners.py  # đua 2 phương pháp detect migration
uv run tools/cleanup_accounts.py <MINT>      # đóng token account thừa — submit transaction
uv run tools/launchlab_create_coin.py --platform-config <ADDRESS>  # LaunchLab launch trên local validator (surfpool)
uv run tools/live_v2_round_trip.py --yes     # buy_v2 + sell_v2 thật — CHI TIỀN THẬT
uv run tools/live_listener_matrix.py --yes   # round trip thật per listener — CHI TIỀN THẬT
uv run tools/backtest_grid.py                # grid search TP/SL/hold trên dữ liệu JSONL
uv run tools/smart_money_mako.py             # backtest smart-money copy vs leaderboard 3ws
uv run tools/collect_mako.py                 # thu thập trade SOL-quoted pump.fun từ WSS công khai
uv run tools/download_bitquery_pumpfun.py    # tải lịch sử pump.fun từ Bitquery
uv run tools/overnight_backtest.py           # backtest qua đêm trên dữ liệu đã thu thập
```

## Thông lượng và giới hạn rate

Mọi node provider có giới hạn riêng: method khả dụng, request mỗi giây, cap plan. Kiểm tra trước khi chạy bot; endpoint RPC công cộng **sẽ không** theo kịp. Với Chainstack, xem [hướng dẫn throughput](https://docs.chainstack.com/docs/limits?utm_source=github&utm_medium=referral&utm_campaign=pumpfun-bonkfun-bot).

Bot tự giới hạn rate request tại `node.max_rps` (mặc định 25), cho phép burst ngắn, và retry HTTP 429 với exponential backoff.

Không provider nào serve `getProgramAccounts` trên toàn pump.fun program nữa; nó sở hữu quá nhiều account. Dùng filtered subscription thay thế, như `cookbook/pumpfun/graduation/pumpfun_watch_graduating_programsubscribe.py` làm.

Để thực thi nhanh hơn, Chainstack Global Node với add-on [Warp transactions](https://docs.chainstack.com/docs/warp-transactions?utm_source=github&utm_medium=referral&utm_campaign=pumpfun-bonkfun-bot) gửi transaction qua relay staked của bloXroute, và Chainstack cung cấp [Yellowstone gRPC Geyser plugin](https://docs.chainstack.com/docs/yellowstone-grpc-geyser-plugin?utm_source=github&utm_medium=referral&utm_campaign=pumpfun-bonkfun-bot) để stream update.

## IDLs

IDL trong [`idl/`](idl/) là vendored; **đừng sửa tay**.

- `pump_fun_idl.json`, `pump_swap_idl.json`, `pump_fees.json` — `pump.json`, `pump_amm.json` và `pump_fees.json` từ [pump-fun/pump-public-docs](https://github.com/pump-fun/pump-public-docs), upstream commit `8109141`. Để refresh, copy đè và ghi upstream commit trong commit message.
- `raydium_launchlab_idl.json` — IDL account on-chain của LaunchLab.
- `raydium_cpmm_idl.json` — `raydium_cpmm/raydium_cp_swap.json` từ [raydium-io/raydium-idl](https://github.com/raydium-io/raydium-idl), commit `e7e0c96`; chỉ dùng để đặt tên lỗi Raydium CPMM.

Danh sách account `buy_v2` / `sell_v2` trong IDL là đầy đủ. Danh sách **legacy** `buy` / `sell` thiếu account program yêu cầu, nên check bất cứ thứ gì ngoài v2 với transaction thành công gần đây. [docs/pumpfun-protocol.md](docs/pumpfun-protocol.md) bao gồm chi tiết protocol: layout account, quote mint và fee recipient.

## Đóng góp

Maintainers liệt kê trong [MAINTAINERS.md](MAINTAINERS.md). Mở issue cho feedback hoặc bug.

Lint và format **chỉ file bạn thay đổi**; repo có backlog lỗi `ruff` cũ. `uv sync` cài `ruff`.

```bash
uv run ruff check --fix path/to/changed.py
uv run ruff format path/to/changed.py
```

Test thay đổi bằng cookbook script trước khi chạy bot với tiền thật.
