"use client";

import { useEffect, useState } from "react";
import type { ProductLiveStream } from "@/types/livestream/productLivestream";
import { getProductByLiveStreamId } from "@/services/api/livestream/productLivestream";
import { chatHubService } from "./chatHub";

export async function setLivePin(liveId: string, id: string, pinned: boolean) {
  await chatHubService.pinLivestreamProductById(id, pinned);
  // The existing hub reports command failures as events, so verify the persisted result.
  const products = await getProductByLiveStreamId(liveId);
  if (products.find(p => p.id === id)?.isPin !== pinned) throw new Error("Máy chủ chưa xác nhận thay đổi ghim.");
  return products;
}

const changes = ["LivestreamProductPinStatusChanged", "ProductPinStatusChanged", "LivestreamProductStockUpdated",
  "LivestreamProductUpdated", "LivestreamProductAdded", "LivestreamProductDeleted", "ProductStockUpdated"];

export function useLivestreamProducts(livestreamId?: string) {
  const [products, setProducts] = useState<ProductLiveStream[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    if (!livestreamId) return;
    let active = true;
    let revision = 0;
    let unsubscribe: (() => void) | undefined;
    async function read() {
      const request = ++revision;
      try {
        const rows = await getProductByLiveStreamId(livestreamId!);
        if (active && request === revision) { setProducts(rows); setError(null); }
      } catch { if (active) setError("Chưa tải được sản phẩm trong live."); }
      finally { if (active) setLoading(false); }
    }
    async function join() {
      await chatHubService.startViewingLivestream(livestreamId!);
      if (active) await read();
    }
    setProducts([]);
    setLoading(true);
    void read();
    const off = chatHubService.onRestored(() => { void join().catch(() => active && setError("Mất kết nối sản phẩm.")); });
    void (async () => {
      await chatHubService.ensureStarted();
      if (!active) return;
      const conn = await chatHubService.getConnection();
      if (!active) return;
      const changed = (event: { livestreamId?: string; LivestreamId?: string }) => {
        if ((event.livestreamId ?? event.LivestreamId) === livestreamId) void read();
      };
      changes.forEach(name => conn.on(name, changed));
      unsubscribe = () => changes.forEach(name => conn.off(name, changed));
      await join();
    })().catch(() => active && setError("Chưa kết nối cập nhật sản phẩm."));
    return () => { active = false; off(); unsubscribe?.(); void chatHubService.stopViewingLivestream(livestreamId).catch(() => {}); };
  }, [livestreamId]);
  return { products, setProducts, loading, error };
}
export type UseLivestreamProductsReturn = ReturnType<typeof useLivestreamProducts>;
