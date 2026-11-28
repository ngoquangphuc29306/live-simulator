"""Demo products for one shop, inserted with SQL because the web product form cannot list categories yet.

    python scripts/seed-demo.py "<shop name>"

Create the seller account and the shop on the web first. Running it again changes nothing.
Replaced by the "sample catalog" button once task A11 is done.
"""
import pathlib
import subprocess
import sys
import uuid

PRODUCTS = [
    # name, category, price, stock, image served by the frontend
    ('Nồi chiên không dầu AF-500', 'Nồi chiên không dầu', 1590000, 5, '/assets/2.png'),
    ('Ấm siêu tốc K1', 'Ấm siêu tốc', 290000, 10, '/assets/3.png'),
]
NAMESPACE = uuid.UUID('6f1c2a8e-0000-4000-8000-000000000000')


def sql(statement, **values):
    command = ['docker', 'exec', '-i', 'streamcartmicroservices-postgres-1', 'sh', '-c',
               'psql -v ON_ERROR_STOP=1 -q -At -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"', 'psql']
    for name, value in values.items():
        command += ['-v', f'{name}={value}']
    run = subprocess.run(command, input=statement, capture_output=True, text=True, encoding='utf-8')
    if run.returncode:
        raise SystemExit(f'psql failed: {run.stderr}')
    return run.stdout.strip()


def main():
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    shop_name = sys.argv[1]
    shops = sql("select id from shops where shop_name = :'name' and not is_deleted;", name=shop_name).splitlines()
    if len(shops) != 1:
        known = sql('select shop_name from shops where not is_deleted;')
        raise SystemExit(f'Expected one shop named "{shop_name}", found {len(shops)}. Shops:\n{known}')
    shop = shops[0]

    for name, category, price, stock, image in PRODUCTS:
        category_id = uuid.uuid5(NAMESPACE, category)
        product_id = uuid.uuid5(NAMESPACE, f'{shop}:{name}')
        sql("""
            insert into "Category" ("Id","CategoryName","CreatedAt","CreatedBy","IsDeleted")
            values (:'category_id', :'category', now(), 'seed-demo', false) on conflict ("Id") do nothing;
            insert into products (id, product_name, description, sku, category_id, base_price, stock_quantity, reserve_stock,
                is_active, has_variant, quantity_sold, shop_id, created_at, created_by, is_deleted)
            values (:'product_id', :'name', :'name', :'sku', :'category_id', :price, :stock, 0, true, false, 0, :'shop',
                now(), 'seed-demo', false) on conflict (id) do nothing;
            insert into "ProductImages" ("Id","ProductId","ImageUrl","AltText","CreatedAt","CreatedBy","IsDeleted","IsPrimary","DisplayOrder")
            values (:'image_id', :'product_id', :'image', :'name', now(), 'seed-demo', false, true, 0) on conflict ("Id") do nothing;
        """, category_id=category_id, category=category, product_id=product_id, name=name, sku=f'DEMO-{str(product_id)[:8]}',
            price=price, stock=stock, shop=shop, image_id=uuid.uuid5(NAMESPACE, f'{product_id}:image'), image=image)
        print(f'OK  {name} — ' + f'{price:,}'.replace(',', '.') + f'đ, tồn {stock}')


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    main()
