# Triển khai LiveHunt (1 máy EC2)

Chỉ Caddy mở ra ngoài (80, 443). Video dùng LiveKit Cloud.

## 1. Tạo ở ngoài
1. **EC2** (`ap-southeast-1`): Ubuntu 24.04 x86_64, `t3a.medium` (4 GB), ổ gp3 40 GB. Gắn Elastic IP.
   Security group: 22 chỉ từ IP của bạn; 80 và 443 từ mọi nơi.
2. **DuckDNS** (duckdns.org): tạo 2 tên cùng trỏ về Elastic IP, ví dụ `livehunt` và `livehunt-agent`.
3. **LiveKit Cloud** (cloud.livekit.io): tạo project, lấy URL, API key, API secret.
4. **AWS Budgets**: đặt cảnh báo chi phí. Dừng máy khi không dùng.

## 2. Chuẩn bị máy
```bash
sudo fallocate -l 4G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER   # đăng xuất rồi đăng nhập lại
git clone <repo> momo && cd momo/live-simulator-be/StreamCartMicroservices/StreamCartMicroservices
```

## 3. Biến môi trường (`.env` trong thư mục trên)
```bash
cp .env.example .env
cat ../../../deploy/env.example >> .env
nano .env
```
Điền theo ghi chú trong `deploy/env.example`. Dòng trùng tên: dòng dưới cùng được dùng.
Sinh giá trị ngẫu nhiên:
```bash
openssl rand -hex 24                                   # mật khẩu, JWT_SECRET_KEY, AGENT_CLIENT_SECRET
openssl rand -base64 32 | tr '+/' '-_'                 # TOKEN_ENC_KEY
printf %s "<AGENT_CLIENT_SECRET>" | sha256sum          # AGENT_APP_SECRET_HASH
```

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

## Sau khi sửa code
```bash
git pull && docker compose build <service> && docker compose up -d <service>
```
Đổi tên miền hoặc LiveKit thì phải build lại `web`.
