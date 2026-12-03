"use client";

import React, { createContext, useContext, useCallback, useEffect, useRef, useState } from "react";
import { getMe } from "@/services/api/auth/authentication";
import { UserLocal } from "@/types/auth/user";
import { useRouter } from "next/navigation";
import { toast } from "sonner";

interface AuthContextType {
  user: UserLocal | null;
  loading: boolean;
  setUser: React.Dispatch<React.SetStateAction<UserLocal | null>>;
  refreshUser: () => Promise<void>;
  logout: () => void;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

export const AuthProvider = ({ children }: { children: React.ReactNode }) => {
  const router = useRouter();

  const [user, setUser] = useState<UserLocal | null>(null);
  const [loading, setLoading] = useState(true);
  const generation = useRef(0);

  const logout = async () => {
    ++generation.current;
    const pending: Promise<unknown>[] = [];
    // An embedded browser may block third-party cookies. Let its iframe retire its own bearer too.
    window.dispatchEvent(new CustomEvent("livehunt:platform-logout", { detail: pending }));
    const agentUrl = process.env.NEXT_PUBLIC_LIVEHUNT_URL || "http://localhost:8100";
    pending.push(fetch(agentUrl.replace(/\/+$/, "") + "/api/v1/auth/logout", {
      method: "POST", credentials: "include", headers: { "Content-Type": "application/json" },
      body: "{}", signal: AbortSignal.timeout(3500),
    }).then(response => {
      if (!response.ok) throw new Error("Logout failed");
    }));
    localStorage.clear();
    const outcomes = await Promise.allSettled(pending);
    if (outcomes.some(result => result.status === "rejected")) {
      toast.warning("Đã thoát nền tảng. Chưa xác nhận được đăng xuất trên LiveHunt.");
    }
    setUser(null);
    router.replace("/authentication/login");
  };

  const refreshUser = useCallback(async () => {
    const current = ++generation.current;
    if (!localStorage.getItem("token") && !localStorage.getItem("refreshToken")) {
      setUser(null);
      return;
    }
    try {
      const account = await getMe();
      if (current !== generation.current || !localStorage.getItem("token")) return;
      const cached = JSON.parse(localStorage.getItem("userData") || "null");
      if (cached?.id && account.id !== cached.id) return;
      setUser(account);
      localStorage.setItem("userData", JSON.stringify(account));
    } catch {
      if (current === generation.current) setUser(null);
    }
  }, []);

  useEffect(() => {
    void refreshUser().finally(() => setLoading(false));
    const changed = (e: StorageEvent) => {
      if (e.key === null || e.key === "token") {
        setUser(null);
        void refreshUser();
      }
    };
    window.addEventListener("storage", changed);
    return () => { ++generation.current; window.removeEventListener("storage", changed); };
  }, [refreshUser]);

  return (
    <AuthContext.Provider
      value={{ user, setUser, loading, refreshUser, logout }}
    >
      {children}
    </AuthContext.Provider>
  );
};

export const useAuth = () => {
  const context = useContext(AuthContext);
  if (!context) throw new Error("useAuth phải được dùng trong AuthProvider");
  return context;
};
