"use client";

import { Suspense, useCallback, useEffect, useState } from "react";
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

function storedAccountId(): string {
  try {
    return JSON.parse(localStorage.getItem("userData") ?? "null")?.id ?? "";
  } catch {
    return "";
  }
}

function ConnectAgentInner() {
  const params = useSearchParams();
  const appId = params.get("app") ?? "";
  const state = params.get("state") ?? "";
  const appName = ["livedeal", "livehunt"].includes(appId) ? "Mo:Live" : appId;
  const editing = state.startsWith("r.");
  const expectedAccount = params.get("accountId");
  const grantedScopes = (params.get("scopes") ?? "").split(",");
  const priorLimits = (() => {
    try { return JSON.parse(params.get("limits") ?? "null"); }
    catch { return null; }
  })();
  const priorMethods: string[] = Array.isArray(priorLimits?.allowedPaymentMethods)
    ? priorLimits.allowedPaymentMethods : [];
  const [scopes, setScopes] = useState<AgentScope[]>(() => editing
    ? SCOPES.filter(s => grantedScopes.includes(s.id)).map(s => s.id) : ["live.read"]);
  const [maxOrderTotalVnd, setMaxOrderTotalVnd] = useState<number>(editing ? priorLimits?.maxOrderTotalVnd ?? 0 : 2000000);
  const [maxOrdersPerDay, setMaxOrdersPerDay] = useState<number>(editing ? priorLimits?.maxOrdersPerDay ?? 0 : 5);
  const [maxCommentsPerLivePerMinute, setMaxCommentsPerLivePerMinute] =
    useState<number>(editing ? priorLimits?.maxCommentsPerLivePerMinute ?? 0 : 2);
  const [methods, setMethods] = useState<string[]>(() => editing
    ? ["COD", "MoMo", "BankTransfer"].filter(m => priorMethods.includes(m)) : ["COD", "MoMo"]);
  const [loading, setLoading] = useState(false);
  const [loggedIn, setLoggedIn] = useState<boolean | null>(null);

  const [wrongRole, setWrongRole] = useState(false);
  const [roleUnknown, setRoleUnknown] = useState(false);
  const [wrongAccount, setWrongAccount] = useState(false);

  const refreshRole = useCallback(() => {
    const role = checkRole();
    setWrongRole(role !== "customer");
    setRoleUnknown(role === "unknown");
    setWrongAccount(editing && storedAccountId() !== expectedAccount);
    return role;
  }, [editing, expectedAccount]);

  useEffect(() => {
    const refresh = () => {
      setLoggedIn(!!localStorage.getItem("token"));
      refreshRole();
    };
    refresh();
    window.addEventListener("storage", refresh);
    return () => window.removeEventListener("storage", refresh);
  }, [refreshRole]);

  const toggle = (id: AgentScope, checked: boolean) =>
    setScopes((prev) =>
      checked ? [...prev, id] : prev.filter((s) => s !== id),
    );

  const invalid = !appId || !state || (editing && !expectedAccount);
  const limitsInvalid =
    !Number.isInteger(maxOrderTotalVnd) ||
    maxOrderTotalVnd < 0 ||
    !Number.isInteger(maxOrdersPerDay) ||
    maxOrdersPerDay < (editing ? 0 : 1) ||
    !Number.isInteger(maxCommentsPerLivePerMinute) ||
    maxCommentsPerLivePerMinute < (editing ? 0 : 1);

  const handleAllow = async () => {
    if (refreshRole() !== "customer" || (editing && storedAccountId() !== expectedAccount)) return;
    setLoading(true);
    try {
      const { redirectUrl } = await authorizeAgentConnect({
        appId,
        scopes,
        limits: {
          maxOrderTotalVnd,
          maxOrdersPerDay,
          allowedPaymentMethods: methods,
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
          {editing ? `Cập nhật quyền của ${appName}` : `Kết nối ${appName} với tài khoản của bạn`}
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
                disabled={s.required && scopes.includes(s.id)}
                onChange={(e) => toggle(s.id, e.target.checked)}
              />
              {s.label}
            </label>
          ))}
          {(!scopes.includes("live.comment") || maxCommentsPerLivePerMinute === 0) && (
            <p className="text-sm text-gray-600">
              Để Mo:Live hỏi và trả lời người bán, chọn quyền gửi bình luận và đặt giới hạn ít nhất 1 bình luận mỗi phút.
            </p>
          )}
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
              min={0}
              className="border rounded px-2 py-1 w-40"
              value={maxOrdersPerDay}
              onChange={(e) => setMaxOrdersPerDay(Number(e.target.value))}
            />
          </label>
          <label className="flex items-center justify-between gap-2">
            Bình luận tối đa mỗi phút mỗi live
            <input
              type="number"
              min={0}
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
              {["COD", "MoMo", ...(editing && priorMethods.includes("BankTransfer") ? ["BankTransfer"] : [])].map(method => (
                <label key={method} className="flex items-center gap-1.5 text-sm">
                  <input
                    type="checkbox"
                    checked={methods.includes(method)}
                    disabled={!editing && method === "COD"}
                    onChange={(e) => setMethods(e.target.checked ? [...methods, method] : methods.filter(m => m !== method))}
                  />
                  {method === "MoMo" ? "Ví MoMo (mô phỏng)" : method === "BankTransfer" ? "Chuyển khoản" : "COD"}
                </label>
              ))}
            </div>
          </div>
        </div>

        {wrongRole && (
          <p className="text-sm text-red-600">
            {roleUnknown
              ? "Không xác định được vai trò tài khoản. Vui lòng đăng xuất và đăng nhập lại bằng tài khoản Khách hàng (Customer) để kết nối Mo:Live."
              : "Chỉ tài khoản Khách hàng (Customer) mới được phép kết nối Mo:Live."}
          </p>
        )}

        {wrongAccount && (
          <p className="text-sm text-red-600">Hãy đăng nhập lại bằng tài khoản đã kết nối với Mo:Live để cập nhật quyền.</p>
        )}
        <Button
          onClick={handleAllow}
          disabled={loading || limitsInvalid || wrongRole || wrongAccount}
          className="bg-momo text-white cursor-pointer hover:bg-momo-accent hover:text-white"
        >
          {loading ? "Đang lưu..." : editing ? "Xác nhận quyền mới" : "Cho phép"}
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
