"use client";
import React, { useEffect, useState } from "react";
import { Card, CardContent } from "@/components/ui/card";
import Image from "next/image";
import Link from "next/link";
import { Product } from "@/types/product/product";
import { getBestSellingProducts } from "@/services/api/product/product";
import { ImageIcon } from "lucide-react";
import LoadingCard from "./LoadingCard";
import PriceTag from "@/components/common/PriceTag";
function RecommendedProducts() {
  const [products, setProducts] = useState<Product[]>([]);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    const fetchProducts = async () => {
      try {
        const data = await getBestSellingProducts();
        setProducts(data);
      } catch (err) {
        console.error("Lỗi khi tải sản phẩm:", err);
      } finally {
        setLoading(false);
      }
    };

    fetchProducts();
  }, []);
  const hasSales = products.some((item) => Number(item.quantitySold || 0) > 0);
  return (
    <div className="w-full rounded-xl border border-slate-200 bg-white p-4 sm:p-6">
      <h2 className="mb-5 text-xl font-semibold text-slate-900">
        {hasSales ? "Sản phẩm bán chạy" : "Khám phá sản phẩm"}
      </h2>
      {loading ? (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6 pt-2 mb-5">
          {Array.from({ length: 6 }).map((_, index) => (
            <LoadingCard key={index} />
          ))}
        </div>
      ) : (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6 pt-2 mb-5">
          {products.map((item) => (
            <Link href={`/product/${item.id}`} key={item.id}>
              <Card
                key={item.id}
                className="group py-0 hover:shadow-xl rounded-none transition-all duration-300 border h-full bg-white overflow-hidden hover:-translate-y-1"
              >
                <CardContent className="p-0">
                  {/* Product Image */}
                  <div className="relative overflow-hidden">
                    <div className="aspect-square w-full relative overflow-hidden">
                      {item.primaryImageUrl ? (
                        <Image
                          src={item.primaryImageUrl}
                          alt={item.productName}
                          width={200}
                          height={200}
                          className="w-full h-full object-cover object-center group-hover:scale-110 transition-transform duration-500"
                        />
                      ) : (
                        <div className="bg-gray-200 w-full  h-full flex items-center justify-center  text-gray-400">
                          <ImageIcon size={50} />
                        </div>
                      )}
                    </div>

                    {/* Badge */}
                    {/* <div className="absolute top-2 left-2">
                      <span className={`${product.badgeColor} text-white px-2 py-1 rounded text-xs font-bold`}>
                        {product.badge}
                      </span>
                    </div> */}

                    {/* Discount */}
                    {item.basePrice > item.finalPrice && item.basePrice > 0 && (
                      <div className="absolute top-2 right-2 bg-momo-accent text-white px-2 py-1 rounded text-xs font-bold">
                        -{Math.round(100 * (1 - item.finalPrice / item.basePrice))}%
                      </div>
                    )}
                  </div>

                  {/* Product Info */}
                  <div className="pt-2 px-3">
                    {/* Product Name */}
                    <h4 className="font-medium text-gray-900 mb-2  line-clamp-2 min-h-[48px] ">
                      {item.productName}
                    </h4>

                    {/* Price */}
                    <div className="mb-2 flex gap-5 justify-between items-end">
                      <div className="flex items-center space-x-1">
                        <span className="text-lg font-semibold text-momo">
                          <PriceTag value={item.finalPrice} />
                        </span>
                      </div>
                      {/* Sold Count */}
                      <div className="text-xs text-gray-500 mb-2">
                        Đã bán {item.quantitySold}
                      </div>
                    </div>
                  </div>
                </CardContent>
              </Card>
            </Link>
          ))}
        </div>
      )}
    </div>
  );
}

export default RecommendedProducts;
