import React from "react";
import { chatHubService } from "@/services/signalr/chatHub";
import { useLiveMessages } from "@/services/signalr/useLiveMessages";
import { Card, CardContent, CardFooter, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Send, Store, UserRound } from "lucide-react";
import Image from "next/image";
// import { useAuth } from "@/lib/AuthContext";
import { getLivestreamById } from "@/services/api/livestream/livestream";
import { useRouter } from "next/navigation";

function ChatLive({
  livestreamId,
  disabledInput = false,
}: {
  livestreamId: string;
  disabledInput?: boolean;
}) {
  const router = useRouter();
  // const { user } = useAuth();
  const [newMessage, setNewMessage] = React.useState("");
  const { messages, loading, error } = useLiveMessages(livestreamId);
  const listRef = React.useRef<HTMLDivElement | null>(null);
  // Track seen messages to prevent duplicates from double broadcasts or duplicate handlers
  const [sellerId, setSellerId] = React.useState<string | null>(null);
  // Always scroll to bottom when messages change
  React.useEffect(() => {
    const el = listRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
  }, [messages]);

  React.useEffect(() => {
    let active = true;
    getLivestreamById(livestreamId).then(live => { if (active) setSellerId(live.sellerId || live.shopId); }).catch(() => {});
    return () => { active = false; };
  }, [livestreamId]);

  const latest = messages.at(-1);
  React.useEffect(() => {
    let active = true;
    if (latest?.senderId === "00000000-0000-0000-0000-000000000000") {
      getLivestreamById(livestreamId).then(live => {
        if (active && live.actualEndTime) router.push(`/shop/livestream/${livestreamId}/review-livestream`);
      }).catch(() => {});
    }
    return () => { active = false; };
  }, [latest, livestreamId, router]);

  const handleMessageSend = async () => {
    if (disabledInput) return;
    if (!newMessage.trim()) return;
    const text = newMessage.trim();
    try {
      // Send via SignalR only; avoid REST to prevent double-broadcasting
      await chatHubService.sendLivestreamMessage(livestreamId, text);
      // Clear input only after successful send so UI waits for realtime event to render message
      setNewMessage("");
    } catch (e) {
      console.error("Send message failed", e);
    }
  };

  return (
    <Card className="bg-white border  flex flex-col h-full rounded-none py-0 gap-0">
      <CardTitle className="border-b py-4 text-black text-center">
        Chat Live
      </CardTitle>
      <CardContent className="p-0 flex-1 overflow-hidden">
        <div className="flex flex-col h-full">
          <div
            ref={listRef}
            className="flex-1 overflow-y-auto w-full  overflow-x-hidden px-3 py-2 space-y-3.5 text-sm"
          >
            {loading && (
              <div className="text-center text-gray-400 text-xs">
                Đang tải đoạn chat...
              </div>
            )}
            {!loading && messages.length === 0 && (
              <div className="text-center text-gray-400 text-xs">
                Chưa có tin nhắn
              </div>
            )}
            {error && <p role="alert">{error}</p>}
            {messages.map((m, idx) => (
              <div key={idx} className={`flex items-start gap-2 ${m.isAgent ? "rounded-lg bg-sky-50 p-1" : ""}`}>
                {/* Avatar / Icon */}
                {m.isAgent ? (
                  <div role="img" aria-label="Agent" className="h-6 w-6 flex items-center justify-center rounded-full bg-sky-100 shrink-0">
                    🤖
                  </div>
                ) : m.senderType === "Shop" ||
                m.senderType === "Moderator" ||
                (sellerId && m.senderId === sellerId) ? (
                  <div className="h-6 w-6 flex items-center justify-center rounded-full bg-momo-soft overflow-hidden shrink-0">
                    <Store className="h-4 w-4 text-momo" />
                  </div>
                ) : m.senderAvatarUrl ? (
                  <Image
                    src={m.senderAvatarUrl}
                    alt={m.senderName || "User"}
                    className="h-6 w-6 object-cover rounded-full"
                    width={24}
                    height={24}
                  />
                ) : (
                  <div className="h-6 w-6 flex items-center justify-center rounded-full bg-gray-100 overflow-hidden shrink-0">
                    <UserRound className="h-4 w-4 text-gray-500" />
                  </div>
                )}

                {/* Message */}
                <div className="flex-1 text-[13px] leading-snug break-words whitespace-pre-line">
                  <span className="text-slate-500 font-semibold mr-1">
                    {m.isAgent ? "LiveHunt · " : ""}{m.senderName}:
                  </span>
                  {m.message}
                </div>
              </div>
            ))}
          </div>
        </div>
      </CardContent>
      <CardFooter className="py-4 border-t h-fit">
        <div className="relative w-full">
          <textarea
            rows={3}
            placeholder={
              disabledInput
                ? "Livestream chưa bắt đầu - Chat tạm khóa"
                : "Nhập tin nhắn..."
            }
            value={newMessage}
            onChange={(e) => setNewMessage(e.target.value)}
            onKeyDown={(e) => {
              if (!disabledInput && e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                handleMessageSend();
              }
            }}
            disabled={disabledInput}
            aria-disabled={disabledInput}
            className={`w-full pb-5 border rounded-md p-2 text-sm resize-none focus:outline-none focus:ring-2 focus:ring-gray-400 ${
              disabledInput ? "opacity-60 cursor-not-allowed bg-gray-50" : ""
            }`}
          />
          <Button
            type="button"
            onClick={handleMessageSend}
            aria-label="Gửi tin nhắn"
            disabled={disabledInput}
            className={`absolute bottom-2 right-1 bg-white hover:bg-white text-momo p-0 flex items-center justify-center ${
              disabledInput ? "opacity-60 cursor-not-allowed" : "cursor-pointer"
            }`}
          >
            <Send size={32} />
          </Button>
        </div>
      </CardFooter>
    </Card>
  );
}

export default ChatLive;
