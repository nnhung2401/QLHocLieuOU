# Quản Lý Học Liệu Số

Các công nghệ lập trình hiện đại — CS2401

Django, Django REST Framework, MySQL, OAuth2 PKCE và React Native JavaScript với Expo. Hệ thống hỗ trợ tài khoản, học liệu, lớp học, trao đổi, bài kiểm tra có lưu nháp, tiến độ, thanh toán thử nghiệm và thống kê trong Django Admin. Chart.js 4.5.1 dùng bản lưu tại [static](backend/learning/static/learning/Chart-LICENSE.md).

## Backend

Chuẩn bị Python tương thích Django 6.1, MySQL 8.4 hỗ trợ TLS và Node.js tương thích Expo SDK 58. Từ thư mục gốc trên Windows PowerShell, tạo môi trường riêng.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
```

Tạo schema MySQL rỗng dùng utf8mb4, tài khoản phát triển riêng và chuẩn bị đường dẫn chứng chỉ CA. Xem [.env.example](.env.example). Đặt biến backend trong môi trường tiến trình trước khi chạy Django. Dự án không tự nạp tệp .env cho backend. Dùng khóa Django ngẫu nhiên riêng, đặt thư mục tệp riêng ngoài web root. Avatar cần CLOUDINARY_URL có quyền trên thư mục ảnh của ứng dụng.

```powershell
.\.venv\Scripts\python.exe backend/manage.py check
.\.venv\Scripts\python.exe backend/manage.py migrate
.\.venv\Scripts\python.exe backend/manage.py createsuperuser
.\.venv\Scripts\python.exe backend/manage.py runserver 127.0.0.1:8000
```

Dùng database phát triển mới cho migrate. Khi kiểm thử, dùng tài khoản và máy chủ thử cô lập, bảo đảm schema `test_<DB_NAME>` chưa tồn tại, không có runner khác và tài khoản có quyền tạo, dọn schema thử. Trong backend, chạy `..\.venv\Scripts\python.exe manage.py test learning` khi đủ các điều kiện trên. Luôn từ chối nếu được yêu cầu xóa schema có trước. Không dùng dữ liệu thật.

## Web và Android

Trong frontend, chạy `npm ci` theo lockfile. Chỉ truyền biến EXPO_PUBLIC_ cho Expo. Dùng `npm run web` để xem giao diện local và `npm run export:web` để xuất Web. Trên Android, dùng thiết bị ảo và `npx --no-install expo start --android` khi đã có ứng dụng tương thích. Có thể kiểm tra bundle bằng `npx --no-install expo export --platform android`. Bundle không phải APK đã ký.

Để đăng nhập, tạo hai OAuth Application loại Public, Authorization Code với PKCE S256 và khai báo đúng client ID, redirect URI ở hai phía. Phục vụ Web dưới /app/ cùng origin HTTPS với Django, chuyển /app/callback/ về Web và giữ đường dẫn API, OAuth, Admin cho backend. Cấu hình STATIC_ROOT và chạy collectstatic khi phục vụ static riêng. Máy chủ Expo độc lập chỉ để xem giao diện. Cookie bảo mật cần HTTPS. Android dùng App Links theo app.json và assetlinks.json tương ứng chứng chỉ ký. Expo Go không chứng minh callback của ứng dụng đã ký.

Thanh toán chỉ dành cho VNPAY Sandbox. Để trống cấu hình thanh toán khi chưa xác minh endpoint Merchant và IPN. Không dùng tiền thật, không dùng Live. Không đặt bí mật vào biến EXPO_PUBLIC_, mã nguồn hoặc Git.
