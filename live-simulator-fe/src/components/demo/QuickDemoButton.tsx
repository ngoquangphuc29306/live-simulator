"use client";

import { useState } from "react";
import { isAxiosError } from "axios";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { createDemoKit, DemoKit } from "@/services/api/agent/demo";

const copy = async (text: string) => {
  try {
    await navigator.clipboard.writeText(text);
    toast.success("Đã sao chép!");
  } catch {
    toast.error("Không sao chép được.");
  }
};

function Credential({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-center gap-2">
      <span>
        {label}: <span className="font-mono">{value}</span>
      </span>
      <Button
        type="button"
        variant="outline"
        size="sm"
        className="cursor-pointer"
        onClick={() => copy(value)}
      >
        Sao chép
      </Button>
    </div>
  );
}

export default function QuickDemoButton() {
  const [loading, setLoading] = useState(false);
  const [kit, setKit] = useState<DemoKit | null>(null);

  const handleClick = async () => {
    setLoading(true);
    try {
      setKit(await createDemoKit());
    } catch (error) {
      if (isAxiosError(error) && error.response?.status === 429) {
        toast.error("Bạn tạo bộ demo quá nhiều lần, thử lại sau.");
      } else {
        toast.error("Tạo bộ demo thất bại!");
      }
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="flex flex-col gap-3 items-start">
      <Button
        onClick={handleClick}
        disabled={loading}
        className="bg-momo text-white shadow cursor-pointer hover:bg-momo-accent hover:text-white"
      >
        {loading ? "Đang tạo..." : "Tạo bộ demo"}
      </Button>
      {kit && (
        <div className="grid sm:grid-cols-2 gap-3 text-sm bg-white rounded-lg p-4 shadow">
          <div>
            <p className="font-semibold">Người bán</p>
            <Credential label="Tên đăng nhập" value={kit.seller.username} />
            <Credential label="Mật khẩu" value={kit.seller.password} />
          </div>
          <div>
            <p className="font-semibold">Người mua</p>
            <Credential label="Tên đăng nhập" value={kit.buyer.username} />
            <Credential label="Mật khẩu" value={kit.buyer.password} />
          </div>
        </div>
      )}
    </div>
  );
}
