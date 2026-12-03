"use client";

import { useEffect, useRef, useState } from "react";
import { usePathname, useRouter } from "next/navigation";

import { useAuth } from "@/lib/AuthContext";

interface LiveHuntContext {
  liveId?: string;
  shopId?: string;
  productId?: string;
  pageUrl: string;
}

interface LiveHuntWidgetHandle {
  open: () => void;
  close: () => void;
  toggle: () => void;
  setContext: (ctx: LiveHuntContext) => void;
  logout?: () => Promise<void>;
  destroy: () => void;
}

declare global {
  interface Window {
    LiveHunt?: {
      version: string;
      mount: (opts: {
        agentUrl: string;
        accountId: string;
        onLogout: () => void;
        context?: LiveHuntContext;
        onNavigate?: (path: string) => void;
      }) => LiveHuntWidgetHandle;
    };
  }
}

function extractContext(pathname: string): LiveHuntContext {
  const ctx: LiveHuntContext = { pageUrl: pathname || "/" };
  const liveMatch = pathname.match(/^\/live\/([0-9a-f-]{8,})/i);
  if (liveMatch) ctx.liveId = liveMatch[1];
  const storeMatch = pathname.match(/^\/store\/([0-9a-f-]{8,})/i);
  if (storeMatch) ctx.shopId = storeMatch[1];
  const productMatch = pathname.match(/^\/product\/([0-9a-f-]{8,})/i);
  if (productMatch) ctx.productId = productMatch[1];
  return ctx;
}

/**
 * Thin platform-side integration wrapper for the external LiveHunt Agent Web SDK.
 * Contains zero agent logic, prompts, or credentials — loads /sdk/livehunt.js from the LiveHunt server.
 */
export default function LiveHuntEmbed() {
  const { user, loading, logout } = useAuth();
  const accountId = !loading && Number(user?.role) === 1 ? user?.id : undefined;
  const logoutRef = useRef(logout);
  logoutRef.current = logout;
  const pathname = usePathname() || "/";
  const router = useRouter();
  const handleRef = useRef<LiveHuntWidgetHandle | null>(null);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  const routerRef = useRef(router);
  routerRef.current = router;

  const agentUrl = (process.env.NEXT_PUBLIC_LIVEHUNT_URL || "http://localhost:8100").replace(/\/+$/, "");
  const isConnectPopup = pathname.startsWith("/connect-agent");

  useEffect(() => {
    if (!agentUrl || isConnectPopup || loading) return;
    if (!accountId) {
      const signIn = () => routerRef.current.push("/authentication/login?redirect=" + encodeURIComponent(window.location.pathname));
      window.addEventListener("livehunt:open", signIn);
      return () => window.removeEventListener("livehunt:open", signIn);
    }
    let cancelled = false;
    let scriptEl: HTMLScriptElement | null = null;

    let openRequested = false;
    const loadFailed = () => { if (!cancelled) setFailed(true); };
    const mountWidget = () => {
      if (cancelled || handleRef.current) return;
      if (!window.LiveHunt) return loadFailed();
      try {
        handleRef.current = window.LiveHunt.mount({
          agentUrl, accountId,
          onLogout: () => logoutRef.current(),
          context: extractContext(window.location.pathname),
          onNavigate: (path) => {
            if (path.startsWith("/") && !path.startsWith("//")) routerRef.current.push(path);
          },
        });
        setFailed(false);
        if (openRequested) handleRef.current.open();
      } catch { loadFailed(); }
    };

    const existing = document.querySelector<HTMLScriptElement>(`script[data-livehunt-sdk="${agentUrl}"]`);
    if (window.LiveHunt) {
      mountWidget();
    } else if (existing) {
      scriptEl = existing;
      existing.addEventListener("load", mountWidget);
    } else {
      const script = document.createElement("script");
      script.src = `${agentUrl}/sdk/livehunt.js`;
      script.async = true;
      script.dataset.livehuntSdk = agentUrl;
      script.addEventListener("load", mountWidget);
      document.head.appendChild(script);
      scriptEl = script;
    }

    scriptEl?.addEventListener("error", loadFailed);
    const onOpenRequest = () => { openRequested = true; handleRef.current?.open(); };
    const onPlatformLogout = (event: Event) => {
      const ending = handleRef.current?.logout?.();
      if (ending) (event as CustomEvent<Promise<void>[]>).detail.push(ending);
    };
    window.addEventListener("livehunt:platform-logout", onPlatformLogout);
    window.addEventListener("livehunt:open", onOpenRequest);

    return () => {
      cancelled = true;
      scriptEl?.removeEventListener("error", loadFailed);
      if (!window.LiveHunt) scriptEl?.remove();
      scriptEl?.removeEventListener("load", mountWidget);
      window.removeEventListener("livehunt:platform-logout", onPlatformLogout);
      window.removeEventListener("livehunt:open", onOpenRequest);
      handleRef.current?.destroy();
      handleRef.current = null;
    };
  }, [agentUrl, accountId, isConnectPopup, loading, retry]);

  useEffect(() => {
    handleRef.current?.setContext(extractContext(pathname));
  }, [pathname]);

  return failed && !isConnectPopup ? <div role="alert" className="fixed bottom-4 right-4 z-50 rounded-lg border bg-white p-3 text-sm shadow">
    Chưa kết nối được LiveHunt. <button className="font-semibold text-momo" onClick={() => { setFailed(false); setRetry(n => n+1); }}>Thử lại</button>
  </div> : null;
}
