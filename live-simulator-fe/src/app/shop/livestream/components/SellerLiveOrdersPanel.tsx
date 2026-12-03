"use client";
/* eslint-disable @next/next/no-img-element */

import React from "react";
import { RefreshCw, ShoppingBag, UserRound } from "lucide-react";
import { OrderStatus, getStatusText } from "@/types/order/orderStatus";
import type { SellerLiveOrder } from "./useSellerLiveOrders";

interface SellerLiveOrdersPanelProps {
  orders: SellerLiveOrder[];
  loading: boolean;
  activeOrderCount: number;
  totalRevenue: number;
  onRefresh: () => void;
}

const formatVnd = (n: number) =>
  `${Math.round(Number(n || 0)).toLocaleString("vi-VN")}đ`;

const formatTime = (iso: string) => {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleTimeString("vi-VN", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
};

function statusBadgeClass(status: number): string {
  if (status === OrderStatus.Cancelled) {
    return "bg-gray-100 text-gray-600 border-gray-200";
  }
  if (status === OrderStatus.Delivered || status === OrderStatus.Completed) {
    return "bg-emerald-50 text-emerald-700 border-emerald-200";
  }
  return "bg-pink-50 text-momo border-pink-200";
}

export function SellerLiveOrdersPanel({
  orders,
  loading,
  activeOrderCount,
  totalRevenue,
  onRefresh,
}: SellerLiveOrdersPanelProps) {
  return (
    <div className="flex h-full min-h-0 flex-col bg-white text-gray-900">
      {/* Compact Real-time Summary Bar */}
      <div className="grid grid-cols-2 border-b border-gray-200 bg-[#F8F9FB]">
        <div className="border-r border-gray-200 px-3 py-2.5">
          <p className="text-[11px] font-medium text-gray-500">Đơn chốt live</p>
          <p className="text-base font-bold text-gray-900 tabular-nums">
            {activeOrderCount}
          </p>
        </div>
        <div className="flex items-start justify-between px-3 py-2.5">
          <div className="min-w-0">
            <p className="text-[11px] font-medium text-gray-500">Doanh thu live</p>
            <p className="truncate text-base font-bold text-momo tabular-nums">
              {formatVnd(totalRevenue)}
            </p>
          </div>
          <button
            type="button"
            onClick={onRefresh}
            title="Làm mới đơn hàng"
            aria-label="Làm mới đơn hàng"
            className="shrink-0 cursor-pointer rounded p-1 text-gray-500 hover:bg-gray-200/70 hover:text-gray-800"
          >
            <RefreshCw className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {/* Orders List */}
      <div className="min-h-0 flex-1 divide-y divide-gray-200 overflow-y-auto">
        {loading && orders.length === 0 && (
          <p className="px-3 py-6 text-center text-xs text-gray-500">
            Đang tải danh sách đơn live...
          </p>
        )}

        {!loading && orders.length === 0 && (
          <div className="flex flex-col items-center justify-center px-4 py-10 text-center text-gray-500">
            <ShoppingBag className="mb-2 h-7 w-7 text-gray-300" />
            <p className="text-xs font-medium text-gray-600">
              Chưa có đơn hàng nào trong phiên live này
            </p>
            <p className="mt-1 text-[11px] text-gray-400">
              Đơn mới từ người mua hoặc AI Agent sẽ tự động hiển thị tại đây.
            </p>
          </div>
        )}

        {orders.map((order) => {
          const isCancelled = order.orderStatus === OrderStatus.Cancelled;
          const isMoMo = order.paymentMethod.toLowerCase() === "momo";
          const paymentText = isMoMo
            ? order.paymentStatus === 1
              ? "Ví MoMo | Đã thanh toán"
              : "Ví MoMo | Chưa thu tiền"
            : "COD | Chưa thu tiền";
          const buyerName =
            order.shippingAddress?.fullName?.trim() || "Khách hàng";

          return (
            <div
              key={order.id}
              className={`px-3 py-2.5 ${isCancelled ? "bg-gray-50/80 opacity-80" : "bg-white"}`}
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex min-w-0 items-center gap-1.5">
                  <UserRound className="h-3.5 w-3.5 shrink-0 text-momo" />
                  <span className="truncate text-xs font-semibold text-gray-900">
                    {buyerName}
                  </span>
                </div>
                <span
                  className={`shrink-0 rounded border px-1.5 py-0.5 text-[10px] font-semibold ${statusBadgeClass(order.orderStatus)}`}
                >
                  {getStatusText(order.orderStatus as OrderStatus)}
                </span>
              </div>

              <div className="mt-1.5 space-y-1">
                {order.items.length > 0 ? (
                  order.items.map((it, idx) => (
                    <div
                      key={it.id || `${order.id}-${idx}`}
                      className="flex items-center gap-2"
                    >
                      {it.productImageUrl ? (
                        <img
                          src={it.productImageUrl}
                          alt=""
                          className="h-9 w-9 shrink-0 rounded border border-gray-200 object-cover"
                        />
                      ) : (
                        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded border border-gray-200 bg-gray-100 text-gray-400">
                          <ShoppingBag className="h-3.5 w-3.5" />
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
                  ))
                ) : (
                  <p className="text-xs text-gray-500">Đơn hàng livestream</p>
                )}
              </div>

              <div className="mt-2 flex items-center justify-between gap-2 border-t border-gray-100 pt-1.5 text-[11px]">
                <span className="truncate text-gray-500">{paymentText}</span>
                <span
                  className={`shrink-0 font-bold tabular-nums ${
                    isCancelled ? "text-gray-400 line-through" : "text-momo"
                  }`}
                >
                  {formatVnd(order.finalAmount)}
                </span>
              </div>

              <div className="mt-0.5 flex items-center justify-between text-[10px] text-gray-400">
                <span className="font-mono">{order.orderCode}</span>
                <span>{formatTime(order.orderDate)}</span>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
