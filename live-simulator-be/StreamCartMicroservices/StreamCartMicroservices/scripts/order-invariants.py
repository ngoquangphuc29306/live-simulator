"""A5 acceptance against the local Docker stack: checkout by operation id.

    python scripts/order-invariants.py

Seeds a temporary shop, buyer, live and voucher with SQL, calls the services, prints PASS/FAIL, then deletes
what it seeded. Reads the JWT settings from .env to sign 5-minute test tokens.
"""
import base64
import hashlib
import hmac
import json
import pathlib
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor

ROOT = pathlib.Path(__file__).resolve().parent.parent
COMPOSE = ['docker', 'compose', '-f', str(ROOT / 'docker-compose.yml'), '-f', str(ROOT / 'docker-compose.local.yml')]
JWT = dict(line.split('=', 1) for line in (ROOT / '.env').read_text(encoding='utf-8').splitlines() if line.startswith('JWT_'))

ids = {name: str(uuid.uuid4()) for name in ('buyer', 'seller', 'shop', 'live', 'fryer', 'last', 'voucher', 'addr', 'shopaddr')}
CODE = 'T' + ids['voucher'][:8].upper()
failed = 0


def token(account, agent=False):
    def b64(raw):
        return base64.urlsafe_b64encode(raw).rstrip(b'=').decode()
    now = int(time.time())
    claims = {'id': account, 'role': 'Customer', 'iss': JWT['JWT_ISSUER'], 'aud': JWT['JWT_AUDIENCE'], 'nbf': now - 5, 'exp': now + 300}
    if agent:
        claims['agent'] = 'true'
    body = b64(b'{"alg":"HS256","typ":"JWT"}') + '.' + b64(json.dumps(claims).encode())
    return body + '.' + b64(hmac.new(JWT['JWT_SECRET_KEY'].encode(), body.encode(), hashlib.sha256).digest())


def sql(statement, account_db=False):
    database = '${POSTGRES_DB}_account' if account_db else '$POSTGRES_DB'
    run = subprocess.run(['docker', 'exec', '-i', 'streamcartmicroservices-postgres-1', 'sh', '-c',
                          f'psql -v ON_ERROR_STOP=1 -q -At -U "$POSTGRES_USER" -d "{database}"'],
                         input=statement, capture_output=True, text=True, encoding='utf-8')
    if run.returncode:
        raise SystemExit(f'psql failed: {run.stderr}')
    return run.stdout.strip()


def base(service):
    out = subprocess.run(COMPOSE + ['port', service, '80'], capture_output=True, text=True, check=True).stdout
    return 'http://' + out.strip()


def call(method, url, bearer, body=None):
    request = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={'Authorization': f'Bearer {bearer}', 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read() or b'null')
    except urllib.error.HTTPError as error:
        raw = error.read()
        try:
            return error.code, json.loads(raw)
        except ValueError:
            return error.code, raw.decode(errors='replace')


sys.stdout.reconfigure(errors='replace')


def check(name, ok, detail=''):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {'' if ok else detail}")


