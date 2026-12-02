"use client";

import { useEffect, useRef } from "react";
import { usePathname, useRouter } from "next/navigation";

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
  destroy: () => void;
}

declare global {
  interface Window {
    LiveHunt?: {
      version: string;
      mount: (opts: {
        agentUrl: string;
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
  const pathname = usePathname() || "/";
  const router = useRouter();
  const handleRef = useRef<LiveHuntWidgetHandle | null>(null);
  const routerRef = useRef(router);
  routerRef.current = router;

  const agentUrl = (process.env.NEXT_PUBLIC_LIVEHUNT_URL || "http://localhost:8100").replace(/\/+$/, "");
  const isConnectPopup = pathname.startsWith("/connect-agent");

  useEffect(() => {
    if (!agentUrl || isConnectPopup) return;
    let cancelled = false;
    let scriptEl: HTMLScriptElement | null = null;

    const mountWidget = () => {
      if (cancelled || handleRef.current || !window.LiveHunt) return;
      handleRef.current = window.LiveHunt.mount({
        agentUrl,
        context: extractContext(window.location.pathname),
        onNavigate: (path) => {
          if (path.startsWith("/")) routerRef.current.push(path);
        },
      });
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

    const onOpenRequest = () => handleRef.current?.open();
    window.addEventListener("livehunt:open", onOpenRequest);

    return () => {
      cancelled = true;
      scriptEl?.removeEventListener("load", mountWidget);
      window.removeEventListener("livehunt:open", onOpenRequest);
      handleRef.current?.destroy();
      handleRef.current = null;
    };
  }, [agentUrl, isConnectPopup]);

  useEffect(() => {
    handleRef.current?.setContext(extractContext(pathname));
  }, [pathname]);

  return null;
}
