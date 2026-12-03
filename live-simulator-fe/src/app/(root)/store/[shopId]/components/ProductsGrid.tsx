"use client";

import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";
import Image from "next/image";
import { ImageIcon, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import PriceTag from "@/components/common/PriceTag";
import { searchShopCatalog, type SearchApiResponse } from "@/services/api/product/productShop";

export default function ProductsGrid({ shopId }: { shopId: string }) {
  const [draft, setDraft] = useState("");
  const [filters, setFilters] = useState({ term: "", sort: "newest", page: 1 });
  const [result, setResult] = useState<SearchApiResponse | null>(null);
  const [error, setError] = useState(false);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let active = true;
    setError(false);
    setResult(null);
    searchShopCatalog(shopId, filters.term, filters.sort, filters.page)
      .then(data => { if (active) setResult(data); })
      .catch(() => { if (active) setError(true); });
    return () => { active = false; };
  }, [shopId, filters, retry]);

  const pages = result ? Math.ceil(result.totalCount / result.pageSize) : 0;

  function search(event: FormEvent) {
    event.preventDefault();
    setFilters({ ...filters, term: draft.trim(), page: 1 });
  }

  return (
    <section className="rounded-xl border border-slate-200 bg-white p-4 sm:p-6">
      <h2 className="mb-4 text-xl font-semibold">Sản phẩm của gian hàng</h2>
      <div className="flex flex-wrap justify-between gap-3">
        <form role="search" onSubmit={search} className="flex w-full max-w-md gap-2">
          <Input aria-label="Tìm sản phẩm trong gian hàng" placeholder="Tìm trong gian hàng" value={draft} onChange={e => setDraft(e.target.value)} />
          <Button type="submit" variant="outline"><Search className="size-4" />Tìm</Button>
        </form>
        <select aria-label="Sắp xếp sản phẩm" className="rounded-md border px-3 py-1.5 text-sm" value={filters.sort}
          onChange={e => setFilters({ ...filters, sort: e.target.value, page: 1 })}>
          <option value="newest">Mới nhất</option><option value="best_selling">Bán chạy nhất</option>
          <option value="price_asc">Giá thấp đến cao</option><option value="price_desc">Giá cao đến thấp</option>
        </select>
      </div>
      <div role="status" className="my-4 text-sm text-slate-600">
        {error ? <>Chưa tải được sản phẩm. <button onClick={() => setRetry(retry + 1)} className="underline">Thử lại</button></>
          : !result ? "Đang tải sản phẩm…" : <>{result.totalCount} sản phẩm{filters.term && <> cho “{filters.term}” <button className="ml-2 underline" onClick={() => { setDraft(""); setFilters({ ...filters, term: "", page: 1 }); }}>Xóa bộ lọc</button></>}</>}
      </div>
      {result && <ul className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5">
        {result.items.map(product => (
          <li key={product.id}>
            <Link href={`/product/${product.id}`} className="group block h-full overflow-hidden rounded-lg border border-slate-200 hover:border-slate-400">
              <div className="relative flex aspect-square items-center justify-center bg-slate-50">
                {product.primaryImageUrl ? <Image src={product.primaryImageUrl} alt={product.productName} fill sizes="(max-width: 640px) 50vw, (max-width: 1024px) 33vw, 240px" className="object-contain" /> : <ImageIcon aria-hidden className="size-8 text-slate-300" />}
              </div>
              <div className="space-y-1.5 p-3">
                <h3 className="line-clamp-2 text-sm font-medium">{product.productName}</h3>
                <p className="font-semibold text-momo"><PriceTag value={product.finalPrice} /></p>
                {product.quantitySold > 0 && <p className="text-xs text-slate-500">Đã bán {product.quantitySold}</p>}
              </div>
            </Link>
          </li>
        ))}
      </ul>}
      {result && pages > 1 && <nav aria-label="Trang sản phẩm" className="mt-6 flex items-center justify-center gap-4 text-sm">
        <Button variant="outline" disabled={filters.page <= 1} onClick={() => setFilters({ ...filters, page: filters.page - 1 })}>Trang trước</Button>
        <span>{filters.page} / {pages}</span>
        <Button variant="outline" disabled={filters.page >= pages} onClick={() => setFilters({ ...filters, page: filters.page + 1 })}>Trang sau</Button>
      </nav>}
    </section>
  );
}
