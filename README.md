# Discord YouTube Music Bot

Bot Discord viết bằng Python (`discord.py` + `yt-dlp` + `FFmpeg` + `Deno`) giúp **tìm kiếm link trên YouTube** và **phát nhạc trực tiếp trong kênh thoại (Voice Channel)**, hỗ trợ chạy trực tiếp hoặc đóng gói bằng **Docker**.

## Tính năng chính

- **Tìm link & chọn bài (`/search` hoặc `!search`)**: Tìm top 5 video YouTube theo từ khóa, hiển thị kèm **link YouTube trực tiếp**, thời lượng, tên kênh và menu dropdown để chọn phát ngay.
- **Phát nhạc linh hoạt (`/play` hoặc `!play`)**: Hỗ trợ nhập tên bài hát (tự chọn bài khớp nhất qua `youtubei` kèm cache), dán link video YouTube, hoặc dán link YouTube Playlist.
- **Điều khiển trực quan (thuần Discord)**: Embed **Đang phát nhạc** đi kèm 2 hàng nút bấm (8 nút):
  - **Hàng 1:** `⏸️ Tạm dừng/Tiếp tục`, `⏭️ Bỏ qua`, `🔁 Lặp lại`, `⏹️ Dừng`
  - **Hàng 2 (âm lượng chung cả phòng 0–200%):** `🔇/🔊` (tắt/bật tiếng nhớ mức cũ), `◀️ -10%`, `🔉 50%` (mở hộp nhập `%` chính xác), `▶️ +10%`
- **Hàng đợi đầy đủ**: `/queue`, `/nowplaying`, `/skip`, `/pause`, `/resume`, `/stop`, `/loop` (`off` / `track` / `queue`), `/volume` (0–200%), `/remove`, `/clear`, `/leave`.
- **Tự động dọn dẹp & cảnh báo rõ ràng**: Tự rời kênh khi không còn người nghe hoặc rảnh quá thời gian cấu hình; báo lỗi `ephemeral` và ghi log `WARNING` khi bot thiếu quyền gửi bảng điều khiển vào kênh.
- **Tối ưu phát nhạc**: Ưu tiên `ffmpeg` hệ thống (trong Docker) hoặc `imageio-ffmpeg` (chạy trực tiếp), kèm `deno` JS runtime và bản vá tương thích **DAVE E2EE** (`music/dave_patch.py`).

---

## 1. Tạo Bot trên Discord Developer Portal

