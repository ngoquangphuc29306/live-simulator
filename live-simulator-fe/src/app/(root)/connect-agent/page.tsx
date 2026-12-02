"use client";

import { Suspense, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import {
  AgentScope,
  authorizeAgentConnect,
} from "@/services/api/agent/agentGrant";

const SCOPES: { id: AgentScope; label: string; required?: boolean }[] = [
  { id: "live.read", label: "Xem live, giỏ live, sản phẩm, voucher", required: true },
  { id: "live.comment", label: "Gửi bình luận vào live (nhãn Agent)" },
  { id: "cart.write", label: "Thêm / xoá sản phẩm trong giỏ live của bạn" },
  { id: "order", label: "Đặt đơn từ live, xem và huỷ đơn do Agent tạo" },
  { id: "voucher.claim", label: "Lưu voucher công khai vào ví" },
];

type RoleCheck = "customer" | "unknown" | "other";

const checkRole = (): RoleCheck => {
  try {
    const raw = JSON.parse(localStorage.getItem("userData") ?? "null")?.role;
    if (typeof raw !== "number" && typeof raw !== "string") return "unknown";
    return raw === 1 || String(raw) === "1" || String(raw).toLowerCase() === "customer"
      ? "customer"
      : "other";
  } catch {
    return "unknown";
  }
};

function ConnectAgentInner() {
  const params = useSearchParams();
  const appId = params.get("app") ?? "";
  const state = params.get("state") ?? "";
  const [scopes, setScopes] = useState<AgentScope[]>(["live.read"]);
  const [maxOrderTotalVnd, setMaxOrderTotalVnd] = useState(2000000);
  const [maxOrdersPerDay, setMaxOrdersPerDay] = useState(5);
  const [maxCommentsPerLivePerMinute, setMaxCommentsPerLivePerMinute] =
    useState(2);
  const [allowMoMoDemo, setAllowMoMoDemo] = useState(true);
  const [loading, setLoading] = useState(false);
  const [loggedIn, setLoggedIn] = useState<boolean | null>(null);

  const [wrongRole, setWrongRole] = useState(false);
  const [roleUnknown, setRoleUnknown] = useState(false);

  const refreshRole = () => {
    const role = checkRole();
    setWrongRole(role !== "customer");
    setRoleUnknown(role === "unknown");
    return role;
  };

  useEffect(() => {
    setLoggedIn(!!localStorage.getItem("token"));
    refreshRole();
  }, []);

  const toggle = (id: AgentScope, checked: boolean) =>
    setScopes((prev) =>
      checked ? [...prev, id] : prev.filter((s) => s !== id),
    );

  const invalid = !appId || !state;
  const limitsInvalid =
    !Number.isInteger(maxOrderTotalVnd) ||
    maxOrderTotalVnd < 0 ||
    !Number.isInteger(maxOrdersPerDay) ||
    maxOrdersPerDay < 1 ||
    !Number.isInteger(maxCommentsPerLivePerMinute) ||
    maxCommentsPerLivePerMinute < 1;

  const handleAllow = async () => {
    if (refreshRole() !== "customer") return;
    setLoading(true);
    try {
      const { redirectUrl } = await authorizeAgentConnect({
        appId,
        scopes,
        limits: {
          maxOrderTotalVnd,
          maxOrdersPerDay,
          allowedPaymentMethods: allowMoMoDemo ? ["COD", "MoMo"] : ["COD"],
          maxCommentsPerLivePerMinute,
        },
        state,
      });
      const parsed = new URL(redirectUrl);
      if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
        throw new Error("Invalid redirect protocol");
      }
      window.location.href = parsed.toString();
    } catch (error) {
      console.error("Authorize agent error:", error);
      toast.error("Không thể kết nối ứng dụng. Vui lòng thử lại.");
      setLoading(false);
    }
  };

  if (invalid) {
    return (
      <div className="max-w-xl mx-auto py-10">
        <Card className="p-6">Liên kết kết nối không hợp lệ.</Card>
      </div>
    );
  }

  if (loggedIn === null) return null;

  if (!loggedIn) {
    return (
      <div className="max-w-xl mx-auto py-10">
        <Card className="p-6 flex flex-col gap-4">
          <h1 className="text-xl font-semibold">Bạn cần đăng nhập</h1>
          <p className="text-sm text-gray-600">
            Hãy đăng nhập bằng tài khoản người mua ở một tab mới, rồi quay lại
            trang này và bấm &quot;Tôi đã đăng nhập&quot;. Liên kết kết nối
            vẫn được giữ nguyên.
          </p>
          <a
            href="/authentication/login"
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex justify-center rounded-md bg-momo text-white px-4 py-2 hover:bg-momo-accent"
          >
            Đăng nhập
          </a>
          <Button
            variant="outline"
            className="cursor-pointer"
            onClick={() => {
              setLoggedIn(!!localStorage.getItem("token"));
              refreshRole();
            }}
          >
            Tôi đã đăng nhập
          </Button>
        </Card>
      </div>
    );
  }

  return (
    <div className="max-w-xl mx-auto py-10">
      <Card className="p-6 flex flex-col gap-4">
        <h1 className="text-xl font-semibold">
          Kết nối ứng dụng &quot;{appId}&quot; với tài khoản của bạn
        </h1>
        <p className="text-sm text-gray-600">
          Ứng dụng sẽ hành động thay bạn trong phạm vi quyền và giới hạn dưới
          đây. Bạn có thể thu hồi bất cứ lúc nào ở mục &quot;Ứng dụng đã kết
          nối&quot;.
        </p>

        <div className="flex flex-col gap-2">
          <p className="font-medium">Quyền</p>
          {SCOPES.map((s) => (
            <label key={s.id} className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={scopes.includes(s.id)}
                disabled={s.required}
                onChange={(e) => toggle(s.id, e.target.checked)}
              />
              {s.label}
            </label>
          ))}
        </div>

        <div className="flex flex-col gap-2 text-sm">
          <p className="font-medium">Giới hạn</p>
          <label className="flex items-center justify-between gap-2">
            Tổng tiền tối đa mỗi đơn (VND)
            <input
              type="number"
              min={0}
              step={1000}
              className="border rounded px-2 py-1 w-40"
              value={maxOrderTotalVnd}
              onChange={(e) => setMaxOrderTotalVnd(Number(e.target.value))}
            />
          </label>
          <label className="flex items-center justify-between gap-2">
            Số đơn tối đa mỗi ngày
            <input
              type="number"
              min={1}
              className="border rounded px-2 py-1 w-40"
              value={maxOrdersPerDay}
              onChange={(e) => setMaxOrdersPerDay(Number(e.target.value))}
            />
          </label>
          <label className="flex items-center justify-between gap-2">
            Bình luận tối đa mỗi phút mỗi live
            <input
              type="number"
              min={1}
              className="border rounded px-2 py-1 w-40"
              value={maxCommentsPerLivePerMinute}
              onChange={(e) =>
                setMaxCommentsPerLivePerMinute(Number(e.target.value))
              }
            />
          </label>
          <div className="flex items-center justify-between gap-2">
            <span>Phương thức thanh toán cho phép</span>
            <div className="flex items-center gap-3">
              <label className="flex items-center gap-1.5 text-sm">
                <input type="checkbox" checked disabled />
                COD
              </label>
              <label className="flex items-center gap-1.5 text-sm">
                <input
                  type="checkbox"
                  checked={allowMoMoDemo}
                  onChange={(e) => setAllowMoMoDemo(e.target.checked)}
                />
                Ví MoMo
              </label>
            </div>
          </div>
        </div>

        {wrongRole && (
          <p className="text-sm text-red-600">
            {roleUnknown
              ? "Không xác định được vai trò tài khoản. Vui lòng đăng xuất và đăng nhập lại bằng tài khoản Khách hàng (Customer) để kết nối LiveHunt Agent."
              : "Chỉ tài khoản Khách hàng (Customer) mới được phép kết nối LiveHunt Agent."}
          </p>
        )}

        <Button
          onClick={handleAllow}
          disabled={loading || limitsInvalid || wrongRole}
          className="bg-momo text-white cursor-pointer hover:bg-momo-accent hover:text-white"
        >
          {loading ? "Đang kết nối..." : "Cho phép"}
        </Button>
      </Card>
    </div>
  );
}

export default function ConnectAgentPage() {
  return (
    <Suspense>
      <ConnectAgentInner />
    </Suspense>
  );
}
