"use client";

import React, { useEffect, useState } from "react";
import Image from "next/image";
import { Card } from "@/components/ui/card";
import { getLivestreamActive } from "@/services/api/livestream/livestream";
import { Livestream } from "@/types/livestream/livestream";
import LoadingCard from "./LoadingCard";
import { useAuth } from "@/lib/AuthContext";
import { useRouter } from "next/navigation";
import { toast } from "sonner";

function LiveStreaming() {
  const { user } = useAuth();
  const router = useRouter();
  const [liveStreamList, setLiveStreamList] = useState<Livestream[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const fetchLive = async () => {
      try {
        const data = await getLivestreamActive();
        setLiveStreamList(data);
      } catch (err) {
        console.error("Lỗi khi tải livestream:", err);
      } finally {
        setLoading(false);
      }
    };

    fetchLive();
  }, []);

  const handleGoLive = (liveId: string) => {
    const currentPath = `/live/${liveId}`;

    if (!user || user.role !== 1) {
      toast.error("Vui lòng đăng nhập.");
      router.push(
        `/authentication/login?redirect=${encodeURIComponent(currentPath)}`
      );
      return;
    }

    router.push(currentPath);
  };

  return (
    <div className="w-full rounded-xl border border-slate-200 bg-white p-4 sm:p-6">
      <h2 className="mb-5 text-xl font-semibold text-slate-900">Đang phát trực tiếp</h2>
      {loading ? (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 pt-2 mb-5">
          {Array.from({ length: 4 }).map((_, index) => (
            <LoadingCard key={index} />
          ))}
        </div>
      ) : (
        <>
          {liveStreamList.length === 0 && (
            <div className="text-center text-gray-500 mb-4">
              Hiện không có phiên live nào
            </div>
          )}

          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 pt-2 gap-2 mb-5">
            {liveStreamList.map((live) => (
              <Card
                key={live.id}
                role="link" tabIndex={0}
                onKeyDown={event => { if (event.key === "Enter") handleGoLive(live.id); }}
                onClick={() => handleGoLive(live.id)}
                className="p-0 hover:shadow-lg transition-all duration-300 cursor-pointer rounded-none hover:scale-102 shadow-none"
              >
                <div className="aspect-square w-full relative overflow-hidden">
                  <Image
                    src={live.thumbnailUrl}
                    alt={live.title}
                    fill
                    className="object-cover"
                  />

                  {/* LIVE Badge */}
                  <div className="absolute top-3 left-3 bg-red-500 text-white px-3 py-1 rounded-full text-xs font-semibold flex items-center space-x-1 z-10 shadow">
                    <div className="w-2 h-2 bg-white rounded-full animate-pulse"></div>
                    <span>LIVE</span>
                  </div>

                  {/* Text overlay */}
                  <div className="absolute bottom-0 left-0 w-full bg-gradient-to-t from-black/70 to-transparent px-3 py-2.5 text-white">
                    <div className="text-base font-medium truncate">
                      {live.shopName}
                    </div>
                    <div className="text-sm text-gray-200 truncate min-h-8">
                      {live.title}
                    </div>
                  </div>
                </div>
              </Card>
            ))}
          </div>
        </>
      )}
    </div>
  );
}

export default LiveStreaming;
