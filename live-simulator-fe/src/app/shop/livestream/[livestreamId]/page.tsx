"use client";

import React, { useState, useEffect } from "react";
import {
  LiveKitRoom,
  // VideoConference,
  RoomAudioRenderer,
} from "@livekit/components-react";
import "@livekit/components-styles";
import { StopCircle, ZoomIn, ZoomOut } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  getLivestreamById,
  endLivestreamById,
  startLivestreamById,
  getJoinLivestream,
} from "@/services/api/livestream/livestream";
import { Livestream } from "@/types/livestream/livestream";
import { useParams, useRouter } from "next/navigation";
import LoadingScreen from "@/components/common/LoadingScreen";

import { ViewerCount } from "../components/ViewCount";
import { HostOnlyView } from "../components/HostOnlyView";
import { ControlButtons } from "../components/ControlButtons";
import ChatLive from "../components/ChatLive";
import ProductLiveStream from "../components/ProductLiveStream";
import { useLivestreamProducts } from "@/services/signalr/useLivestreamProducts";
import PinProductHost from "../components/PinProductHost";
import { LaunchVoucher } from "../components/LaunchVoucher";
import { useSellerLiveOrders } from "../components/useSellerLiveOrders";
import { SellerOrderToastOverlay } from "../components/SellerOrderToastOverlay";
import { SellerLiveOrdersPanel } from "../components/SellerLiveOrdersPanel";

async function studioLive(id: string): Promise<Livestream> {
  const live = await getLivestreamById(id);
  if (live.status && !live.actualEndTime) {
    const joined = await getJoinLivestream(id, true);
    return { ...live, joinToken: joined.joinToken };
  }
  return live;
}

