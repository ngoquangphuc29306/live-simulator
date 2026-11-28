"use client";

import { useState } from "react";
import { isAxiosError } from "axios";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { createSampleCatalog } from "@/services/api/agent/demo";

export default function SampleCatalogButton({
  onCreated,
}: {
  onCreated?: () => void;
}) {
  const [loading, setLoading] = useState(false);

  const handleClick = async () => {
    setLoading(true);
    try {
      await createSampleCatalog();
      toast.success("Đã tạo catalog mẫu!");
      onCreated?.();
    } catch (error) {
      if (isAxiosError(error) && error.response?.status === 409) {
        const data = error.response.data;
        const code = data?.error?.code ?? data?.code;
        if (code === "ALREADY_SEEDED") {
          toast.info("Shop đã có catalog mẫu.");
        } else {
          toast.error(
            data?.error?.message ?? data?.message ?? "Tạo catalog mẫu thất bại!",
          );
        }
      } else {
        toast.error("Tạo catalog mẫu thất bại!");
      }
    } finally {
      setLoading(false);
    }
  };

  return (
    <Button
      onClick={handleClick}
      disabled={loading}
      className="bg-momo text-white shadow cursor-pointer hover:bg-momo-accent hover:text-white"
    >
      {loading ? "Đang tạo..." : "Tạo catalog mẫu"}
    </Button>
  );
}