def seed():
    sql(f"""
    insert into accounts (id, username, password, email, role, registration_date, is_active, is_verified, created_at, created_by, is_deleted)
    values ('{ids['buyer']}', 'inv-{ids['buyer'][:8]}', 'not-a-login', '{ids['buyer'][:8]}@invariant.test', 'Customer', now(), true, true, now(), 'invariants', false),
           ('{ids['seller']}', 'inv-{ids['seller'][:8]}', 'not-a-login', '{ids['seller'][:8]}@invariant.test', 'Seller', now(), true, true, now(), 'invariants', false);
    insert into "Shop" ("Id","ShopName","Description","LogoURL","CoverImageURL","BusinessLicenseImageURL","RatingAverage","TotalReview","RegistrationDate","ApprovalStatus","BankAccountNumber","BankName","TaxNumber","TotalProduct","CompleteRate","Status","CreatedAt","CreatedBy","IsDeleted")
    values ('{ids['shop']}','Invariant shop','','','','',0,0,now(),0,'','','',0,0,0,now(),'invariants',false) on conflict do nothing;
    insert into addresses (id, recipient_name, street, ward, district, city, country, postal_code, phone_number, is_default_shipping, type, is_active, account_id, shop_id, created_at, created_by, is_deleted)
    values ('{ids['addr']}','Buyer','1 Test','W','D','HCM','VN','70000','0900000000',true,'Shipping',true,'{ids['buyer']}',null,now(),'invariants',false),
           ('{ids['shopaddr']}','Shop','2 Test','W','D','HCM','VN','70000','0911111111',true,'Business',true,'{ids['seller']}','{ids['shop']}',now(),'invariants',false);
    """, account_db=True)
    sql(f"""
    insert into shops (id, shop_name, description, logo_url, cover_image_url, business_license_image_url, rating_average, total_review, registration_date, approval_status, bank_account_number, bank_name, tax_number, total_product, complete_rate, status, created_at, created_by, is_deleted)
    values ('{ids['shop']}','Invariant shop','','','','',0,0,now(),'Approved','','','',0,0,'Active',now(),'invariants',false);
    insert into shop_vouchers (id, code, description, type, value, min_order_amount, start_date, end_date, available_quantity, used_quantity, is_active, shop_id, created_at, created_by, is_deleted)
    values ('{ids['voucher']}','{CODE}','', 'FixedAmount', 200000, 1000000, now() - interval '1 day', now() + interval '1 day', 5, 0, true, '{ids['shop']}', now(), 'invariants', false);
    insert into "Livestreams" ("Id","Title","Description","SellerId","ShopId","LivestreamHostId","ScheduledStartTime","ActualStartTime","Status","StreamKey","PlaybackUrl","ThumbnailUrl","ApprovalStatusContent","IsPromoted","Tags","LivekitRoomId","CreatedAt","CreatedBy","IsDeleted")
    values ('{ids['live']}','Invariant live','','{ids['seller']}','{ids['shop']}','{ids['seller']}',now(),now(),true,'','','',true,false,'','inv-{ids['live']}',now(),'invariants',false);
    insert into "LivestreamProducts" ("Id","LivestreamId","ProductId","VariantId","IsPin","Price","OriginalPrice","Stock","Version","CreatedAt","CreatedBy","LastModifiedBy","IsDeleted")
    values ('{ids['fryer']}','{ids['live']}','{uuid.uuid4()}','',false,1590000,1590000,10,0,now(),'invariants','invariants',false),
           ('{ids['last']}','{ids['live']}','{uuid.uuid4()}','',false,500000,500000,1,0,now(),'invariants','invariants',false);
    """)


def cleanup():
    sql(f"""
    delete from order_items where order_id in (select id from orders where account_id = '{ids['buyer']}');
    delete from orders where account_id = '{ids['buyer']}';
    delete from voucher_usages where "VoucherId" = '{ids['voucher']}';
    delete from shop_vouchers where id = '{ids['voucher']}';
    delete from shops where id = '{ids['shop']}';
    delete from "StockReservations" where "LivestreamProductId" in ('{ids['fryer']}', '{ids['last']}');
    delete from "LivestreamProducts" where "LivestreamId" = '{ids['live']}';
    delete from "Livestreams" where "Id" = '{ids['live']}';
    """)
    sql(f"""
    delete from addresses where id in ('{ids['addr']}', '{ids['shopaddr']}');
    delete from "Shop" where "Id" = '{ids['shop']}';
    delete from accounts where id in ('{ids['buyer']}', '{ids['seller']}');
    """, account_db=True)


