"use client";

import { useAuth } from "@/lib/AuthContext";

export default function LogoutPage() {
  const { logout, user } = useAuth();
  return <main className="mx-auto max-w-sm space-y-4 p-6">
    <h1 className="text-xl font-semibold">Đăng xuất tài khoản nền tảng</h1>
    <p>{user?.fullname || user?.username} · Các nhiệm vụ đã ủy quyền vẫn tiếp tục.</p>
    <button className="rounded bg-momo px-4 py-2 text-white" onClick={logout}>Đăng xuất và chọn tài khoản</button>
  </main>;
}
