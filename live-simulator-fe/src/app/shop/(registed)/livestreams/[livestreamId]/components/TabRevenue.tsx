"use client";

import { useState, useEffect } from "react";
import { Card } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { 
  Package,
  BarChart3,
  Eye
} from "lucide-react";
import Image from "next/image";
import { getLivestreamRevenue, type LivestreamRevenueData } from "@/services/api/livestream/revenue";

interface TabRevenueProps {
  livestreamId: string;
}

function formatPrice(price: number) {
  return new Intl.NumberFormat("vi-VN", {
    style: "currency",
    currency: "VND",
  }).format(price);
}

export default function TabRevenue({ livestreamId }: TabRevenueProps) {
  const [revenueData, setRevenueData] = useState<LivestreamRevenueData | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    getLivestreamRevenue(livestreamId)
      .then(data => { if (active) setRevenueData(data); })
      .catch(() => { if (active) setError("Vui lòng mở lại tab để thử lại."); });
    return () => { active = false; };
  }, [livestreamId]);

  if (error) {
    return (
      <Card className="p-8 text-center">
        <div className="w-16 h-16 mx-auto mb-4 bg-red-100 rounded-full flex items-center justify-center">
          <BarChart3 className="w-8 h-8 text-red-500" />
        </div>
        <h3 className="text-lg font-semibold text-gray-800 mb-2">Không thể tải dữ liệu</h3>
        <p className="text-gray-500">{error}</p>
      </Card>
    );
  }

  if (!revenueData) return <p role="status" className="py-6 text-sm">Đang tải thống kê phiên live…</p>;

  const { totalRevenue, totalOrders, liveHuntOrderCount, liveHuntOrderValue } = revenueData;
  const overview = [
    { label: "Tổng giá trị đơn hàng", value: formatPrice(totalRevenue) },
    { label: "Tổng đơn hàng", value: totalOrders.toLocaleString("vi-VN") },
  ];
  const contribution = [
    { label: "Lượt nhấp Xem Live gốc", value: "Chưa có dữ liệu" },
    { label: "Đơn qua LiveHunt", value: liveHuntOrderCount?.toLocaleString("vi-VN") },
    { label: "Giá trị đơn qua LiveHunt", value: liveHuntOrderValue == null ? undefined : formatPrice(liveHuntOrderValue) },
  ];

  return (
    <div className="space-y-5">
      <section aria-labelledby="live-overview">
        <h2 id="live-overview" className="mb-3 text-lg font-semibold">Tổng quan toàn phiên</h2>
        <dl className="grid gap-3 sm:grid-cols-2">
          {overview.map(({ label, value }) => (
            <div key={label} className="rounded-lg border p-4">
              <dt className="text-sm text-gray-600">{label}</dt>
              <dd className="mt-1 text-2xl font-semibold tabular-nums">{value}</dd>
            </div>
          ))}
        </dl>
        <p className="mt-2 text-xs text-gray-600">Giá trị sau giảm giá, chưa gồm phí giao hàng. Loại đơn đã hủy hoặc hoàn tiền.</p>
      </section>

      <section aria-labelledby="livehunt-contribution" className="rounded-lg bg-pink-50 p-4">
        <h2 id="livehunt-contribution" className="mb-3 text-lg font-semibold">Đóng góp từ LiveHunt</h2>
        <dl className="grid gap-4 sm:grid-cols-3">
          {contribution.map(({ label, value }) => (
            <div key={label}>
              <dt className="text-sm text-gray-700">{label}</dt>
              <dd className="mt-1 text-lg font-semibold tabular-nums">{value ?? "Chưa có dữ liệu"}</dd>
            </div>
          ))}
        </dl>
      </section>

      <div>
        <Card className="p-6 bg-gray-50 shadow-md rounded-lg h-full">
          <div className="flex items-center justify-between mb-6">
            <div className="flex items-center">
              <div className="bg-indigo-100 p-3 rounded-lg mr-3">
                <BarChart3 className="w-6 h-6 text-indigo-600" />
              </div>
              <div>
                <h3 className="text-xl font-bold text-gray-800">
                  Sản phẩm đã bán
                </h3>
                <p className="text-gray-500">
                  {revenueData.productsWithOrders?.length ?? 0} sản phẩm có đơn hàng
                </p>
              </div>
            </div>
          </div>

          {revenueData?.productsWithOrders && revenueData.productsWithOrders.length > 0 ? (
            <div className="space-y-4 max-h-[600px] overflow-y-auto custom-scrollbar">
              {revenueData.productsWithOrders.map((product, index) => (
                <Card
                  key={`${product.productId}-${product.variantName || 'default'}`}
                  className="bg-white p-4 shadow-sm hover:shadow-md transition-shadow duration-200"
                >
                  <div className="flex items-center space-x-4">
                    {/* Ranking */}
                    <div className="flex-shrink-0">
                      <div className="w-10 h-10 bg-indigo-600 text-white rounded-full flex items-center justify-center font-bold text-sm">
                        #{index + 1}
                      </div>
                    </div>

                    {/* Product Image */}
                    <div className="flex-shrink-0">
                      <div className="w-16 h-16 rounded-lg overflow-hidden bg-gray-100">
                        {product.productImageUrl ? (
                          <Image
                            src={product.productImageUrl}
                            alt={product.productName}
                            width={64}
                            height={64}
                            className="object-cover w-full h-full"
                          />
                        ) : (
                          <div className="w-full h-full bg-gray-200 flex items-center justify-center">
                            <Package className="w-6 h-6 text-gray-400" />
                          </div>
                        )}
                      </div>
                    </div>

                    {/* Product Info */}
                    <div className="flex-1 min-w-0">
                      <h4 className="font-semibold text-gray-900 line-clamp-1 mb-1">
                        {product.productName}
                      </h4>
                      {product.variantName && (
                        <p className="text-sm text-gray-500 mb-1">
                          Phân loại: {product.variantName}
                        </p>
                      )}
                      <div className="flex items-center gap-3 text-sm">
                        <Badge variant="outline" className="text-momo">
                          <Eye className="w-3 h-3 mr-1" />
                          SL: {product.quantitySold}
                        </Badge>
                      </div>
                    </div>

                    {/* Revenue */}
                    <div className="flex-shrink-0 text-right">
                      <div className="text-lg font-bold text-green-600">
                        {formatPrice(product.revenue)}
                      </div>
                      <div className="text-xs text-gray-500">
                        Giá
                      </div>
                    </div>
                  </div>
                </Card>
              ))}
            </div>
          ) : (
            <div className="text-center py-12">
              <div className="w-20 h-20 mx-auto mb-6 bg-gray-100 rounded-full flex items-center justify-center">
                <BarChart3 className="w-10 h-10 text-gray-400" />
              </div>
              <h4 className="font-bold text-gray-700 mb-3 text-lg">
                Chưa có dữ liệu sản phẩm đã bán
              </h4>
              <p className="text-gray-500">
                {totalOrders === 0 ? "Phiên này chưa có đơn hàng hợp lệ." : "Chưa tải được chi tiết sản phẩm của các đơn trong phiên."}
              </p>
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}
