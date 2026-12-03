"use client";
/* eslint-disable @next/next/no-img-element */
import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Minus, Package, Plus, RefreshCw, ShoppingBag, ShoppingCart, Trash2 } from "lucide-react";
import type { ProductLiveStream } from "@/types/livestream/productLivestream";
import type { UseLivestreamCartReturn } from "@/services/signalr/useLivestreamCart";
import { getAddressDefaultShipping } from "@/services/api/address/address";
import { getCustomerOrders } from "@/services/api/order/customerOrder";
import { useAuth } from "@/lib/AuthContext";
import type { Order } from "@/types/order/order";
import { OrderStatus, getStatusText } from "@/types/order/orderStatus";
import { discountPercent, formatVnd, shortAmount } from "./liveFormat";

export type SheetView = "products" | "cart" | "orders";

interface LiveSheetProps {
  view: SheetView;
  livestreamId: string;
  shopName: string;
  products: ProductLiveStream[];
  cart: UseLivestreamCartReturn;
  onView: (view: SheetView) => void;
}

const formatOrderTime = (raw: Date | string) => {
  const d = raw instanceof Date ? raw : new Date(raw);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleTimeString("vi-VN", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
};

function orderStatusBadgeClass(status: number): string {
  if (status === OrderStatus.Cancelled) {
    return "bg-gray-100 text-gray-600 border-gray-200";
  }
  if (status === OrderStatus.Delivered || status === OrderStatus.Completed) {
    return "bg-emerald-50 text-emerald-700 border-emerald-200";
  }
  return "bg-pink-50 text-momo border-pink-200";
}

export default function LiveSheet({
  view,
  livestreamId,
  shopName,
  products,
  cart,
  onView,
}: LiveSheetProps) {
  const { user } = useAuth();
  const items = cart.cart?.items ?? [];
  const cartQty = cart.cart?.totalItems ?? items.reduce((s, it) => s + it.quantity, 0);
  // pinned product first, but each keeps its number in the shop list
  const numbered = products
    .map((p, i) => ({ p, no: i + 1 }))
    .sort((a, b) => Number(b.p.isPin) - Number(a.p.isPin));

  const router = useRouter();
  const [orders, setOrders] = useState<Order[]>([]);
  const [ordersLoading, setOrdersLoading] = useState(false);

  const loadOrders = useCallback(async () => {
    if (!user?.id) {
      setOrders([]);
      return;
    }
    try {
      setOrdersLoading((prev) => prev || orders.length === 0);
      const res = await getCustomerOrders({
        accountId: user.id,
        PageIndex: 1,
        PageSize: 30,
      });
      const valid = (res.items || []).filter(
        (o) => o.orderStatus !== 11 && o.orderStatus !== 12
      );
      setOrders(valid);
    } catch {
      // Keep last known list on transient network error
    } finally {
      setOrdersLoading(false);
    }
  }, [user?.id, orders.length]);

  useEffect(() => {
    if (!user?.id) {
      setOrders([]);
      return;
    }
    let mounted = true;
    const tick = async () => {
      if (!mounted) return;
      if (typeof document !== "undefined" && document.hidden) return;
      try {
        const res = await getCustomerOrders({
          accountId: user.id,
          PageIndex: 1,
          PageSize: 30,
        });
        if (!mounted) return;
        setOrders(
          (res.items || []).filter(
            (o) => o.orderStatus !== 11 && o.orderStatus !== 12
          )
        );
      } catch {
        // Ignore transient poll errors
      }
    };
    void tick();
    const timer = setInterval(tick, 4000);
    return () => {
      mounted = false;
      clearInterval(timer);
    };
  }, [user?.id]);

  useEffect(() => {
    if (view === "orders" && user?.id) {
      void loadOrders();
    }
  }, [view, user?.id, loadOrders]);

  const sortedOrders = useMemo(() => {
    const targetLive = (livestreamId || "").toLowerCase();
    return [...orders].sort((a, b) => {
      const aInLive = (a.livestreamId || "").toLowerCase() === targetLive ? 1 : 0;
      const bInLive = (b.livestreamId || "").toLowerCase() === targetLive ? 1 : 0;
      if (aInLive !== bInLive) return bInLive - aInLive;
      return new Date(b.orderDate).getTime() - new Date(a.orderDate).getTime();
    });
  }, [orders, livestreamId]);

  const activeLiveOrderCount = useMemo(() => {
    const targetLive = (livestreamId || "").toLowerCase();
    return orders.filter(
      (o) =>
        (o.livestreamId || "").toLowerCase() === targetLive &&
        o.orderStatus !== OrderStatus.Cancelled
    ).length;
  }, [orders, livestreamId]);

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
      aria-label={
        view === "cart"
          ? "Giỏ hàng"
          : view === "orders"
            ? "Đơn đã đặt"
            : "Sản phẩm trong live"
      }
      className="flex h-full min-h-0 flex-col bg-white text-gray-900"
    >
      <header className="border-b border-gray-200">
        <div className="flex items-center justify-between gap-2 px-3 py-2.5">
          <h2 className="min-w-0 flex-1 truncate text-sm font-bold text-gray-900">
            {shopName}
          </h2>
          {view === "orders" && user?.id && (
            <button
              type="button"
              onClick={() => void loadOrders()}
              aria-label="Làm mới đơn hàng"
              className="cursor-pointer rounded p-1 text-gray-500 hover:bg-gray-100 hover:text-gray-800"
            >
              <RefreshCw className="h-4 w-4" />
            </button>
          )}
        </div>

        {/* Explicit 3-tab bar: Products | Cart | Placed Orders */}
        <div
          role="tablist"
          aria-label="Mục mua sắm trong phiên live"
          className="grid grid-cols-3 border-t border-gray-100 bg-white"
        >
          <button
            type="button"
            role="tab"
            aria-selected={view === "products"}
            onClick={() => onView("products")}
            className={`flex cursor-pointer items-center justify-center gap-1 border-b-2 px-2 py-2.5 text-xs font-semibold transition-colors ${
              view === "products"
                ? "border-momo bg-pink-50/40 text-momo"
                : "border-transparent text-gray-500 hover:text-gray-800"
            }`}
          >
            <span>Sản phẩm</span>
            <span className="rounded bg-gray-100 px-1 py-0.5 text-[10px] font-bold text-gray-700 tabular-nums">
              {products.length}
            </span>
          </button>

          <button
            type="button"
            role="tab"
            aria-selected={view === "cart"}
            onClick={() => onView("cart")}
            className={`flex cursor-pointer items-center justify-center gap-1 border-b-2 px-2 py-2.5 text-xs font-semibold transition-colors ${
              view === "cart"
                ? "border-momo bg-pink-50/40 text-momo"
                : "border-transparent text-gray-500 hover:text-gray-800"
            }`}
          >
            <span>Giỏ hàng</span>
            <span
              className={`rounded px-1 py-0.5 text-[10px] font-bold tabular-nums ${
                cartQty > 0
                  ? "bg-momo-accent text-white"
                  : "bg-gray-100 text-gray-700"
              }`}
            >
              {cartQty}
            </span>
          </button>

          <button
            type="button"
            role="tab"
            aria-selected={view === "orders"}
            onClick={() => onView("orders")}
            className={`flex cursor-pointer items-center justify-center gap-1 border-b-2 px-2 py-2.5 text-xs font-semibold transition-colors ${
              view === "orders"
                ? "border-momo bg-pink-50/40 text-momo"
                : "border-transparent text-gray-500 hover:text-gray-800"
            }`}
          >
            <span>Đơn đã đặt</span>
            <span
              className={`rounded px-1 py-0.5 text-[10px] font-bold tabular-nums ${
                activeLiveOrderCount > 0
                  ? "bg-emerald-600 text-white"
                  : "bg-gray-100 text-gray-700"
              }`}
            >
              {activeLiveOrderCount > 0 ? activeLiveOrderCount : orders.length}
            </span>
          </button>
        </div>
      </header>

      {cart.error && view !== "orders" && (
        <p role="alert" className="bg-red-50 px-3 py-1 text-xs text-red-700">
          {cart.error}
        </p>
      )}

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
              <li
                key={p.id}
                className={`flex gap-3 border-b border-gray-100 px-3 py-2.5 ${p.isPin ? "bg-momo-soft" : ""}`}
              >
                <div className="relative h-24 w-24 shrink-0 overflow-hidden rounded border">
                  <img
                    src={p.productImageUrl}
                    alt=""
                    className="h-full w-full object-cover"
                  />
                  <span className="absolute left-0 top-0 bg-black/55 px-1.5 text-xs text-white">
                    {no}
                  </span>
                  {off > 0 && (
                    <span className="absolute right-0 top-0 bg-momo-soft px-1 text-[11px] font-semibold text-momo">
                      -{off}%
                    </span>
                  )}
                  {p.isPin && (
                    <span className="absolute inset-x-0 bottom-0 bg-momo/90 py-0.5 text-center text-[11px] text-white">
                      Đang hiển thị
                    </span>
                  )}
                </div>
                <div className="flex min-w-0 flex-1 flex-col">
                  <p className="truncate text-sm font-medium">{p.productName}</p>
                  <p className="text-xs text-gray-500">
                    {p.variantName ? `${p.variantName} | ` : ""}
                    {soldOut ? "Hết hàng" : `Còn ${p.stock}`}
                  </p>
                  <span className="mt-1 w-fit rounded border border-momo-accent px-1 text-[10px] text-momo">
                    Giá chỉ có trên Live
                  </span>
                  <p className="mt-auto text-base font-bold text-momo">
                    {formatVnd(p.price)}
                  </p>
                  <div className="flex items-end justify-between gap-2">
                    <p className="text-[11px] text-momo-accent">
                      {off > 0
                        ? `Giảm ${shortAmount(p.originalPrice - p.price)} trên Live`
                        : ""}
                    </p>
                    <div className="flex shrink-0 overflow-hidden rounded border border-momo">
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
      ) : view === "cart" ? (
        <>
          <ul className="min-h-0 flex-1 overflow-y-auto divide-y divide-gray-100">
            {items.length === 0 && (
              <li className="flex flex-col items-center justify-center px-4 py-10 text-center text-gray-500">
                <ShoppingCart className="mb-2 h-7 w-7 text-gray-300" />
                <p className="text-sm font-medium text-gray-600">
                  Giỏ hàng live đang trống
                </p>
                <p className="mt-1 text-xs text-gray-400">
                  Chọn sản phẩm từ tab Sản phẩm hoặc để MoMo Shopping Agent thêm hộ bạn.
                </p>
              </li>
            )}
            {items.map((it) => (
              <li key={it.id} className="flex gap-3 px-3 py-2.5">
                <img
                  src={it.primaryImage}
                  alt=""
                  className="h-16 w-16 shrink-0 rounded border object-cover"
                />
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm font-medium">{it.productName}</p>
                  <p className="text-sm font-bold text-momo">
                    {formatVnd(it.livestreamPrice)}
                  </p>
                  <div className="mt-1 flex items-center gap-3">
                    <button
                      aria-label="Giảm số lượng"
                      disabled={it.quantity <= 1}
                      onClick={() => cart.updateQty(it.id, it.quantity - 1)}
                      className="cursor-pointer rounded border p-1 disabled:opacity-40"
                    >
                      <Minus className="h-3 w-3" />
                    </button>
                    <span className="text-sm">{it.quantity}</span>
                    <button
                      aria-label="Tăng số lượng"
                      disabled={it.quantity >= it.stock}
                      onClick={() => cart.updateQty(it.id, it.quantity + 1)}
                      className="cursor-pointer rounded border p-1 disabled:opacity-40"
                    >
                      <Plus className="h-3 w-3" />
                    </button>
                    <button
                      aria-label={`Xóa ${it.productName}`}
                      onClick={() => cart.deleteItem(it.id)}
                      className="ml-auto cursor-pointer p-1 text-gray-400 hover:text-red-500"
                    >
                      <Trash2 className="h-4 w-4" />
                    </button>
                  </div>
                </div>
              </li>
            ))}
          </ul>
          <footer className="border-t border-gray-200 px-3 py-3">
            <p className="flex justify-between text-sm">
              Tạm tính{" "}
              <span className="text-base font-bold text-momo">
                {formatVnd(cart.cart?.totalAmount ?? 0)}
              </span>
            </p>
            <button
              disabled={items.length === 0}
              onClick={checkout}
              className="mt-2 w-full cursor-pointer rounded bg-momo py-2.5 font-semibold text-white disabled:cursor-not-allowed disabled:opacity-40"
            >
              Đặt hàng
            </button>
          </footer>
        </>
      ) : (
        <>
          <div className="min-h-0 flex-1 divide-y divide-gray-200 overflow-y-auto">
            {!user?.id ? (
              <div className="flex flex-col items-center justify-center px-4 py-10 text-center text-gray-500">
                <Package className="mb-2 h-7 w-7 text-gray-300" />
                <p className="text-xs font-medium text-gray-700">
                  Đăng nhập để xem các đơn hàng bạn đã đặt.
                </p>
                <Link
                  href="/authentication/login"
                  className="mt-3 rounded bg-momo px-3 py-1.5 text-xs font-semibold text-white"
                >
                  Đăng nhập
                </Link>
              </div>
            ) : ordersLoading && sortedOrders.length === 0 ? (
              <p className="px-3 py-6 text-center text-xs text-gray-500">
                Đang tải đơn đã đặt...
              </p>
            ) : sortedOrders.length === 0 ? (
              <div className="flex flex-col items-center justify-center px-4 py-10 text-center text-gray-500">
                <ShoppingBag className="mb-2 h-7 w-7 text-gray-300" />
                <p className="text-sm font-medium text-gray-600">
                  Bạn chưa có đơn hàng nào
                </p>
                <p className="mt-1 text-xs text-gray-400">
                  Đơn đặt trực tiếp hoặc qua MoMo Shopping Agent sẽ hiển thị ngay tại đây.
                </p>
              </div>
            ) : (
              sortedOrders.map((order) => {
                const isThisLive =
                  (order.livestreamId || "").toLowerCase() ===
                  (livestreamId || "").toLowerCase();
                const isCancelled = order.orderStatus === OrderStatus.Cancelled;
                const isMoMo = (order.paymentMethod || "").toLowerCase() === "momo";
                const payText = isMoMo
                  ? order.paymentStatus === 1
                    ? "Ví MoMo | Đã thanh toán"
                    : "Ví MoMo"
                  : "COD | Chưa thu tiền";

                return (
                  <div
                    key={order.id}
                    className={`px-3 py-2.5 ${isCancelled ? "bg-gray-50/80 opacity-80" : "bg-white"}`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex min-w-0 items-center gap-1.5">
                        {isThisLive && (
                          <span className="shrink-0 rounded bg-momo-soft px-1.5 py-0.5 text-[10px] font-bold text-momo">
                            LIVE NÀY
                          </span>
                        )}
                        <span className="truncate font-mono text-[11px] font-semibold text-gray-700">
                          {order.orderCode}
                        </span>
                      </div>
                      <span
                        className={`shrink-0 rounded border px-1.5 py-0.5 text-[10px] font-semibold ${orderStatusBadgeClass(order.orderStatus)}`}
                      >
                        {getStatusText(order.orderStatus as OrderStatus)}
                      </span>
                    </div>

                    <div className="mt-1.5 space-y-1.5">
                      {(order.items || []).map((it) => (
                        <div key={it.id} className="flex items-center gap-2">
                          {it.productImageUrl ? (
                            <img
                              src={it.productImageUrl}
                              alt=""
                              className="h-10 w-10 shrink-0 rounded border border-gray-200 object-cover"
                            />
                          ) : (
                            <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded border border-gray-200 bg-gray-100 text-gray-400">
                              <ShoppingBag className="h-4 w-4" />
                            </div>
                          )}
                          <div className="min-w-0 flex-1">
                            <p className="truncate text-xs font-medium text-gray-800">
                              {it.productName}
                            </p>
                            <p className="text-[11px] text-gray-500">
                              SL {it.quantity} | {formatVnd(it.unitPrice)}
                            </p>
                          </div>
                        </div>
                      ))}
                    </div>

                    <div className="mt-2 flex items-center justify-between gap-2 border-t border-gray-100 pt-1.5 text-[11px]">
                      <span className="truncate text-gray-500">{payText}</span>
                      <span
                        className={`shrink-0 text-xs font-bold tabular-nums ${
                          isCancelled ? "text-gray-400 line-through" : "text-momo"
                        }`}
                      >
                        {formatVnd(order.finalAmount)}
                      </span>
                    </div>

                    <div className="mt-0.5 text-right text-[10px] text-gray-400">
                      {formatOrderTime(order.orderDate)}
                    </div>
                  </div>
                );
              })
            )}
          </div>

          {user?.id && (
            <footer className="border-t border-gray-200 px-3 py-2.5">
              <Link
                href="/customer/manage-orders"
                className="block w-full rounded border border-momo py-2 text-center text-xs font-semibold text-momo hover:bg-momo-soft"
              >
                Xem tất cả đơn hàng của tôi
              </Link>
            </footer>
          )}
        </>
      )}
    </section>
  );
}
