"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { getOrdersByShop } from "@/services/api/order/order";
import { OrderStatus } from "@/types/order/orderStatus";

export interface SellerLiveOrderItem {
  id?: string;
  productId?: string;
  productName: string;
  productImageUrl?: string;
  quantity: number;
  unitPrice: number;
  totalPrice?: number;
}

export interface SellerLiveOrder {
  id: string;
  orderCode: string;
  orderDate: string;
  orderStatus: number;
  paymentStatus: number;
  finalAmount: number;
  paymentMethod: string;
  livestreamId?: string | null;
  voucherCode?: string | null;
  shippingAddress?: {
    fullName?: string;
    phone?: string;
  } | null;
  items: SellerLiveOrderItem[];
}

export interface SellerOrderToast {
  id: string;
  orderId: string;
  orderCode: string;
  buyerName: string;
  itemSummary: string;
  finalAmount: number;
  paymentMethod: string;
  paymentStatus: number;
  createdAt: number;
}

function normalizeStatusNumber(raw: unknown): number {
  if (typeof raw === "number") return raw;
  const s = String(raw || "").trim();
  const map: Record<string, number> = {
    Waiting: OrderStatus.Waiting,
    Pending: OrderStatus.Pending,
    Processing: OrderStatus.Processing,
    Shipped: OrderStatus.Shipped,
    Delivered: OrderStatus.Delivered,
    Cancelled: OrderStatus.Cancelled,
    Packed: 6,
    OnDelivere: OrderStatus.OnDelivere,
    Returning: OrderStatus.Returning,
    Refunded: OrderStatus.Refunded,
    Completed: OrderStatus.Completed,
    Draft: 11,
    Failed: 12,
  };
  return s in map ? map[s] : OrderStatus.Pending;
}

function normalizePaymentStatus(raw: unknown): number {
  if (typeof raw === "number") return raw;
  const s = String(raw || "").trim();
  if (s === "Paid") return 1;
  if (s === "Failed") return 2;
  if (s === "Refunded") return 3;
  if (s === "PartiallyRefunded") return 4;
  return 0;
}

function extractOrdersArray(payload: unknown): SellerLiveOrder[] {
  if (!payload || typeof payload !== "object") return [];
  const obj = payload as Record<string, unknown>;
  const dataObj =
    obj.data && typeof obj.data === "object"
      ? (obj.data as Record<string, unknown>)
      : null;
  const rawList = Array.isArray(obj.items)
    ? obj.items
    : dataObj && Array.isArray(dataObj.items)
      ? dataObj.items
      : Array.isArray(payload)
        ? payload
        : [];

  return rawList
    .filter((x): x is Record<string, unknown> => Boolean(x && typeof x === "object"))
    .map((o) => {
      const rawItems = Array.isArray(o.items) ? o.items : [];
      const items: SellerLiveOrderItem[] = rawItems
        .filter((it): it is Record<string, unknown> => Boolean(it && typeof it === "object"))
        .map((it) => ({
          id: typeof it.id === "string" ? it.id : undefined,
          productId: typeof it.productId === "string" ? it.productId : undefined,
          productName:
            typeof it.productName === "string" && it.productName.trim()
              ? it.productName
              : "Sản phẩm trong live",
          productImageUrl:
            typeof it.productImageUrl === "string" ? it.productImageUrl : undefined,
          quantity: Math.max(1, Number(it.quantity ?? 1)),
          unitPrice: Number(it.unitPrice ?? 0),
          totalPrice: Number(it.totalPrice ?? 0),
        }));
      const addr =
        o.shippingAddress && typeof o.shippingAddress === "object"
          ? (o.shippingAddress as Record<string, unknown>)
          : null;
      return {
        id: String(o.id ?? ""),
        orderCode: String(o.orderCode ?? ""),
        orderDate: String(o.orderDate ?? new Date().toISOString()),
        orderStatus: normalizeStatusNumber(o.orderStatus),
        paymentStatus: normalizePaymentStatus(o.paymentStatus),
        finalAmount: Number(o.finalAmount ?? 0),
        paymentMethod:
          typeof o.paymentMethod === "string" && o.paymentMethod.trim()
            ? o.paymentMethod
            : "COD",
        livestreamId:
          typeof o.livestreamId === "string" ? o.livestreamId : null,
        voucherCode: typeof o.voucherCode === "string" ? o.voucherCode : null,
        shippingAddress: addr
          ? {
              fullName:
                typeof addr.fullName === "string" ? addr.fullName : undefined,
              phone: typeof addr.phone === "string" ? addr.phone : undefined,
            }
          : null,
        items,
      };
    })
    .filter((o) => o.id && o.orderStatus !== 11 && o.orderStatus !== 12);
}

