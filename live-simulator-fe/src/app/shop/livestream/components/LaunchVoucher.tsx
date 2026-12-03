"use client";

import { useState } from "react";
import { Ticket } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { getVouchersByShop, launchVoucher } from "@/services/api/voucher/voucher";
import { Voucher } from "@/types/voucher/voucher";

export function LaunchVoucher({ shopId, livestreamId }: { shopId: string; livestreamId: string }) {
  const [vouchers, setVouchers] = useState<Voucher[] | null>(null);

  const [launching, setLaunching] = useState(false);

  const load = async (open: boolean) => {
    if (!open) return;
    setVouchers(null);
    try {
      const page = await getVouchersByShop(shopId, { isExpired: false, pageNumber: 1, pageSize: 20 });
      setVouchers(page.items);
    } catch {
      setVouchers([]);
      toast.error("Không tải được danh sách voucher");
    }
  };

  const launch = async (voucher: Voucher) => {
    if (launching) return;
    setLaunching(true);
    try {
      await launchVoucher(voucher.id, livestreamId);
      toast.success(`Đã tung mã ${voucher.code}`);
    } catch {
      toast.error(`Không tung được mã ${voucher.code}. Kiểm tra hạn dùng và trạng thái phiên.`);
    } finally { setLaunching(false); }
  };

  return (
    <DropdownMenu onOpenChange={load}>
      <DropdownMenuTrigger asChild>
        <Button disabled={launching} variant="secondary" className="cursor-pointer">
          <Ticket className="h-4 w-4" />
          {launching ? "Đang tung mã…" : "Tung mã"}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuLabel>
          {vouchers === null ? "Đang tải..." : vouchers.length === 0 ? "Shop chưa có voucher còn hạn" : "Chọn mã để tung"}
        </DropdownMenuLabel>
        {vouchers?.map((voucher) => (
          <DropdownMenuItem key={voucher.id} className="cursor-pointer" onSelect={() => launch(voucher)}>
            {voucher.code} · giảm {voucher.type === 1 ? `${voucher.value}%` : `${voucher.value.toLocaleString("vi-VN")}đ`}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
