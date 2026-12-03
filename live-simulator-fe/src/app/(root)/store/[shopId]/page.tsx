"use client";

import React, { useEffect, useState } from "react";
import { useParams } from "next/navigation";
import NotFound from "@/components/common/NotFound";
import { Shop } from "@/types/shop/shop";
import { getshopById } from "@/services/api/shop/shop";
import ProfileStore from "./components/ProfileStore";
import ProductsGrid from "./components/ProductsGrid";
import LoadingScreen from "@/components/common/LoadingScreen";
import ChatWithShop from "../../components/ChatWithShop";

export default function StorePage() {
  const { shopId } = useParams<{ shopId: string }>();

  const [shop, setShop] = useState<Shop | null>(null);
  const [loading, setLoading] = useState(true);
  const [openShop, setOpenShop] = useState(false);
  useEffect(() => {
    let active = true;
    setLoading(true);
    setShop(null);
    getshopById(shopId)
      .then(data => { if (active) setShop(data); })
      .catch(() => { if (active) setShop(null); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [shopId]);

  if (loading)
    return (
      <div>
        <LoadingScreen />
      </div>
    );
  if (!shop)
    return (
      <div className="w-full justify-center mt-10">
        <NotFound />
      </div>
    );

  return (
    <div className="min-h-screen bg-gray-50">
      <div className="max-w-7xl mx-auto">
        {/* Shop Profile */}
        <div className="mb-6">
          <ProfileStore shop={shop} onOpenShop={() => setOpenShop(true)} />
        </div>

        {/* Products Grid */}
        <div className="mb-20">
          <ProductsGrid key={shopId} shopId={shopId} />
        </div>
      </div>
      <ChatWithShop open={openShop} setOpen={setOpenShop} shopId={shopId} />
    </div>
  );
}
