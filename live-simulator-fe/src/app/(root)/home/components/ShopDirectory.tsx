"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { ArrowUpRight, Store } from "lucide-react";
import { getAllShops } from "@/services/api/shop/shop";
import type { ListShop } from "@/types/shop/shop";
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar";

export default function ShopDirectory() {
  const [page, setPage] = useState(1);
  const [result, setResult] = useState<ListShop | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let active = true;
    setFailed(false);
    setResult(null);
    getAllShops({ pageNumber: page, pageSize: 6, status: "Active", approvalStatus: "Approved", sortBy: "shopName", ascending: true })
      .then((data: ListShop) => { if (active) setResult(data); })
      .catch(() => { if (active) setFailed(true); });
    return () => { active = false; };
  }, [page, attempt]);

  return (
    <section id="gian-hang" className="scroll-mt-[10vh] rounded-xl border border-slate-200 bg-white p-4 sm:p-6">
      <h2 className="mb-4 text-xl font-semibold text-slate-900">Khám phá gian hàng</h2>
      {failed ? <p role="alert">Chưa tải được gian hàng. <button className="underline" onClick={() => setAttempt(attempt + 1)}>Thử lại</button></p>
        : !result ? <p role="status">Đang tải gian hàng…</p>
        : result.items.length === 0 ? <p>Chưa có gian hàng đang hoạt động.</p>
        : <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {result.items.map((shop) => (
            <li key={shop.id}>
              <Link href={`/store/${shop.id}`} className="group flex h-full items-center gap-3 rounded-lg border border-slate-200 p-4 hover:border-slate-400">
                <Avatar className="size-11 shrink-0 rounded-lg">
                  {shop.logoURL && <AvatarImage src={shop.logoURL} alt="" className="object-cover" />}
                  <AvatarFallback className="rounded-lg bg-slate-100"><Store aria-hidden className="size-5 text-slate-600" /></AvatarFallback>
                </Avatar>
                <span className="min-w-0 flex-1"><strong className="block truncate font-semibold">{shop.shopName}</strong><span className="text-sm text-slate-600">Xem sản phẩm</span></span>
                <ArrowUpRight aria-hidden className="size-4 text-slate-500 group-hover:text-momo" />
              </Link>
            </li>
          ))}
        </ul>}
      {result && result.totalPages > 1 && <nav aria-label="Trang gian hàng" className="mt-4 flex justify-end gap-4 text-sm">
        <button disabled={page <= 1} onClick={() => setPage(page - 1)} className="disabled:opacity-40">Trước</button>
        <span>{page} / {result.totalPages}</span>
        <button disabled={page >= result.totalPages} onClick={() => setPage(page + 1)} className="disabled:opacity-40">Sau</button>
      </nav>}
    </section>
  );
}
