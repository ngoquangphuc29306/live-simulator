# Triển khai LiveHunt (1 máy EC2)

Mở ra ngoài: Caddy (80, 443) và media của LiveKit (7881/tcp, 7882/udp).

## 1. Tạo ở ngoài
1. **EC2** (`ap-southeast-1`): Ubuntu 24.04 x86_64, `t3.large`, ổ gp3 60 GB. Gắn Elastic IP.
   Security group: 22 chỉ từ IP của bạn; 80, 443, 7881/tcp, 7882/udp từ mọi nơi.
2. **DuckDNS**: 2 tên cùng trỏ về Elastic IP (`livehunt-platform`, `livehunt-agent`).
3. **AWS Budgets**: đặt cảnh báo chi phí. Dừng máy khi không dùng.

## 2. Chuẩn bị máy
```bash
sudo fallocate -l 4G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER   # đăng xuất rồi đăng nhập lại
git clone <repo> momo && cd momo/live-simulator-be/StreamCartMicroservices/StreamCartMicroservices
```

## 3. Biến môi trường
```bash
sh ~/apps/livehunt/deploy/make-env.sh
```
Script sinh mật khẩu và khoá, chỉ hỏi key OpenAI, ghi `BE/.env` (chỉ bạn đọc được).
Tên miền hoặc IP khác mặc định: đặt `PLATFORM_HOST`, `AGENT_HOST`, `SERVER_IP` trước lệnh.

## 4. Build (từng cái một, đỡ tốn RAM)
```bash
for s in account-service shop-service product-service cart-service order-service livestream-service \
         agent-api-service api-gateway web agent; do docker compose build $s || break; done
```

## 5. Database
Trên **máy dev** đã chạy `scripts/init-db.ps1` (trong thư mục BE):
```powershell
$c = "streamcartmicroservices-postgres-1"
docker exec $c sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --schema-only --no-owner -N agent_api > /tmp/main.sql'
docker exec $c sh -c 'pg_dump -U "$POSTGRES_USER" -d "${POSTGRES_DB}_account" --schema-only --no-owner > /tmp/account.sql'
docker exec $c sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --data-only --no-owner -t "\"__EFMigrationsHistory\"" > /tmp/main-history.sql'
docker exec $c sh -c 'pg_dump -U "$POSTGRES_USER" -d "${POSTGRES_DB}_account" --data-only --no-owner -t "\"__EFMigrationsHistory\"" > /tmp/account-history.sql'
foreach ($f in "main","account","main-history","account-history") { docker cp "${c}:/tmp/$f.sql" "$f.sql" }
scp main.sql account.sql main-history.sql account-history.sql ubuntu@<IP>:~/
```
Trên **server**:
```bash
docker compose up -d postgres
docker compose exec -T postgres sh -c 'createdb -U "$POSTGRES_USER" "${POSTGRES_DB}_account"'
for f in main main-history; do docker compose exec -T postgres sh -c 'psql -v ON_ERROR_STOP=1 -q -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < ~/$f.sql; done
for f in account account-history; do docker compose exec -T postgres sh -c 'psql -v ON_ERROR_STOP=1 -q -U "$POSTGRES_USER" -d "${POSTGRES_DB}_account"' < ~/$f.sql; done
```

## 6. Chạy
```bash
docker compose up -d
docker compose ps
python3 scripts/setup-demo.py    # shop, live, người mua mẫu; tài khoản ghi ở scripts/demo-accounts.local.txt
```
Đường dẫn trong file đó ghi `localhost:3000`: thay bằng `https://<PLATFORM_HOST>`.

## 7. Kiểm
- `https://<PLATFORM_HOST>` mở được; `https://<PLATFORM_HOST>/internal/x` trả 404.
- `https://<AGENT_HOST>/api/me` trả 401.
- Từ máy khác, các cổng 5432, 5672, 15672, 8000, 8100 đóng.
- Người bán mở live có camera; tài khoản hai xem được; giao task cho Agent và đặt thử một đơn.

## Sau khi sửa code: tự deploy
Mỗi lần code vào `main`, GitHub Actions (`.github/workflows/deploy.yml`) chạy `deploy/update.sh` ngay trên máy chủ: lấy code mới, build, `up -d`, rồi kiểm hai trang web. Chạy tay: tab **Actions → Deploy → Run workflow**.

Cài một lần trên máy chủ: mở GitHub repo → **Settings → Actions → Runners → New self-hosted runner → Linux x64**, chạy các lệnh tải trang đó đưa ra (token chỉ dán trên máy chủ). Ở bước cấu hình, thêm nhãn `livehunt`, rồi cài thành dịch vụ để tự chạy lại sau khi khởi động máy:
```bash
./config.sh --url <repo-url> --token <token trên trang> --labels livehunt --unattended
sudo ./svc.sh install $USER && sudo ./svc.sh start
```

Lưu ý:
- Ai push được vào repo thì chạy được lệnh trên máy chủ. Giữ repo private.
- Migration database **không** tự áp (workflow chỉ cảnh báo).
- Sửa tay file trong `~/apps/livehunt` thì lần deploy sau dừng lại, không ghi đè.
- Khi muốn dùng bản trên `main` và giữ lại bản sửa trên VPS, chọn **Actions → Deploy → Run workflow**, chọn `main` và nhập đúng đường dẫn file vào `backup_path`. Bỏ trống để giữ cách deploy thông thường. Job lưu thay đổi của file vào Git stash trong `~/apps/livehunt` và in mã backup trước khi checkout. Xem lại trên VPS bằng `git stash show -p <mã-backup>`.
- Máy tắt thì job chờ trên GitHub tới khi máy bật (tối đa 24 giờ).
- Caddy và LiveKit được tạo lại khi file cấu hình khác với lúc container được tạo (kể cả khi rollback). Chạy tay `docker compose up -d` cũng tạo lại hai container này một lần.
- `.env` không bị đụng. Thêm biến mới thì tự thêm vào `.env` trên máy chủ trước khi merge.

Deploy tay: `sh ~/apps/livehunt/deploy/update.sh <thư mục git có code mới>`. Đổi tên miền thì sửa cả hai URL trong workflow.
