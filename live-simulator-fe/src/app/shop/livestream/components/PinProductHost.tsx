"use client";

import Image from "next/image";
import { Card } from "@/components/ui/card";
import { ImageIcon, Pin } from "lucide-react";
import PriceTag from "@/components/common/PriceTag";
import { Button } from "@/components/ui/button";
import { ProductLiveStream } from "@/types/livestream/productLivestream";

function PinProductHost({ current }: { current?: ProductLiveStream }) {
  if (!current) return null;

  return (
    <Card className="py-2 px-2 absolute top-10 left-4 rounded-none gap-2 border-white w-[350px] bg-white/70">
      <div className="flex justify-between border-b pb-1 font-medium text-gray-600 text-sm">
        Sản phẩm đang ghim
      </div>
      <div className="flex gap-3">
        {current.productImageUrl ? (
          <Image
            height={85}
            width={85}
            src={current.productImageUrl}
            alt={current.productName || "Pinned product"}
            className="rounded object-cover h-[85px] w-[85px]"
          />
        ) : (
          <div className="h-[85px] w-[85px] bg-gray-200 flex items-center justify-center rounded">
            <ImageIcon className="w-6 h-6 text-gray-400" />
          </div>
        )}
        <div className="flex-1 flex flex-col items-start">
          <h3 className="font-medium text-sm mb-1 line-clamp-1">
            {current.productName}
          </h3>
          {current.sku && (
            <p className="text-xs text-gray-500 mb-1">SKU: {current.sku}</p>
          )}
          {current.variantName && (
            <p className="text-xs text-gray-500 mb-1">
              Phân loại: {current.variantName}
            </p>
          )}
          <div className="justify-between flex w-full">
            {typeof current.price !== "undefined" && (
              <p className="text-momo font-semibold mt-1">
                <PriceTag value={current.price as number} />
              </p>
            )}
          </div>
        </div>
        <Button
          className="bg-momo-accent absolute bottom-2 right-2 text-white rounded-full h-8 w-8 cursor-pointer flex items-center justify-center hover:bg-momo-accent disabled:opacity-50 hover:text-white"
          disabled
          aria-label="Đang ghim"
        >
          <Pin size={16} />
        </Button>
      </div>
    </Card>
  );
}

export default PinProductHost;