export default function SellerLiveStream() {
  const { livestreamId } = useParams<{ livestreamId: string }>();

  const router = useRouter();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [livestream, setLivestream] = useState<Livestream | null>(null);

  const catalog = useLivestreamProducts(livestream?.status ? livestream.id : undefined);
  const [isConnected, setIsConnected] = useState(false);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [leftTab, setLeftTab] = useState<"products" | "orders">("products");

  const liveOrders = useSellerLiveOrders(livestream?.shopId, livestream?.id);
  const [studioError, setStudioError] = useState("");
  const [starting, setStarting] = useState(false);

  useEffect(() => {
    let active = true;
    const fetchLivestreamData = async () => {
      try {
        setLoading(true);
        const response = await studioLive(livestreamId);
        if (active) setLivestream(response);
      } catch {
        if (active) setError("Không mở được studio. Kiểm tra kết nối và đăng nhập đúng tài khoản chủ phiên.");
      } finally {
        if (active) setLoading(false);
      }
    };

    setError(null);
    void fetchLivestreamData();
    return () => { active = false; };
  }, [livestreamId]);

  async function start() {
    setStarting(true);
    setStudioError("");
    try {
      await startLivestreamById(livestreamId);
      setLivestream(await studioLive(livestreamId));
    } catch { setStudioError("Không thể bắt đầu. Kiểm tra quyền chủ phiên và trạng thái live, rồi tải lại trang."); }
    finally { setStarting(false); }
  }

  const handleEndLivestream = async () => {
    if (window.confirm("Bạn có chắc chắn muốn kết thúc buổi phát sóng?")) {
      try {
        await endLivestreamById(livestreamId);
        router.push(`/shop/livestream/${livestreamId}/review-livestream`);
      } catch (err) {
        setStudioError("Không thể kết thúc phiên. " + String(err));
      }
    }
  };

  if (loading) {
    return <LoadingScreen />;
  }

  if (error || !livestream) {
    return (
      <div className="text-center mt-10">
        <p className="text-red-500 font-semibold">
          {error || "Không thể tải Livestream"}
        </p>
        <Button
          onClick={() => router.push("/shop/livestreams")}
          className="mt-4"
        >
          Quay lại Dashboard
        </Button>
      </div>
    );
  }

  return (
    <div className="w-full h-[92vh] flex bg-[#F5F5F5] ">
      <div className=" w-full h-full rounded-none overflow-hidden relative ">
        {studioError && <div role="alert" className="absolute top-0 left-1/4 z-50 rounded bg-red-100 p-2 text-red-900">{studioError} <button onClick={() => window.location.reload()}>Tải lại</button></div>}
        {livestream.status && livestream.joinToken ? (
            <LiveKitRoom
              serverUrl={process.env.NEXT_PUBLIC_LIVEKIT_URL || "ws://localhost:7880"}
              token={livestream.joinToken}
              connect
              connectOptions={{
                autoSubscribe: false,
              }}
              onConnected={() => setIsConnected(true)}
              onDisconnected={() => setIsConnected(false)}
              onError={(error) => {
                setStudioError("Không kết nối được LiveKit. Kiểm tra mạng và quyền vào phòng. " + error.message);
              }}
              audio={false}
              video={false}
            >
              <div className="flex w-full bg-black h-full">
                {!isFullscreen && (
                  <div className="w-[23%] min-w-[270px] flex flex-col bg-white border-r border-gray-200 h-full min-h-0">
                    <div
                      role="tablist"
                      aria-label="Sản phẩm và đơn live"
                      className="grid grid-cols-2 border-b border-gray-200 bg-white shrink-0"
                    >
                      <button
                        type="button"
                        role="tab"
                        aria-selected={leftTab === "products"}
                        onClick={() => setLeftTab("products")}
                        className={`cursor-pointer py-3 text-xs font-semibold border-b-2 transition-colors ${
                          leftTab === "products"
                            ? "border-momo text-momo bg-pink-50/40"
                            : "border-transparent text-gray-500 hover:text-gray-800"
                        }`}
                      >
                        Sản phẩm
                      </button>
                      <button
                        type="button"
                        role="tab"
                        aria-selected={leftTab === "orders"}
                        onClick={() => {
                          setLeftTab("orders");
                          liveOrders.markOrdersSeen();
                        }}
                        className={`cursor-pointer py-3 text-xs font-semibold border-b-2 transition-colors flex items-center justify-center gap-1.5 ${
                          leftTab === "orders"
                            ? "border-momo text-momo bg-pink-50/40"
                            : "border-transparent text-gray-500 hover:text-gray-800"
                        }`}
                      >
                        <span>Đơn live</span>
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] font-bold tabular-nums ${
                            liveOrders.unreadCount > 0
                              ? "bg-momo-accent text-white"
                              : "bg-gray-100 text-gray-700"
                          }`}
                        >
                          {liveOrders.activeOrderCount}
                        </span>
                      </button>
                    </div>
                    <div className="flex-1 min-h-0 overflow-hidden">
                      {leftTab === "products" ? (
                        <ProductLiveStream livestreamId={livestream.id} catalog={catalog} />
                      ) : (
                        <SellerLiveOrdersPanel
                          orders={liveOrders.orders}
                          loading={liveOrders.loading}
                          activeOrderCount={liveOrders.activeOrderCount}
                          totalRevenue={liveOrders.totalRevenue}
                          onRefresh={liveOrders.refresh}
                        />
                      )}
                    </div>
                  </div>
                )}

                {/* Center video broadcast area */}
                <div className="flex-1 min-w-0 bg-black relative flex flex-col h-full overflow-hidden">
                  <div className="bg-black w-full flex justify-between items-center shrink-0">
                    <div className="py-3 flex items-center gap-2">
                      <ViewerCount livestreamId={livestream.id} />
                      <button
                        type="button"
                        onClick={() => {
                          setIsFullscreen(false);
                          setLeftTab("orders");
                          liveOrders.markOrdersSeen();
                        }}
                        className="cursor-pointer rounded border border-white/20 bg-white/10 px-2.5 py-1 text-xs font-semibold text-white hover:bg-white/20"
                      >
                        Đơn chốt: {liveOrders.activeOrderCount}
                      </button>
                    </div>
                    <div className="flex gap-2 py-3">
                      <Button
                        className="cursor-pointer"
                        variant="secondary"
                        onClick={() => setIsFullscreen(!isFullscreen)}
                      >
                        {isFullscreen ? <ZoomOut /> : <ZoomIn />}
                      </Button>

                      <LaunchVoucher shopId={livestream.shopId} livestreamId={livestream.id} />
                      <Button
                        variant="destructive"
                        onClick={handleEndLivestream}
                        className="mr-2 cursor-pointer"
                      >
                        <StopCircle className="h-4 w-4" />
                        Kết thúc
                      </Button>
                    </div>
                  </div>
                  <ControlButtons />
                  {isConnected ? (
                    <div className="flex-1 relative min-h-0 overflow-hidden">
                      <HostOnlyView isFullscreen={isFullscreen} />
                      <RoomAudioRenderer />
                      <div className="top-10 left-4  absolute z-10">
                        <PinProductHost current={catalog.products.find(p => p.isPin)} />
                      </div>

                      {/* Real-time translucent popup ONLY for seller/host */}
                      <SellerOrderToastOverlay
                        toasts={liveOrders.toasts}
                        onDismiss={liveOrders.dismissToast}
                        onSelectOrder={() => {
                          setIsFullscreen(false);
                          setLeftTab("orders");
                          liveOrders.markOrdersSeen();
                        }}
                      />

                      <div className="absolute bottom-0 left-0 px-4 w-full bg-gradient-to-t from-black/75 to-transparent py-4 text-white">
                        <h3 className="text-xl font-bold mb-1.5">
                          {livestream.title}
                        </h3>
                        <p className="text-sm mb-2 opacity-80">
                          {livestream.description}
                        </p>
                        {livestream.tags && (
                          <p className="text-xs bg-white text-black opacity-85 px-3 py-0.5 rounded w-fit">
                            #{livestream.tags}
                          </p>
                        )}
                      </div>
                    </div>
                  ) : (
                    <div className="flex flex-1 flex-col items-center justify-center text-white p-4 text-center relative">
                      <h2 className="text-xl font-bold">
                        🔴 Đang kết nối livestream
                      </h2>
                      <p className="mt-2">Vui lòng đợi trong giây lát...</p>
                      <SellerOrderToastOverlay
                        toasts={liveOrders.toasts}
                        onDismiss={liveOrders.dismissToast}
                        onSelectOrder={() => {
                          setIsFullscreen(false);
                          setLeftTab("orders");
                          liveOrders.markOrdersSeen();
                        }}
                      />
                    </div>
                  )}
                </div>
                <div className="w-[22%] min-w-[260px] h-full">
                  <ChatLive livestreamId={livestream.id} />
                </div>
              </div>
            </LiveKitRoom>
        ) : (
          <div className="flex flex-col items-center justify-center text-white h-[70vh] p-4 text-center">
            <h2 className="text-xl font-bold">{livestream.actualEndTime ? "Phiên đã kết thúc" : livestream.status ? "Thiếu quyền phát của chủ phiên" : "Livestream chưa bắt đầu"}</h2>
            {!livestream.actualEndTime && !livestream.status && <Button disabled={starting} onClick={start} className="mt-4">{starting ? "Đang bắt đầu…" : "Bắt đầu livestream"}</Button>}
          </div>
        )}
      </div>
    </div>
  );
}
