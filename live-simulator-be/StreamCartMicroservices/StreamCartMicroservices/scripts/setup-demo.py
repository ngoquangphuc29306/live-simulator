"""One command for a manual test: a seller with shop and products, a started live, and a buyer with an address.

    python scripts/setup-demo.py

The web forms for shops and lives upload images, which needs Appwrite; this goes through the API instead.
Every run makes new accounts. Their passwords are written to scripts/demo-accounts.local.txt (not committed),
never printed. Local stack only.
"""
import json
import pathlib
import secrets
import subprocess
import sys
import urllib.error
import urllib.request

SCRIPTS = pathlib.Path(__file__).resolve().parent
API = 'http://localhost:8000/api'
WEB = 'http://localhost:3000'
CUSTOMER, SELLER = 1, 2
SHIPPING_ADDRESS = 2


def call(method, path, token=None, body=None):
    headers = {'Content-Type': 'application/json'} | ({'Authorization': f'Bearer {token}'} if token else {})
    request = urllib.request.Request(f'{API}/{path}', method=method, headers=headers,
                                     data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            data = json.loads(response.read() or b'null')
    except urllib.error.HTTPError as error:
        raise SystemExit(f'{method} {path} failed: {error.code} {error.read().decode(errors="replace")[:300]}')
    return data['data'] if isinstance(data, dict) and 'success' in data else data


def account(kind, role, tag):
    name, password = f'demo{kind}{tag}', 'Aa1!' + secrets.token_urlsafe(9)
    call('POST', 'auth/register', body={'username': name, 'email': f'{name}@demo.test', 'password': password,
                                        'phoneNumber': '0900000000', 'fullname': f'Demo {kind}', 'role': role})
    return name, password


def login(name, password):
    data = call('POST', 'auth/login', body={'username': name, 'password': password})
    return data.get('token') or data.get('accessToken'), data


def main():
    tag = secrets.token_hex(3)
    seller_name, seller_password = account('seller', SELLER, tag)
    token, _ = login(seller_name, seller_password)
    shop_name = f'Bếp Demo {tag}'
    shop = call('POST', 'shops', token, {
        'shopName': shop_name, 'description': 'Shop demo', 'logoURL': '/assets/2.png', 'coverImageURL': '/assets/3.png',
        'businessLicenseImageURL': '', 'street': '2 Đường Demo', 'ward': 'Bến Nghé', 'district': 'Quận 1',
        'city': 'Hồ Chí Minh', 'country': 'VN', 'postalCode': '70000', 'phoneNumber': '0911111111',
        'bankName': 'Demo', 'bankNumber': '1', 'tax': '1'})
    # The shop claim only appears in a token issued after the shop exists.
    token, seller = login(seller_name, seller_password)

    if subprocess.run([sys.executable, str(SCRIPTS / 'seed-demo.py'), shop_name]).returncode:
        raise SystemExit('Seeding products failed')
    products = call('GET', f"products/paged?shopId={shop['id']}&pageNumber=1&pageSize=20", token)['items']
    by_name = {p['productName']: p['id'] for p in products}
    host = (seller.get('account') or {}).get('id') or seller.get('userId') or seller.get('id')
    live = call('POST', 'livestreams', token, {
        'title': f'Live demo {tag}', 'description': 'Phiên demo', 'scheduledStartTime': '2027-01-01T00:00:00Z',
        'thumbnailUrl': '/assets/4.png', 'tags': '', 'livestreamHostId': host,
        'products': [
            {'productId': by_name['Nồi chiên không dầu AF-500'], 'variantId': '', 'price': 1590000, 'stock': 5, 'isPin': True},
            {'productId': by_name['Ấm siêu tốc K1'], 'variantId': '', 'price': 290000, 'stock': 10, 'isPin': False}]})
    call('POST', f"livestreams/{live['id']}/start", token)

    buyer_name, buyer_password = account('buyer', CUSTOMER, tag)
    buyer_token, _ = login(buyer_name, buyer_password)
    call('POST', 'addresses', buyer_token, {
        'recipientName': 'Người mua Demo', 'street': '1 Đường Demo', 'ward': 'Bến Nghé', 'district': 'Quận 1',
        'city': 'Hồ Chí Minh', 'country': 'VN', 'postalCode': '70000', 'phoneNumber': '0900000000',
        'isDefaultShipping': True, 'type': SHIPPING_ADDRESS})

    file = SCRIPTS / 'demo-accounts.local.txt'
    file.write_text(f'Người bán : {seller_name} / {seller_password}\n'
                    f'Người mua : {buyer_name} / {buyer_password}\n'
                    f'Shop      : {shop_name}\n'
                    f"Live (người bán): {WEB}/shop/livestream/{live['id']}\n"
                    f"Live (người mua): {WEB}/live/{live['id']}\n", encoding='utf-8')
    print(f'Xong. Tài khoản và đường dẫn ở: {file}')


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    main()