1. Truy cập [Discord Developer Portal](https://discord.com/developers/applications) → **New Application** → đặt tên cho bot.
2. Vào mục **Bot**:
   - Nhấn **Reset Token** để lấy `DISCORD_TOKEN` (giữ bí mật, không commit lên Git).
   - Bật **Message Content Intent** (để dùng lệnh prefix như `!play`, `!search`).
3. Vào mục **OAuth2 → URL Generator**:
   - **Scopes**: tích `bot` và `applications.commands`.
   - **Bot Permissions**: tích `View Channel`, `Send Messages`, `Embed Links`, `Read Message History`, `Connect`, `Speak`, `Use Voice Activity`.
   - Mở URL vừa tạo để mời bot vào server Discord của bạn.

> **Lưu ý về quyền từng kênh:** Nếu bot thiếu `Send Messages` hoặc `Embed Links` ở một kênh riêng lẻ (dù vẫn chạy được `/play`), bot sẽ **không gửi được** embed `🎵 Đang phát nhạc` kèm 8 nút điều khiển vào kênh đó.

---

## 2. Cấu hình biến môi trường (`.env`)

Sao chép file mẫu `.env.example` thành `.env`:

```bash
# Linux / macOS
cp .env.example .env
```

```powershell
# Windows (PowerShell)
Copy-Item .env.example .env
```

| Biến | Bắt buộc | Mặc định | Mô tả |
| :--- | :---: | :--- | :--- |
| `DISCORD_TOKEN` | Có | — | Token bot từ Discord Developer Portal |
| `COMMAND_PREFIX` | Không | `!` | Prefix cho lệnh tin nhắn thường |
| `GUILD_ID` | Không | *(trống)* | Điền ID server để đồng bộ lệnh `/` tức thì cho **riêng server đó** (hợp dev/test). **Để trống** nếu muốn dùng ở nhiều server (global, có thể mất vài phút–1 giờ để Discord cập nhật) |
| `MAX_PLAYLIST_ITEMS` | Không | `50` | Số bài tối đa tải từ 1 YouTube Playlist |
| `IDLE_TIMEOUT_SECONDS` | Không | `180` | Tự rời kênh thoại sau bao nhiêu giây không phát nhạc |
| `FFMPEG_PATH` | Không | *(trống)* | Đường dẫn FFmpeg riêng nếu muốn ghi đè |
| `YTDLP_COOKIES_FILE` | Không | *(trống)* | Đường dẫn tới `cookies.txt` (xem mục [Cookie YouTube](#6-dùng-cookie-youtube-tùy-chọn)) |
| `YTDLP_COOKIES_FROM_BROWSER` | Không | *(trống)* | Đọc cookie từ trình duyệt (`firefox`, `edge`, `chrome`…) — **không dùng trong Docker** |
| `LOG_LEVEL` | Không | `INFO` | Mức log (`DEBUG`, `INFO`, `WARNING`, `ERROR`). Nên để `INFO` khi chạy thường để tránh spam heartbeat voice |

---

## 3. Chạy bằng Docker (khuyên dùng)

Docker image (`python:3.12-slim`) đã cài sẵn `ffmpeg`, `libopus0`, `ca-certificates`, `deno` và chạy với user không phải root (`botuser`, UID/GID `1000`). Log được ghi ra `stdout/stderr` kèm xoay vòng (`10m × 3` trong `compose.yaml`).

> Nếu bạn đang ở nhánh chưa merge `docker-support`, cần có `Dockerfile`, `.dockerignore` và `compose.yaml` trước khi build.

### Cách A: Docker Compose

```bash
# Build và chạy nền
docker compose up -d --build

# Xem log live
docker compose logs -f --tail 50

# Dừng và gỡ container
docker compose down
```

### Cách B: Docker CLI trực tiếp

```bash
# Build image
docker build -t meo-m-be-bot .

# Chạy container nền
docker run -d \
  --name meo-m-be-bot-1 \
  --restart unless-stopped \
  --init \
  --env-file .env \
  meo-m-be-bot

# Xem log live
docker logs -f --tail 50 meo-m-be-bot-1
```

### Dùng `cookies.txt` với Docker (tùy chọn)

Tạo sẵn file `cookies.txt` ở thư mục gốc rồi bỏ comment phần `volumes` và `environment` trong `compose.yaml` *(tránh mount khi file chưa tồn tại vì Docker sẽ tạo một thư mục rỗng tên `cookies.txt`)*.

Với Docker CLI trực tiếp, thêm 2 cờ:

```bash
-v "$(pwd)/cookies.txt:/app/cookies.txt:ro" -e YTDLP_COOKIES_FILE=/app/cookies.txt
```

---

## 4. Chạy trực tiếp bằng Python (không dùng Docker)

Yêu cầu Python 3.12+ (trên Linux cần cài thêm `libopus0` và `ffmpeg`; trên Windows có thể dùng `imageio-ffmpeg` đi kèm).

```bash
# Linux / macOS
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python bot.py
```

```powershell
# Windows (PowerShell)
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe bot.py
```

---

## 5. Chạy unit test (offline, không cần Discord)

Bộ test `tests/test_music.py` chạy hoàn toàn bằng mock (không dùng `.env`, không kết nối Discord thật).

```bash
# Chạy bằng image Docker đã build (mount tests/ read-only vì .dockerignore loại tests/)
docker run --rm -v "$(pwd)/tests:/app/tests:ro" meo-m-be-bot python -m unittest discover -s tests -v

# Hoặc chạy trực tiếp bằng .venv
.venv/bin/python -m unittest discover -s tests -v
```

---

## 6. Dùng cookie YouTube (tùy chọn)

**Mặc định không cần cookie.** Với IP dân cư (máy chủ chạy tại nhà), bot thường phát ổn định mà không cần đăng nhập. Hơn nữa, trong `music/youtube.py`, khi **không có cookie**, bot dùng đường trích xuất nhanh (`visionos` + `player_skip: ["js"]`, nhanh hơn khoảng 3–4×).

Chỉ cần dùng `cookies.txt` khi:
- YouTube báo lỗi `Sign in to confirm you're not a bot` (thường gặp trên VPS/cloud hoặc bị rate-limit).
- Cần phát video **giới hạn độ tuổi**, **hội viên (Members-only)**, hoặc nội dung **YouTube Premium**.

Cách cấu hình:
1. Cài extension **Get cookies.txt LOCALLY** trên trình duyệt (khuyên dùng **tài khoản Google phụ**).
2. Mở `https://www.youtube.com` đã đăng nhập → **Export** ra file `cookies.txt` đặt ở thư mục gốc dự án.
3. Đặt trong `.env`:
   ```env
   YTDLP_COOKIES_FILE=cookies.txt
   ```
   *(Nếu chạy trực tiếp trên Linux/Windows với Firefox, có thể dùng `YTDLP_COOKIES_FROM_BROWSER=firefox`; không dùng tùy chọn này trong Docker.)*
4. Khởi động lại bot.

> **Lưu ý bảo mật:**
> - **Không chia sẻ/commit** `cookies.txt` (đã có sẵn trong `.gitignore` và `.dockerignore`).
> - Nội dung phim thuê/mua có mã hóa **DRM (Widevine)** không thể trích xuất bằng `yt-dlp`.

---

## 7. Danh sách lệnh

Hỗ trợ cả **Slash Command (`/`)** lẫn **Prefix Command (`!`)**:

| Lệnh | Bí danh | Mô tả |
| :--- | :--- | :--- |
| `/search <từ khóa>` | `!s`, `!find`, `!tim` | Tìm 5 kết quả trên YouTube kèm link và menu chọn bài để phát |
| `/play <tên hoặc link>` | `!p`, `!phat` | Phát nhạc theo từ khóa, link YouTube hoặc YouTube Playlist |
| `/pause` | | Tạm dừng nhạc |
| `/resume` | | Tiếp tục phát nhạc |
| `/skip` | `!sk`, `!next` | Bỏ qua bài đang phát |
| `/stop` | | Dừng phát và xóa hàng đợi |
| `/queue` | `!q` | Xem danh sách bài chờ phát |
| `/nowplaying` | `!np` | Xem bài đang phát, link YouTube và bảng điều khiển |
| `/loop [off\|track\|queue]` | | Chuyển chế độ lặp lại |
| `/volume <0-200>` | `!vol` | Chỉnh âm lượng chung (%) |
| `/remove <số thứ tự>` | `!rm` | Xóa 1 bài khỏi hàng đợi |
| `/clear` | | Xóa toàn bộ hàng đợi (giữ nguyên bài đang phát) |
| `/leave` | `!dc`, `!disconnect` | Cho bot rời kênh thoại |

---

## 8. Xử lý sự cố thường gặp

- **Chỉ thấy `🔎 Tìm thấy: ...`, không thấy embed `🎵 Đang phát nhạc` và 8 nút:**
  - `/play` gửi `🔎 Tìm thấy` qua interaction webhook, còn embed + 8 nút được gửi trực tiếp bằng `channel.send(...)` nên cần quyền `View Channel`, `Send Messages`, `Embed Links`, `Read Message History` ở đúng kênh đó.
  - Kiểm tra log container xem có dòng `WARNING | music.player | Missing permissions sending Now Playing message` không, sau đó cấp lại quyền cho role của bot trong kênh. (Lệnh `/nowplaying` vẫn hiện vì gửi qua interaction webhook.)
- **YouTube báo lỗi `Sign in to confirm you're not a bot`:** Xuất `cookies.txt` và đặt `YTDLP_COOKIES_FILE=cookies.txt` (xem mục [Cookie YouTube](#6-dùng-cookie-youtube-tùy-chọn)).
- **Slash command `/` chưa hiện ngay hoặc bị nhân đôi:**
  - Nếu để trống `GUILD_ID`, Discord có thể mất vài phút–1 giờ để đồng bộ toàn cục.
  - Nếu trước đó từng chạy có `GUILD_ID` rồi xóa đi để chuyển sang global, server cũ có thể hiện **2 bộ lệnh trùng nhau** cho tới khi xóa guild commands cũ 1 lần.
- **Bot vào kênh thoại, vòng xanh sáng nhưng không có tiếng:** Đảm bảo môi trường có `libopus0` (đã cài sẵn trong `Dockerfile`) và log khởi động có dòng `Applied DAVE 0.2.x transition compatibility patch for discord.py.`
- **YouTube thay đổi API gây lỗi phát:** Cập nhật `yt-dlp` bản mới nhất:
  - **Docker** *(bắt buộc thêm `--no-cache` để Docker không dùng lại layer `pip install` cũ)*:
    ```bash
    # Docker Compose
    docker compose build --no-cache && docker compose up -d

    # Docker trực tiếp
    docker build --no-cache -t meo-m-be-bot .
    docker rm -f meo-m-be-bot-1
    docker run -d --name meo-m-be-bot-1 --restart unless-stopped --init --env-file .env meo-m-be-bot
    ```
    *(Tránh chạy `docker exec ... pip install -U yt-dlp` vì thay đổi sẽ mất khi tạo lại container.)*
  - **Chạy trực tiếp (`.venv`):**
    ```bash
    # Linux / macOS
    .venv/bin/pip install -U yt-dlp
    ```
    ```powershell
    # Windows (PowerShell)
    .\.venv\Scripts\python.exe -m pip install -U yt-dlp
    ```
