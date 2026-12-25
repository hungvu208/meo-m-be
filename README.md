# Discord YouTube Music Bot

Bot Discord viết bằng Python (`discord.py` + `yt-dlp` + `FFmpeg`) giúp **tìm kiếm link trên YouTube** và **phát nhạc trực tiếp trong kênh thoại (Voice Channel)**.

## Tính năng chính

- **Tìm link & chọn bài (`/search` hoặc `!search`)**: Tìm top 5 video YouTube theo từ khóa, hiển thị kèm **link YouTube trực tiếp**, thời lượng, tên kênh và menu dropdown để bấm chọn phát ngay.
- **Phát nhạc linh hoạt (`/play` hoặc `!play`)**: Hỗ trợ nhập tên bài hát (tự động tìm bài khớp nhất kèm link YouTube), dán link video YouTube, hoặc dán link YouTube Playlist.
- **Điều khiển trực quan**: Embed "Đang phát" đi kèm các nút bấm (Tạm dừng/Tiếp tục, Bỏ qua, Lặp lại, Dừng) và **thanh âm lượng chung** ngay bên dưới (`🔇`, `◀️ -10%`, `%` tùy chọn, `▶️ +10%`) để mọi người trong kênh thoại nghe cùng một mức âm lượng.
- **Hàng đợi đầy đủ**: `/queue`, `/nowplaying`, `/skip`, `/pause`, `/resume`, `/stop`, `/loop` (`off` / `track` / `queue`), `/volume` (0–200%), `/remove`, `/clear`, `/leave`.
- **Tự động dọn dẹp**: Tự rời phòng khi không còn ai trong kênh thoại hoặc khi rảnh quá thời gian cấu hình.
- **Sẵn FFmpeg**: Tự động dùng FFmpeg đi kèm (`imageio-ffmpeg`), không cần cài FFmpeg thủ công vào PATH.

---

## Hướng dẫn cài đặt & chạy bot

### 1. Tạo Bot trên Discord Developer Portal

