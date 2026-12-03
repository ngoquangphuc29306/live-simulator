"use client";
/* eslint-disable @next/next/no-img-element */
import React, { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { StartAudio } from "@livekit/components-react";
import { Heart, Megaphone, Package, Pin, Send, Share2, ShoppingBag, ShoppingCart, X } from "lucide-react";
import type { Livestream } from "@/types/livestream/livestream";
import { chatHubService } from "@/services/signalr/chatHub";
import { useLiveMessages } from "@/services/signalr/useLiveMessages";
import rootApi from "@/services/rootApi";
import { useLivestreamProducts } from "@/services/signalr/useLivestreamProducts";
import { useLivestreamCart } from "@/services/signalr/useLivestreamCart";
import LiveSheet, { SheetView } from "./LiveSheet";
import { discountPercent, formatVnd } from "./liveFormat";

const QUICK_QUESTIONS = ["Có khuyến mãi không shop?", "Giá bao nhiêu ạ?", "Còn hàng không shop?"];

function useLiveChat(livestreamId: string) {
  const { messages, error } = useLiveMessages(livestreamId);
  const [vouchers, setVouchers] = useState<{id: string; code: string}[]>([]);
  const [viewers, setViewers] = useState(0);

  useEffect(() => {
    let mounted = true;
    let off: (() => void) | undefined;
    let generation = 0;
    const refresh = async () => {
      const seq = ++generation;
      const res = await rootApi.get(`/vouchers/livestream/${livestreamId}`);
      if (mounted && seq === generation) setVouchers(res.data.data || []);
    };
    const read = () => { void refresh().catch(() => mounted && setVouchers([])); };
    const restore = chatHubService.onRestored(read);
    setVouchers([]);
    void (async () => {
      await chatHubService.ensureStarted();
      if (!mounted) return;
      const conn = await chatHubService.getConnection();
      if (!mounted) return;
      conn.on("LivestreamVoucherStarted", read);
      conn.on("LivestreamVoucherEnded", read);
      const stats = chatHubService.onViewerStats(s => { if (mounted && s.livestreamId === livestreamId) setViewers(s.totalViewers); });
      off = () => { conn.off("LivestreamVoucherStarted", read); conn.off("LivestreamVoucherEnded", read); stats?.(); };
      read();
    })().catch(() => {});
    return () => { mounted = false; restore(); off?.(); };
  }, [livestreamId]);

  return { messages, viewers, vouchers, error };
}

interface LiveLayoutProps {
  livestream: Livestream;
  video: React.ReactNode;
  notice?: string | null;
}

export default function LiveLayout({ livestream, video, notice }: LiveLayoutProps) {
  const { messages, viewers, vouchers, error } = useLiveChat(livestream.id);
  const { products } = useLivestreamProducts(livestream.id);
  const cart = useLivestreamCart(livestream.id);
  const [sheet, setSheet] = useState<SheetView>("products");
  const [draft, setDraft] = useState("");
  const [status, setStatus] = useState("");
  const [likes, setLikes] = useState(0);
  const listRef = useRef<HTMLUListElement>(null);

  const pinned = products.find((p) => p.isPin);
  const pinnedOff = pinned ? discountPercent(pinned.price, pinned.originalPrice) : 0;

  useEffect(() => {
    listRef.current?.scrollTo({ top: listRef.current.scrollHeight });
  }, [messages]);

  const send = async (text: string) => {
    if (!text.trim()) return;
    try {
      await chatHubService.sendLivestreamMessage(livestream.id, text.trim());
      setDraft("");
      setStatus("");
    } catch {
      setStatus("Chưa gửi được, thử lại.");
    }
  };

  const share = async () => {
    try {
      await navigator.clipboard.writeText(window.location.href);
      setStatus("Đã sao chép liên kết.");
    } catch {
      setStatus("Trình duyệt không cho sao chép.");
    }
  };

  const round = "flex h-10 w-10 shrink-0 cursor-pointer items-center justify-center rounded-full bg-momo-soft text-momo";

  return (
    // three regions: products | video | chat (stacked on narrow screens)
    <div className="flex w-full flex-col bg-white lg:h-[calc(100vh-8vh)] lg:flex-row">
      <aside className="order-3 h-[70vh] border-gray-200 lg:order-1 lg:h-full lg:w-[26%] lg:min-w-[320px] lg:border-r">
        <LiveSheet
          view={sheet}
          livestreamId={livestream.id}
          shopName={livestream.shopName}
          products={products}
          cart={cart}
          onView={setSheet}
        />
      </aside>

      <div className="relative order-1 h-[60vh] min-w-0 overflow-hidden bg-black text-white lg:order-2 lg:h-full lg:flex-1">
        <div className="absolute inset-0 [&_img]:h-full [&_img]:w-full [&_video]:h-full [&_video]:w-full [&_video]:object-contain">{video}</div>

        {vouchers.length > 0 && <div aria-live="polite" className="absolute left-3 top-20 rounded bg-white px-3 py-1 text-sm font-semibold text-momo">Mã đang áp dụng: {vouchers.map(v => v.code).join(", ")}</div>}
        {/* top: shop */}
        <div className="absolute inset-x-0 top-0 z-10 bg-gradient-to-b from-black/55 to-transparent p-3">
          <div className="flex items-center gap-2">
            <button className="rounded-full bg-white px-3 py-2 text-sm font-semibold text-momo" onClick={() => window.dispatchEvent(new Event("livehunt:open"))}>Giao việc cho Mo:Live</button>
            <div className="flex min-w-0 items-center gap-2 rounded-full bg-black/35 py-1 pl-1 pr-1.5">
              <span aria-hidden className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-white font-bold text-momo">
                {livestream.shopName?.charAt(0)}
              </span>
              <span className="min-w-0">
                <span className="block truncate text-sm font-semibold">{livestream.shopName}</span>
                <span className="block text-[11px] text-white/80">{viewers} người xem</span>
              </span>
              <Link href={`/store/${livestream.shopId}`} className="shrink-0 rounded-full bg-white px-3 py-1.5 text-xs font-semibold text-slate-900">Xem gian hàng</Link>
            </div>
            <Link href="/home" aria-label="Rời phòng live" className={`${round} ml-auto`}>
              <X className="h-5 w-5" />
            </Link>
          </div>
          <p className="mt-2 w-fit max-w-full truncate rounded-full bg-momo/80 px-3 py-0.5 text-xs">
            <span className="mr-1 font-bold">Trực tiếp</span>
            {livestream.title}
          </p>
          <StartAudio label="Bật âm thanh" className="mt-2 cursor-pointer rounded-full bg-white px-3 py-1.5 text-xs font-semibold text-momo" />
          {notice && <p role="alert" className="mt-2 rounded-lg bg-black/70 px-3 py-1.5 text-xs">{notice}</p>}
        </div>

        {/* pinned product */}
        {pinned && (
          <div className="absolute left-3 top-32 z-10 w-32 overflow-hidden rounded-lg bg-white text-gray-900 shadow-lg">
            <button className="block w-full cursor-pointer text-left" onClick={() => setSheet("products")} aria-label={`Xem ${pinned.productName}`}>
              <span className="relative block">
                <img src={pinned.productImageUrl} alt="" className="aspect-square w-full object-cover" />
                {pinnedOff > 0 && (
                  <span className="absolute right-0 top-0 rounded-bl-lg bg-momo-soft px-1 text-[11px] font-semibold text-momo">-{pinnedOff}%</span>
                )}
              </span>
              <span className="block truncate px-1.5 pt-1 text-[11px]">{pinned.productName}</span>
              <span className="block px-1.5 text-sm font-bold text-momo">{formatVnd(pinned.price)}</span>
            </button>
            <button
              disabled={pinned.stock <= 0}
              onClick={async () => {
                await cart.addOne(pinned.id);
                setSheet("cart");
              }}
              className="m-1 w-[calc(100%-0.5rem)] cursor-pointer rounded bg-momo py-1 text-xs font-semibold text-white disabled:opacity-40"
            >
              {pinned.stock <= 0 ? "Hết hàng" : "Mua ngay"}
            </button>
          </div>
        )}

      </div>

      <aside aria-label="Chat" className="order-2 flex h-[60vh] min-h-0 flex-col border-gray-200 bg-white p-3 text-gray-900 lg:order-3 lg:h-full lg:w-[24%] lg:min-w-[300px] lg:border-l">
          <h2 className="mb-2 border-b pb-2 text-center font-semibold text-momo">Chat Live</h2>
          <ul ref={listRef} aria-label="Chat trực tiếp" aria-live="polite" className="min-h-0 flex-1 space-y-1.5 overflow-y-auto text-[13px]">
            <li className="w-fit rounded-xl bg-momo-soft px-2.5 py-1">
              <Megaphone aria-hidden className="mr-1 inline h-3.5 w-3.5 text-momo" />
              Chào mừng đến phòng live. Chúc bạn săn được deal hời!
            </li>
            {error && <li role="alert">{error}</li>}
            {messages.map((m, i) => {
              const isShop = m.senderType === "Seller" || m.senderId === livestream.sellerId;
              return (
                <li key={`${m.senderId}-${m.timestamp}-${i}`} className={`w-fit max-w-full break-words rounded-xl px-2.5 py-1 ${m.isAgent ? "bg-sky-100" : isShop ? "bg-momo text-white" : "bg-gray-100"}`}>
                  {m.isAgent && <span className="mr-1 rounded bg-slate-100 px-1 text-xs text-slate-700">Trợ lý AI</span>}
                  {isShop && <span className="mr-1 rounded bg-white px-1 text-[10px] font-bold text-momo">Shop</span>}
                  <span className={`mr-1 font-semibold ${isShop ? "text-white" : "text-momo"}`}>{m.senderName}:</span>
                  {m.message}
                </li>
              );
            })}
          </ul>
          {livestream.description && (
            <p className="mt-1.5 truncate rounded-xl bg-momo-soft px-2.5 py-1.5 text-[13px]">
              <Pin aria-hidden className="mr-1 inline h-3.5 w-3.5 text-momo" />
              <span className="mr-1 rounded bg-momo-accent px-1 text-[10px] font-bold text-white">Host</span>
              {livestream.description}
            </p>
          )}
          <div className="mt-2 flex shrink-0 gap-2 overflow-x-auto [scrollbar-width:none]">
            {QUICK_QUESTIONS.map((q) => (
              <button key={q} onClick={() => send(q)} className="shrink-0 cursor-pointer rounded-full border border-momo-accent px-3 py-1 text-xs text-momo">
                {q}
              </button>
            ))}
          </div>
          <p role="status" className="min-h-4 text-[11px] text-momo">{status}</p>
          <div className="flex items-center gap-1.5">
            <button aria-label="Mở danh sách sản phẩm" onClick={() => setSheet("products")} className="relative flex h-10 w-10 shrink-0 cursor-pointer items-center justify-center rounded bg-momo text-white" title="Sản phẩm">
              <ShoppingBag className="h-5 w-5" />
              <span className="absolute -bottom-1 rounded border border-momo bg-white px-1 text-[10px] font-bold text-momo">{products.length}</span>
            </button>
            <button aria-label="Mở giỏ hàng live" onClick={() => setSheet("cart")} className="relative flex h-10 w-10 shrink-0 cursor-pointer items-center justify-center rounded border border-momo bg-momo-soft text-momo" title="Giỏ hàng live">
              <ShoppingCart className="h-5 w-5" />
              {(cart.cart?.totalItems ?? 0) > 0 && (
                <span className="absolute -bottom-1 rounded bg-momo-accent px-1 text-[10px] font-bold text-white">{cart.cart?.totalItems}</span>
              )}
            </button>
            <button aria-label="Mở đơn hàng đã đặt" onClick={() => setSheet("orders")} className="flex h-10 w-10 shrink-0 cursor-pointer items-center justify-center rounded border border-gray-200 bg-white text-gray-700 hover:border-momo hover:text-momo" title="Đơn đã đặt">
              <Package className="h-5 w-5" />
            </button>
            <form
              className="flex min-w-0 flex-1 items-center rounded-full bg-gray-100 pr-1 focus-within:ring-2 focus-within:ring-momo-accent"
              onSubmit={(e) => {
                e.preventDefault();
                send(draft);
              }}
            >
              <input
                aria-label="Nội dung bình luận"
                value={draft}
                maxLength={150}
                onChange={(e) => setDraft(e.target.value)}
                placeholder="Bạn đang nghĩ gì..."
                className="min-w-0 flex-1 bg-transparent px-4 py-2 text-sm outline-none placeholder:text-gray-400"
              />
              {draft.trim() && (
                <button aria-label="Gửi bình luận" className="cursor-pointer rounded-full bg-momo-accent p-1.5 text-white">
                  <Send className="h-4 w-4" />
                </button>
              )}
            </form>
            <button aria-label="Sao chép liên kết" onClick={share} className={round}>
              <Share2 className="h-5 w-5" />
            </button>
            <button aria-label={`Thả tim (${likes})`} onClick={() => setLikes((n) => n + 1)} className={`${round} relative`}>
              <Heart className={`h-5 w-5 ${likes ? "fill-momo-accent text-momo-accent" : ""}`} />
              {likes > 0 && <span className="absolute -top-2 rounded-full bg-momo-accent px-1.5 text-[10px] text-white">{likes}</span>}
            </button>
          </div>
      </aside>
    </div>
  );
}