def main():
    orders_url = base('order-service')
    buyer = token(ids['buyer'])
    agent = token(ids['buyer'], agent=True)

    def stock(product):
        return int(sql(f"select \"Stock\" from \"LivestreamProducts\" where \"Id\" = '{ids[product]}';"))

    def used():
        return int(sql(f"select used_quantity from shop_vouchers where id = '{ids['voucher']}';"))

    def order_count():
        return int(sql(f"select count(*) from orders where account_id = '{ids['buyer']}' and order_status not in ('Draft','Failed');"))

    def checkout(op, product='fryer', expected=1410000, voucher=CODE):
        return call('POST', f"{orders_url}/internal/orders/livestream/{ids['live']}/checkout", agent, {
            'operationId': f"{op}:{ids['live']}", 'accountId': ids['buyer'], 'paymentMethod': 'COD', 'voucherCode': voucher,
            'items': [{'livestreamProductId': ids[product], 'quantity': 1}], 'expectedTotal': expected})

    status, quote = call('POST', f"http://localhost:8000/api/orders/livestream/{ids['live']}/quote", buyer,
                         {'items': [{'livestreamProductId': ids['fryer'], 'quantity': 1}], 'voucherCode': CODE})
    data = quote.get('data') if isinstance(quote, dict) else None
    check('quote through the gateway', status == 200 and data and data['total'] == 1410000 and data['lines'][0]['liveProductId'] == ids['fryer'], f'{status} {quote}')

    first = checkout('same')
    with ThreadPoolExecutor(2) as pool:
        again = list(pool.map(lambda _: checkout('same'), range(2)))
    results = [first, *again]
    same_id = len({r[1].get('orderId') for r in results if isinstance(r[1], dict)}) == 1
    check('(a) one operation sent three times', all(r[0] == 200 for r in results) and same_id and order_count() == 1
          and stock('fryer') == 9 and used() == 1, f'{results} orders={order_count()} stock={stock("fryer")} used={used()}')

    sql(f"update \"LivestreamProducts\" set \"Price\" = 1690000, \"Version\" = \"Version\" + 1 where \"Id\" = '{ids['fryer']}';")
    status, body = checkout('stale')
    check('(b) price changed since the quote', status == 409 and body['code'] == 'PRICE_CHANGED' and body['quote']['total'] == 1510000
          and order_count() == 1 and stock('fryer') == 9 and used() == 1, f'{status} {body}')

    with ThreadPoolExecutor(2) as pool:
        race = list(pool.map(lambda op: checkout(op, 'last', 520000, None), ('race-a', 'race-b')))
    check('(c) two buyers of the last item', sorted(r[0] for r in race) == [200, 409] and order_count() == 2 and stock('last') == 0,
          f'{race} stock={stock("last")}')

    status, body = checkout('badvoucher', expected=1710000, voucher='NOPE')
    check('(d) invalid voucher', status == 400 and body['code'] == 'VOUCHER_INVALID' and order_count() == 2 and stock('fryer') == 9,
          f'{status} {body}')

    status, body = call('GET', f"{orders_url}/internal/orders/by-operation/same:{ids['live']}", agent)
    missing, _ = call('GET', f"{orders_url}/internal/orders/by-operation/stale:{ids['live']}", agent)
    check('by-operation finds the order, 404 for a failed one', status == 200 and body['total'] == 1410000 and missing == 404, f'{status} {body} {missing}')

    product_id = sql(f"select \"ProductId\" from \"LivestreamProducts\" where \"Id\" = '{ids['fryer']}';")
    status, body = call('POST', f"http://localhost:8000/api/orders/livestream/{ids['live']}/checkout", buyer, {
        'cartItems': [{'productId': product_id, 'shopId': ids['shop'], 'quantity': 1, 'unitPrice': 1, 'discountAmount': 0}],
        'paymentMethod': 'COD', 'deliveryAddressId': ids['addr'], 'shippingFee': 0})
    total = sql(f"select final_amount::bigint from orders where account_id = '{ids['buyer']}' order by created_at desc limit 1;")
    check('web checkout ignores the price and fee sent by the browser', status == 201 and total == '1710000' and order_count() == 3
          and stock('fryer') == 8, f'{status} {body} total={total}')

    status, body = call('POST', 'http://localhost:8000/api/orders/multi', buyer, {
        'paymentMethod': 'COD', 'addressId': ids['addr'], 'livestreamId': ids['live'], 'createdFromCommentId': None,
        'ordersByShop': [{'shopId': ids['shop'], 'shippingProviderId': str(uuid.uuid4()), 'shippingFee': 0,
                          'expectedDeliveryDay': '2027-01-01T00:00:00Z', 'voucherCode': '', 'customerNotes': '',
                          'items': [{'productId': product_id, 'variantId': None, 'quantity': 1}]}]})
    total = sql(f"select final_amount::bigint from orders where account_id = '{ids['buyer']}' order by created_at desc limit 1;")
    check('the web order page (orders/multi) uses the same checkout', status in (200, 201) and total == '1710000'
          and order_count() == 4 and stock('fryer') == 7, f'{status} {body} total={total} stock={stock("fryer")}')

    status, quoted = call('POST', f"http://localhost:8000/api/orders/livestream/{ids['live']}/quote", buyer,
                          {'cartItems': [{'productId': product_id, 'variantId': None, 'quantity': 1}]})
    data = quoted.get('data') if isinstance(quoted, dict) else None
    count, held = order_count(), stock('fryer')
    refused, body = call('POST', 'http://localhost:8000/api/orders/multi', buyer, {
        'paymentMethod': 'COD', 'addressId': ids['addr'], 'livestreamId': ids['live'], 'createdFromCommentId': None,
        'expectedTotal': 1000,
        'ordersByShop': [{'shopId': ids['shop'], 'shippingProviderId': str(uuid.uuid4()), 'shippingFee': 0,
                          'expectedDeliveryDay': '2027-01-01T00:00:00Z', 'voucherCode': '', 'customerNotes': '',
                          'items': [{'productId': product_id, 'variantId': None, 'quantity': 1}]}]})
    check('web page quotes by cart and a stale total is refused', status == 200 and data and data['total'] == 1710000
          and refused == 400 and 'PRICE_CHANGED' in str(body) and order_count() == count and stock('fryer') == held,
          f'{status} {quoted} / {refused} {body}')

    apply_url = f'http://localhost:8000/api/vouchers/{CODE}/apply'
    apply_body = {'code': CODE, 'orderId': str(uuid.uuid4()), 'orderAmount': 2000000, 'shopId': ids['shop']}
    anonymous, _ = call('POST', apply_url, '', apply_body)
    check('voucher apply needs a signed-in user', anonymous == 401, f'{anonymous}')

    order_id = first[1]['orderId']
    cancel_url = f'{orders_url}/api/orders/{order_id}/cancel'
    reason = {'orderId': order_id, 'cancelReason': 'invariant check'}
    before = (stock('fryer'), used())
    anonymous, _ = call('POST', cancel_url, '', reason)
    stranger, _ = call('POST', cancel_url, token(str(uuid.uuid4())), reason)
    check('(f) cancel needs the owner', anonymous == 401 and stranger == 403 and (stock('fryer'), used()) == before,
          f'{anonymous} {stranger}')

    by_status, _ = call('PUT', f'{orders_url}/api/orders/{order_id}/status', '', {'status': 5})
    check('cancel through the status endpoint needs sign-in too', by_status == 401 and (stock('fryer'), used()) == before, f'{by_status}')

    status, body = call('POST', cancel_url, buyer, reason)
    after = (stock('fryer'), used())
    again, _ = call('POST', cancel_url, buyer, reason)
    check('(g) owner cancel returns stock and voucher use once', status == 200 and after == (before[0] + 1, before[1] - 1)
          and again == 200 and (stock('fryer'), used()) == after, f'{status} {again} {before} {after} {body}')

    # (h) an order cancelled by anything that only changes the status (deadline jobs) is released by the sweep
    swept = checkout('swept', expected=1710000, voucher=None)
    held = stock('fryer')
    sql(f"update orders set order_status = 'Cancelled' where id = '{swept[1]['orderId']}';")
    for _ in range(30):
        if stock('fryer') == held + 1:
            break
        time.sleep(3)
    time.sleep(35)  # a second sweep must not add it again
    check('(h) sweep releases a cancelled order once', swept[0] == 200 and stock('fryer') == held + 1, f'{swept} {held} {stock("fryer")}')

    sql(f"update \"Livestreams\" set \"Status\" = false, \"ActualEndTime\" = now() where \"Id\" = '{ids['live']}';")
    status, body = checkout('late', expected=1510000)
    replay = checkout('same')
    check('(e) after the live ended', status == 409 and body['code'] == 'LIVE_ENDED' and replay[0] == 200
          and replay[1]['orderId'] == first[1]['orderId'] and order_count() == 5, f'{status} {body} {replay}')


if __name__ == '__main__':
    try:
        seed()
        main()
    finally:
        cleanup()
    sys.exit(1 if failed else 0)
