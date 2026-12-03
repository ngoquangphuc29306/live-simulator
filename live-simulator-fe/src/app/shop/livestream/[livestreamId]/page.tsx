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
              <div className="flex w-full bg-black  h-full">
                {!isFullscreen && (
                  <div className="w-[20%]">
                    <ProductLiveStream livestreamId={livestream.id} catalog={catalog} />
                  </div>
                )}

                {/* <VideoConference /> */}
                <div
                  className={`${
                    isFullscreen ? "flex-1" : "w-[60%]"
                  } bg-black relative flex min-h-0 flex-col`}
                >
                  <div className="bg-black w-full flex justify-between">
                    <div className=" py-4">
                      <ViewerCount livestreamId={livestream.id} />
                    </div>
                    <div className="flex gap-2 py-4">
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

                      <div className="absolute bottom-0 left-0 px-4 w-full bg-gradient-to-t from-black/70 to-transparent py-4 text-white">
                        <h3 className="text-2xl font-bold mb-3">
                          {livestream.title}
                        </h3>
                        <p className="text-base mb-5 opacity-80">
                          {livestream.description}
                        </p>
                        <p className="text-sm bg-white text-black opacity-80 px-5 py-1 rounded-full w-fit">
                          #{livestream.tags}
                        </p>
                      </div>
                    </div>
                  ) : (
                    <div className="flex flex-col items-center justify-center text-white h-[70vh] p-4 text-center">
                      <h2 className="text-xl font-bold">
                        🔴 Đang kết nối livestream
                      </h2>
                      <p className="mt-2">Vui lòng đợi trong giây lát...</p>
                    </div>
                  )}
                </div>
                <div className="w-[20%] min-w-0">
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
