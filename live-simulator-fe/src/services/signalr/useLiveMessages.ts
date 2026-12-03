"use client";

import { useEffect, useState } from "react";
import { getChatLiveStream } from "@/services/api/livestream/chatsignalR";
import { chatHubService, type LivestreamMessagePayload } from "./chatHub";

type HistoryRow = LivestreamMessagePayload & {id?: string; sentAt?: string; createdAt?: string};

export function useLiveMessages(liveId: string) {
  const [messages, setMessages] = useState<LivestreamMessagePayload[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let active = true;
    let offMessage: (() => void) | undefined;
    const seen = new Map<string, LivestreamMessagePayload>();
    const merge = (rows: HistoryRow[]) => {
      if (!active) return;
      for (const row of rows) {
        const timestamp = row.sentAt ?? row.createdAt ?? row.timestamp;
        const fallback = JSON.stringify([row.senderId, Date.parse(timestamp), row.message]);
        const id = row.id ?? row.messageId ?? fallback;
        if (id !== fallback) seen.delete(fallback);
        seen.set(id, { ...row, timestamp, isAgent: row.isAgent || row.senderType === "Agent" });
      }
      setMessages([...seen.values()].sort((a,b) => Date.parse(a.timestamp) - Date.parse(b.timestamp)));
    };
    const sync = async () => {
      await chatHubService.joinLivestream(liveId);
      const page = await getChatLiveStream(liveId);
      if (active) { merge(page.items); setError(""); }
    };
    const failed = () => { if (active) setError("Chưa đồng bộ được bình luận. Kiểm tra kết nối và tải lại trang."); };
    setMessages([]); setLoading(true); setError("");
    const offReconnect = chatHubService.onRestored(() => { void sync().catch(failed); });
    void (async () => {
      await chatHubService.ensureStarted();
      if (!active) return;
      offMessage = chatHubService.onReceiveLivestreamMessage(m => merge([m]));
      await sync();
    })().catch(failed).finally(() => { if (active) setLoading(false); });
    return () => {
      active = false;
      offReconnect(); offMessage?.();
      void chatHubService.leaveLivestream(liveId).catch(() => {});
    };
  }, [liveId]);
  return { messages, loading, error };
}
