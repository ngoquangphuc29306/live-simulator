"use client";
/* eslint-disable @next/next/no-img-element */
import React from "react";
import { useRouter } from "next/navigation";
import { Minus, Plus, ShoppingCart, Trash2 } from "lucide-react";
import type { ProductLiveStream } from "@/types/livestream/productLivestream";
import type { UseLivestreamCartReturn } from "@/services/signalr/useLivestreamCart";
import { getAddressDefaultShipping } from "@/services/api/address/address";
import { discountPercent, formatVnd, shortAmount } from "./liveFormat";

export type SheetView = "products" | "cart";

interface LiveSheetProps {
  view: SheetView;
  shopName: string;
  products: ProductLiveStream[];
  cart: UseLivestreamCartReturn;
  onView: (view: SheetView) => void;
}

export default function LiveSheet({ view, shopName, products, cart, onView }: LiveSheetProps) {
  const items = cart.cart?.items ?? [];
  // pinned product first, but each keeps its number in the shop list
  const numbered = products.map((p, i) => ({ p, no: i + 1 })).sort((a, b) => Number(b.p.isPin) - Number(a.p.isPin));

  const router = useRouter();

  // The order page prices the cart on the server and takes the address and voucher.
  const checkout = async () => {
    const live = cart.cart?.livestreamId;
    if (!live || items.length === 0) return;
    const params = new URLSearchParams();
    for (const it of items) params.append("cartItemIds", it.id);
    params.set("live", "1");
    params.set("livestreamId", live);
    const address = await getAddressDefaultShipping().catch(() => null);
    if (address?.id) params.set("addressId", address.id);
    router.push(`/customer/order?${params.toString()}`);
  };

  const buy = async (id: string) => {
    await cart.addOne(id);
    onView("cart");
  };

  return (
    <section
      aria-label={view === "cart" ? "Giỏ hàng" : "Sản phẩm trong live"}
      className="flex h-full min-h-0 flex-col bg-white text-gray-900"
    >
        <header className="flex items-center gap-3 border-b px-3 py-3">
          <h2 className="min-w-0 flex-1 truncate text-base font-semibold">
            {view === "cart" ? "Giỏ hàng của bạn" : shopName}
          </h2>
          <button
            aria-label={view === "cart" ? "Xem sản phẩm" : "Xem giỏ hàng"}
            className="relative cursor-pointer p-1"
            onClick={() => onView(view === "cart" ? "products" : "cart")}
          >
            <ShoppingCart className="h-6 w-6" />
            {items.length > 0 && (
              <span className="absolute -right-1 -top-1 rounded-full bg-momo-accent px-1.5 text-[10px] font-semibold text-white">
                {cart.cart?.totalItems}
              </span>
            )}
          </button>
        </header>

        {cart.error && <p role="alert" className="bg-red-50 px-3 py-1 text-xs text-red-700">{cart.error}</p>}

        {view === "products" ? (
          <ul className="min-h-0 flex-1 overflow-y-auto">
            <li className="flex justify-between px-3 py-2 text-xs">
              <span className="text-sm font-medium">Giá chỉ có trên Live</span>
              <span className="text-gray-400">Hết hạn khi livestream kết thúc</span>
            </li>
            {numbered.map(({ p, no }) => {
              const off = discountPercent(p.price, p.originalPrice);
              const soldOut = p.stock <= 0;
              return (
                <li key={p.id} className={`flex gap-3 px-3 py-2.5 ${p.isPin ? "bg-momo-soft" : ""}`}>
                  <div className="relative h-24 w-24 shrink-0 overflow-hidden rounded-lg border">
                    <img src={p.productImageUrl} alt="" className="h-full w-full object-cover" />
                    <span className="absolute left-0 top-0 rounded-br-lg bg-black/55 px-1.5 text-xs text-white">{no}</span>
                    {off > 0 && (
                      <span className="absolute right-0 top-0 rounded-bl-lg bg-momo-soft px-1 text-[11px] font-semibold text-momo">-{off}%</span>
                    )}
                    {p.isPin && (
                      <span className="absolute inset-x-0 bottom-0 bg-momo/90 py-0.5 text-center text-[11px] text-white">Đang hiển thị</span>
                    )}
                  </div>
                  <div className="flex min-w-0 flex-1 flex-col">
                    <p className="truncate text-sm font-medium">{p.productName}</p>
                    <p className="text-xs text-gray-500">
                      {p.variantName} · {soldOut ? "Hết hàng" : `Còn ${p.stock}`}
                    </p>
                    <span className="mt-1 w-fit rounded border border-momo-accent px-1 text-[10px] text-momo">Giá chỉ có trên Live</span>
                    <p className="mt-auto text-base font-bold text-momo">{formatVnd(p.price)}</p>
                    <div className="flex items-end justify-between gap-2">
                      <p className="text-[11px] text-momo-accent">
                        {off > 0 ? `Giảm ${shortAmount(p.originalPrice - p.price)} trên Live` : ""}
                      </p>
                      <div className="flex shrink-0 overflow-hidden rounded-md border border-momo">
                        <button
                          aria-label={`Thêm ${p.productName} vào giỏ`}
                          disabled={soldOut}
                          onClick={() => cart.addOne(p.id)}
                          className="cursor-pointer bg-momo-soft px-3 py-1.5 text-momo disabled:cursor-not-allowed disabled:opacity-40"
                        >
                          <ShoppingCart className="h-4 w-4" />
                        </button>
                        <button
                          disabled={soldOut}
                          onClick={() => buy(p.id)}
                          className="cursor-pointer bg-momo px-3 py-1.5 text-xs font-semibold text-white disabled:cursor-not-allowed disabled:opacity-40"
                        >
                          Mua ngay
                        </button>
                      </div>
                    </div>
                  </div>
                </li>
              );
            })}
          </ul>
        ) : (
          <>
            <ul className="min-h-0 flex-1 overflow-y-auto">
              {items.length === 0 && <li className="p-6 text-center text-sm text-gray-500">Chưa có sản phẩm nào.</li>}
              {items.map((it) => (
                <li key={it.id} className="flex gap-3 px-3 py-2.5">
                  <img src={it.primaryImage} alt="" className="h-16 w-16 shrink-0 rounded-lg border object-cover" />
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-medium">{it.productName}</p>
                    <p className="text-sm font-bold text-momo">{formatVnd(it.livestreamPrice)}</p>
                    <div className="mt-1 flex items-center gap-3">
                      <button aria-label="Giảm số lượng" disabled={it.quantity <= 1} onClick={() => cart.updateQty(it.id, it.quantity - 1)} className="cursor-pointer rounded border p-1 disabled:opacity-40">
                        <Minus className="h-3 w-3" />
                      </button>
                      <span className="text-sm">{it.quantity}</span>
                      <button aria-label="Tăng số lượng" disabled={it.quantity >= it.stock} onClick={() => cart.updateQty(it.id, it.quantity + 1)} className="cursor-pointer rounded border p-1 disabled:opacity-40">
                        <Plus className="h-3 w-3" />
                      </button>
                      <button aria-label={`Xóa ${it.productName}`} onClick={() => cart.deleteItem(it.id)} className="ml-auto cursor-pointer p-1 text-gray-400">
                        <Trash2 className="h-4 w-4" />
                      </button>
                    </div>
                  </div>
                </li>
              ))}
            </ul>
            <footer className="border-t px-3 py-3">
              <p className="flex justify-between text-sm">
                Tạm tính <span className="text-base font-bold text-momo">{formatVnd(cart.cart?.totalAmount ?? 0)}</span>
              </p>
              <button onClick={checkout} className="mt-2 w-full cursor-pointer rounded-lg bg-momo py-2.5 font-semibold text-white">
                Đặt hàng
              </button>
            </footer>
          </>
        )}
    </section>
  );
}