function summarizeItems(items: SellerLiveOrderItem[]): string {
  if (!items.length) return "Đơn hàng livestream";
  const first = items[0];
  const base = `${first.quantity}x ${first.productName}`;
  if (items.length === 1) return base;
  return `${base} (+${items.length - 1} SP khác)`;
}

export function useSellerLiveOrders(
  shopId?: string | null,
  livestreamId?: string | null,
  pollMs: number = 2500
) {
  const [orders, setOrders] = useState<SellerLiveOrder[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [toasts, setToasts] = useState<SellerOrderToast[]>([]);
  const [unreadCount, setUnreadCount] = useState<number>(0);

  const initializedRef = useRef<boolean>(false);
  const seenIdsRef = useRef<Set<string>>(new Set());
  const timersRef = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map());

  const dismissToast = useCallback((toastId: string) => {
    const t = timersRef.current.get(toastId);
    if (t) {
      clearTimeout(t);
      timersRef.current.delete(toastId);
    }
    setToasts((prev) => prev.filter((item) => item.id !== toastId));
  }, []);

  const markOrdersSeen = useCallback(() => {
    setUnreadCount(0);
  }, []);

  const fetchOnce = useCallback(async () => {
    if (!shopId || !livestreamId) return;
    try {
      const res = await getOrdersByShop(shopId, { PageIndex: 1, PageSize: 50 });
      const all = extractOrdersArray(res);
      const targetLive = livestreamId.toLowerCase();
      const liveOrders = all
        .filter((o) => (o.livestreamId || "").toLowerCase() === targetLive)
        .sort(
          (a, b) =>
            new Date(b.orderDate).getTime() - new Date(a.orderDate).getTime()
        );

      if (!initializedRef.current) {
        for (const o of liveOrders) {
          seenIdsRef.current.add(o.id);
        }
        initializedRef.current = true;
      } else {
        const fresh = liveOrders.filter(
          (o) =>
            !seenIdsRef.current.has(o.id) &&
            o.orderStatus !== OrderStatus.Cancelled
        );
        if (fresh.length > 0) {
          for (const o of fresh) {
            seenIdsRef.current.add(o.id);
          }
          setUnreadCount((c) => c + fresh.length);
          const createdToasts: SellerOrderToast[] = fresh.map((o) => ({
            id: `${o.id}-${Date.now()}`,
            orderId: o.id,
            orderCode: o.orderCode,
            buyerName:
              o.shippingAddress?.fullName?.trim() || "Khách hàng",
            itemSummary: summarizeItems(o.items),
            finalAmount: o.finalAmount,
            paymentMethod: o.paymentMethod,
            paymentStatus: o.paymentStatus,
            createdAt: Date.now(),
          }));

          setToasts((prev) => [...createdToasts, ...prev].slice(0, 3));
          for (const toast of createdToasts) {
            const handle = setTimeout(() => {
              timersRef.current.delete(toast.id);
              setToasts((prev) => prev.filter((item) => item.id !== toast.id));
            }, 6500);
            timersRef.current.set(toast.id, handle);
          }
        }
      }

      setOrders(liveOrders);
    } catch {
      // Keep last known orders on transient poll error
    } finally {
      setLoading(false);
    }
  }, [shopId, livestreamId]);

  useEffect(() => {
    initializedRef.current = false;
    seenIdsRef.current = new Set();
    setOrders([]);
    setToasts([]);
    setUnreadCount(0);
    setLoading(true);
  }, [shopId, livestreamId]);

  useEffect(() => {
    if (!shopId || !livestreamId) return;
    let active = true;
    const run = () => {
      if (!active) return;
      if (typeof document !== "undefined" && document.hidden) return;
      void fetchOnce();
    };
    void fetchOnce();
    const interval = setInterval(run, pollMs);
    const timersMap = timersRef.current;
    return () => {
      active = false;
      clearInterval(interval);
      for (const t of timersMap.values()) clearTimeout(t);
      timersMap.clear();
    };
  }, [shopId, livestreamId, pollMs, fetchOnce]);

  const stats = useMemo(() => {
    const activeOrders = orders.filter(
      (o) => o.orderStatus !== OrderStatus.Cancelled
    );
    const totalRevenue = activeOrders.reduce(
      (sum, o) => sum + (Number(o.finalAmount) || 0),
      0
    );
    return {
      activeOrderCount: activeOrders.length,
      totalRevenue,
    };
  }, [orders]);

  return {
    orders,
    loading,
    toasts,
    unreadCount,
    activeOrderCount: stats.activeOrderCount,
    totalRevenue: stats.totalRevenue,
    dismissToast,
    markOrdersSeen,
    refresh: fetchOnce,
  };
}
