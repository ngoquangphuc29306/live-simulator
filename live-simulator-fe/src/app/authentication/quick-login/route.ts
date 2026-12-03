import { NextResponse } from "next/server";

export const dynamic = "force-dynamic";

function demoAccounts() {
  const shopUser = process.env.DEMO_BOUTIQUE_USERNAME;
  const shopPassword = process.env.DEMO_BOUTIQUE_PASSWORD;
  const buyerPassword = process.env.DEMO_LIINHNGUYEN_PASSWORD;
  if (process.env.DEMO_MODE !== "true" || !shopUser || !shopPassword || !buyerPassword) return null;
  return {
    boutique: { username: shopUser, password: shopPassword, role: 2 },
    buyer: { username: "LiinhNguyen", password: buyerPassword, role: 1 },
  };
}

function reply(data: unknown, status = 200) {
  return NextResponse.json(data, { status, headers: { "Cache-Control": "no-store" } });
}

export function GET() {
  return reply({ enabled: Boolean(demoAccounts()) });
}

export async function POST(request: Request) {
  const accounts = demoAccounts();
  if (!accounts) return reply({ message: "Đăng nhập nhanh chưa được bật." }, 404);
  if (!request.headers.get("content-type")?.startsWith("application/json")) return reply({}, 415);
  const body = await request.json().catch(() => null);
  const profile = body?.profile;
  if (profile !== "boutique" && profile !== "buyer") return reply({}, 400);
  const selected = profile === "boutique" ? accounts.boutique : accounts.buyer;
  const base = process.env.PLATFORM_LOGIN_API_BASE || process.env.NEXT_PUBLIC_API_BASE_URL;
  try {
    const response = await fetch(base + "/auth/login", {
      method: "POST", headers: { "Content-Type": "application/json" }, cache: "no-store",
      redirect: "error", signal: AbortSignal.timeout(10000),
      body: JSON.stringify({ username: selected.username, password: selected.password }),
    });
    const data = (await response.json()).data;
    if (!response.ok || !data?.token || !data.refreshToken || Number(data.account?.role) !== selected.role
        || data.account.username?.toLowerCase() !== selected.username.toLowerCase()
        || (profile === "boutique" && !data.account.shopId)) {
      return reply({ message: "Tài khoản dùng thử chưa sẵn sàng." }, 503);
    }
    const { id, username, role, fullname, shopId, avatarURL, email, phoneNumber, isActive, isVerified } = data.account;
    return reply({ data: { token: data.token, refreshToken: data.refreshToken,
      account: { id, username, role, fullname, shopId, avatarURL, email, phoneNumber, isActive, isVerified } } });
  } catch {
    return reply({ message: "Chưa kết nối được LiveHunt. Hãy thử lại." }, 503);
  }
}
