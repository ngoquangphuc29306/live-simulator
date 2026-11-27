"use client";

import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { withRoleProtection } from "@/lib/requireRole";
import {
  AgentGrant,
  getAgentGrants,
  revokeAgentGrant,
} from "@/services/api/agent/agentGrant";

const fmt = (iso: string) => new Date(iso).toLocaleString("vi-VN");

function ConnectedApps() {
  const [grants, setGrants] = useState<AgentGrant[]>([]);
  const [loading, setLoading] = useState(true);
  const [revoking, setRevoking] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setGrants(await getAgentGrants());
    } catch (error) {
      console.error("Fetch grants error:", error);
      toast.error("Không tải được danh sách ứng dụng.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const handleRevoke = async (grantId: string) => {
    if (!window.confirm("Thu hồi quyền của ứng dụng này?")) return;
    setRevoking(grantId);
    try {
      await revokeAgentGrant(grantId);
      toast.success("Đã thu hồi quyền.");
      await load();
    } catch (error) {
      console.error("Revoke grant error:", error);
      toast.error("Thu hồi thất bại!");
    } finally {
      setRevoking(null);
    }
  };

  return (
    <div className="flex flex-col gap-4">
      <h1 className="text-xl font-semibold">Ứng dụng đã kết nối</h1>
      {loading ? (
        <Skeleton className="h-24 w-full" />
      ) : grants.length === 0 ? (
        <Card className="p-6 text-sm text-gray-600">
          Chưa có ứng dụng nào được kết nối.
        </Card>
      ) : (
        grants.map((g) => (
          <Card
            key={g.grantId}
            className="p-4 flex items-center justify-between gap-4"
          >
            <div className="text-sm flex flex-col gap-1">
              <p className="font-semibold text-base">{g.appName}</p>
              <p>Quyền: {g.scopes.join(", ")}</p>
              <p>
                Kết nối: {fmt(g.createdAt)} · Hết hạn: {fmt(g.expiresAt)}
              </p>
              {g.revokedAt && (
                <p className="text-red-600">Đã thu hồi lúc {fmt(g.revokedAt)}</p>
              )}
            </div>
            {!g.revokedAt && (
              <Button
                variant="destructive"
                disabled={revoking === g.grantId}
                onClick={() => handleRevoke(g.grantId)}
                className="cursor-pointer"
              >
                {revoking === g.grantId ? "Đang thu hồi..." : "Thu hồi quyền"}
              </Button>
            )}
          </Card>
        ))
      )}
    </div>
  );
}

export default withRoleProtection(ConnectedApps, [1]);
