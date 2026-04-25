# Android Backup CLI + VPS Receiver

Project này có 2 phần:

- `android-backup.exe`: CLI Windows đọc file từ điện thoại Android qua MTP/USB, copy vào một thư mục trên PC, rồi upload lên VPS.
- `server/`: API nhận backup chạy Docker trên VPS `85.17.244.13`.

## Giới hạn quan trọng

Kết nối MTP bình thường chỉ đọc được các file người dùng thấy trong bộ nhớ máy, ví dụ `DCIM`, `Pictures`, `Movies`, `Download`, `Documents`, `Music`, và một số thư mục media của app. Nó không đọc được private app data, SMS, danh bạ nội bộ, dữ liệu ngân hàng, dữ liệu app bị khóa sandbox. Những phần đó cần export riêng, đồng bộ cloud chính chủ, ADB/debug, hoặc root.

## Cài receiver trên VPS

SSH vào VPS, copy project này lên máy chủ, rồi chạy:

```bash
cd server
docker compose up -d --build
```

Đổi token trong `server/docker-compose.yml` trước khi chạy:

```yaml
BACKUP_TOKEN: "doi-token-nay"
```

Mở firewall/security group cho port `8050` nếu cần. App trong container vẫn nghe `8080`, nhưng Docker publish ra ngoài bằng port `8050`. Kiểm tra:

```bash
curl http://85.17.244.13:8050/health
```

Dữ liệu sẽ nằm ở `server/data/<backup-id>/files` trên VPS.

## Build EXE trên Windows

Trong thư mục project:

```powershell
.\build.ps1
```

File xuất ra:

```powershell
dist\android-backup.exe
```

## Dùng EXE tối giản

Cắm điện thoại, mở khóa màn hình, chọn `File transfer / MTP` trên Android.

Mở trực tiếp:

```powershell
dist\android-backup.exe
```

Ứng dụng sẽ mở cửa sổ chọn thư mục sao lưu. Sau đó CLI chỉ hiện tiến độ dạng phần trăm.

Liệt kê thiết bị:

```powershell
dist\android-backup.exe list
```

Nếu muốn truyền sẵn thư mục, không mở cửa sổ chọn:

```powershell
dist\android-backup.exe backup --dest D:\PhoneBackups --server http://85.17.244.13:8050 --token doi-token-nay
```

Chỉ copy về PC, không upload:

```powershell
dist\android-backup.exe backup --dest D:\PhoneBackups --no-upload
```

Copy toàn bộ các thư mục cấp cao nhất trong bộ nhớ điện thoại:

```powershell
dist\android-backup.exe backup --dest D:\PhoneBackups --all --token doi-token-nay
```

Chỉ lấy một vài thư mục:

```powershell
dist\android-backup.exe backup --dest D:\PhoneBackups --source DCIM --source Download --source Pictures --token doi-token-nay
```

Upload lại một folder đã copy sẵn:

```powershell
dist\android-backup.exe upload-existing D:\PhoneBackups\20260425-101500-MyPhone --token doi-token-nay
```

Có thể dùng biến môi trường để khỏi nhập token:

```powershell
$env:BACKUP_TOKEN="doi-token-nay"
$env:BACKUP_SERVER_URL="http://85.17.244.13:8050"
dist\android-backup.exe backup --dest D:\PhoneBackups
```

Nếu không truyền `--token`, client dùng token mặc định `doi-token-nay`, khớp với `server/docker-compose.yml` ban đầu.

## Gợi ý vận hành

- Nếu máy không thấy điện thoại, đổi chế độ USB sang `File transfer / MTP`, mở khóa điện thoại, và thử lệnh `list`.
- Backup lớn nên dùng `--show-shell-ui` để Windows hiện hộp thoại copy, dễ theo dõi tiến độ.
- Mỗi lần backup tạo một thư mục timestamp riêng nên không ghi đè backup cũ.
- Nếu muốn chạy receiver sau reverse proxy HTTPS, trỏ `--server` tới URL HTTPS đó.
- Nếu mở port public, nên dùng token mạnh và nên đặt sau HTTPS reverse proxy như Caddy/Nginx.