1. Truy cập [Discord Developer Portal](https://discord.com/developers/applications) → **New Application** → đặt tên cho bot.
2. Vào mục **Bot**:
   - Nhấn **Reset Token** để lấy `DISCORD_TOKEN` (giữ bí mật, không chia sẻ lên mạng).
   - Bật **Message Content Intent** (để dùng lệnh prefix như `!play`, `!search`).
3. Vào mục **OAuth2 → URL Generator**:
   - **Scopes**: tích `bot` và `applications.commands`.
   - **Bot Permissions**: tích `Send Messages`, `Embed Links`, `Read Message History`, `Connect`, `Speak`, `Use Voice Activity`.
   - Mở URL vừa tạo để mời bot vào server Discord của bạn.

### 2. Cấu hình biến môi trường

Sao chép file `.env.example` thành `.env` và điền `DISCORD_TOKEN`:

```powershell
Copy-Item .env.example .env
```

Mở `.env` và thay `your_discord_bot_token_here` bằng token bot của bạn.
*(Mẹo: Nếu muốn các lệnh `/` hiện ngay lập tức trong server test, hãy điền `GUILD_ID` là ID server Discord của bạn.)*

### 3. Cài đặt thư viện (nếu chưa cài)

Môi trường ảo `.venv` đã được tạo sẵn trong thư mục dự án. Nếu cần cài lại trên máy khác:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 4. Chạy bot

```powershell
.\.venv\Scripts\python.exe bot.py
```

### 5. Chạy bằng Docker (tùy chọn)

Đã có sẵn `Dockerfile`, `.dockerignore` và `compose.yaml` (cài sẵn `ffmpeg`, `libopus0`, `deno`, chạy với user không phải root).

1. Tạo file `.env` từ `.env.example` và điền `DISCORD_TOKEN`:
   ```bash
   cp .env.example .env
   ```
2. Build và chạy bằng Docker Compose:
   ```bash
   docker compose up -d --build
   ```
   Xem log:
   ```bash
   docker compose logs -f
   ```
   Hoặc chạy trực tiếp bằng `docker`:
   ```bash
   docker build -t meo-m-be .
   docker run -d --name meo-m-be --restart unless-stopped --init --env-file .env meo-m-be
   ```

> **Dùng `cookies.txt` với Docker:** Tạo sẵn file `cookies.txt` ở thư mục gốc rồi bỏ comment phần `volumes` và `environment` trong `compose.yaml` (hoặc thêm `-v "$(pwd)/cookies.txt:/app/cookies.txt:ro" -e YTDLP_COOKIES_FILE=/app/cookies.txt` khi chạy `docker run`). Không dùng `YTDLP_COOKIES_FROM_BROWSER` bên trong container vì container không có trình duyệt.

---

## Danh sách lệnh

Hỗ trợ cả **Slash Command (`/`)** lẫn **Prefix Command (`!`)**:

| Lệnh | Bí danh | Mô tả |
| :--- | :--- | :--- |
| `/search <từ khóa>` | `!s`, `!find`, `!tim` | Tìm 5 kết quả trên YouTube kèm link và menu chọn bài để phát |
| `/play <tên hoặc link>` | `!p` | Phát nhạc theo từ khóa, link YouTube hoặc YouTube Playlist |
| `/pause` | | Tạm dừng nhạc |
| `/resume` | | Tiếp tục phát nhạc |
| `/skip` | `!sk`, `!next` | Bỏ qua bài đang phát |
| `/stop` | | Dừng phát và xóa hàng đợi |
| `/queue` | `!q` | Xem danh sách bài chờ phát |
| `/nowplaying` | `!np` | Xem bài đang phát và link YouTube |
| `/loop [off\|track\|queue]` | | Chuyển chế độ lặp lại |
| `/volume <0-200>` | `!vol` | Chỉnh âm lượng (%) |
| `/remove <số thứ tự>` | `!rm` | Xóa 1 bài khỏi hàng đợi |
| `/clear` | | Xóa toàn bộ hàng đợi |
| `/leave` | `!dc`, `!disconnect` | Cho bot rời kênh thoại |

---

## Dùng tài khoản YouTube / YouTube Premium (tuỳ chọn)

Bot hỗ trợ dùng cookie tài khoản YouTube của bạn để phát các video **yêu cầu YouTube Premium** (nhạc YouTube Music/Premium audio, video giới hạn độ tuổi hoặc video hội viên):

1. Cài extension **Get cookies.txt LOCALLY** trên Chrome/Edge/Brave.
2. Mở `https://www.youtube.com` đã đăng nhập tài khoản YouTube Premium của bạn → bấm vào extension → **Export** ra file `cookies.txt` và lưu vào thư mục `e:\Documents\bot\cookies.txt`.
3. Mở file `.env` và điền:
   ```env
   YTDLP_COOKIES_FILE=cookies.txt
   ```
   *(Hoặc nếu dùng Firefox, có thể điền `YTDLP_COOKIES_FROM_BROWSER=firefox` thay cho file `cookies.txt`.)*
4. Khởi động lại bot.

> **Lưu ý:**
> - **Không chia sẻ** file `cookies.txt` cho người khác (file đã được thêm sẵn vào `.gitignore`).
> - Các bộ phim thuê/mua có mã hóa **DRM (Widevine)** sẽ không thể trích xuất bằng `yt-dlp`, còn nhạc/video YouTube Premium, giới hạn độ tuổi và hội viên đều hoạt động.

---

## Xử lý sự cố thường gặp

- **YouTube báo lỗi `Sign in to confirm you're not a bot`**: Xuất file `cookies.txt` từ trình duyệt (dùng extension *Get cookies.txt LOCALLY*), lưu vào thư mục dự án và đặt `YTDLP_COOKIES_FILE=cookies.txt` trong `.env`.
- **Slash command `/` chưa hiện ngay**: Slash command toàn cục của Discord có thể mất vài phút để đồng bộ; hãy điền `GUILD_ID` vào `.env` để đồng bộ tức thì trong server của bạn.
- **YouTube thay đổi API gây lỗi phát**: Cập nhật `yt-dlp` bản mới nhất bằng lệnh:
  ```powershell
  .\.venv\Scripts\python.exe -m pip install -U yt-dlp
  ```
