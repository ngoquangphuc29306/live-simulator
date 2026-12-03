"use client";

import React from "react";
import { ShoppingBag, X } from "lucide-react";
import type { SellerOrderToast } from "./useSellerLiveOrders";

interface SellerOrderToastOverlayProps {
  toasts: SellerOrderToast[];
  onDismiss: (id: string) => void;
  onSelectOrder?: () => void;
}

const formatVnd = (n: number) =>
  `${Math.round(Number(n || 0)).toLocaleString("vi-VN")}đ`;

/**
 * Translucent real-time new-order popup overlay shown ONLY on the seller/host broadcast viewport.
 */
export function SellerOrderToastOverlay({
  toasts,
  onDismiss,
  onSelectOrder,
}: SellerOrderToastOverlayProps) {
  if (!toasts.length) return null;

  return (
    <div
      aria-live="polite"
      aria-label="Thông báo đơn hàng mới cho người bán"
      className="pointer-events-none absolute bottom-24 left-4 z-30 flex w-[min(360px,calc(100%-2rem))] flex-col gap-2"
    >
      {toasts.map((t) => {
        const isMoMo = t.paymentMethod.toLowerCase() === "momo";
        const payLabel = isMoMo
          ? t.paymentStatus === 1
            ? "Ví MoMo | Đã thanh toán"
            : "Ví MoMo"
          : "COD | Chưa thu tiền";

        return (
          <div
            key={t.id}
            className="pointer-events-auto flex items-start gap-2.5 rounded border border-white/20 bg-black/65 px-3 py-2.5 text-white shadow-lg backdrop-blur-md transition-all"
          >
            <div className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded bg-momo-accent/90 text-white">
              <ShoppingBag className="h-4 w-4" />
            </div>

            <button
              type="button"
              onClick={onSelectOrder}
              className="min-w-0 flex-1 cursor-pointer text-left"
            >
              <div className="flex items-center gap-2 text-[11px] font-semibold tracking-wide">
                <span className="rounded bg-momo-accent px-1.5 py-0.5 text-[10px] font-bold text-white">
                  ĐƠN MỚI
                </span>
                <span className="truncate font-mono text-white/75">
                  {t.orderCode}
                </span>
              </div>
              <p className="mt-1 truncate text-xs text-white/95">
                <span className="font-semibold text-white">{t.buyerName}</span>{" "}
                vừa chốt{" "}
                <span className="font-medium text-pink-200">
                  {t.itemSummary}
                </span>
              </p>
              <p className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[11px] text-white/80">
                <span className="font-bold text-white">
                  {formatVnd(t.finalAmount)}
                </span>
                <span className="text-white/50">|</span>
                <span>{payLabel}</span>
              </p>
            </button>

            <button
              type="button"
              aria-label="Đóng thông báo đơn mới"
              onClick={() => onDismiss(t.id)}
              className="shrink-0 cursor-pointer rounded p-0.5 text-white/70 hover:bg-white/10 hover:text-white"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        );
      })}
    </div>
  );
}
