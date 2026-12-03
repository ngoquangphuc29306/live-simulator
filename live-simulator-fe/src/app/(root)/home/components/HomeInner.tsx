"use client";

import { useState } from "react";
import ChatWithShop from "../../components/ChatWithShop";
import ShopDirectory from "./ShopDirectory";
import Advertisement from "./advertisement";
import CategoryComponent from "./Category";
import FlashSale from "./FlashSale";
import LiveStreaming from "./LiveStreaming";
import RecommendedProducts from "./RecommendedProducts";

export default function HomeInner() {
  const [openShop, setOpenShop] = useState(false);

  const handleOpenShop = () => {
    setOpenShop((prev) => !prev);
  };

  return (
    <div className="flex flex-col w-[95%] sm:w-[90%] md:w-[82%] mx-auto gap-5 mb-16 mt-2">
      <Advertisement />
      <ShopDirectory />
      <CategoryComponent />
      <LiveStreaming />
      <FlashSale />
      <RecommendedProducts />

      <ChatWithShop open={openShop} setOpen={handleOpenShop} shopId="" />
    </div>
  );
}
