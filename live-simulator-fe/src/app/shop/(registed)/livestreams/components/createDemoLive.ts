import { createLivestream } from "@/services/api/livestream/livestream";
import { getProductHasFilter } from "@/services/api/product/product";
import { getVarriantByProductId } from "@/services/api/product/productVarriant";
import type { CreateLivestreamProduct } from "@/types/livestream/livestream";
import type { Product } from "@/types/product/product";
import type { ProductVariant } from "@/types/product/productVariant";

export const demoTitle = "Săn túi đi làm cùng Nàng Thơ Boutique";
const lineup = [
  { sku: "LH-D03-FASHION-16", name: "Khăn lụa vuông họa tiết dây xích", price: 189000 },
  { sku: "LH-D03-FASHION-19", name: "Túi đeo chéo đính đá dự tiệc", price: 279000 },
  { sku: "LH-D03-FASHION-18", name: "Túi tote đeo vai dáng rộng", price: 319000 },
];

export async function createDemoLive(shopId: string, hostId: string) {
  const catalog = new Map<string, Product>();
  let pages = 1;
  for (let page = 1; page <= pages && catalog.size < lineup.length; page++) {
    const { data } = await getProductHasFilter({ shopId, pageNumber: page, pageSize: 100, activeOnly: true });
    for (const product of data.items as Product[]) {
      if (product.shopId === shopId && lineup.some(entry => entry.sku === product.sku)) {
        catalog.set(product.sku, product);
      }
    }
    pages = data.totalPages;
  }

  const products = await Promise.all(lineup.map(async (entry, index): Promise<CreateLivestreamProduct> => {
    const product = catalog.get(entry.sku);
    if (!product) throw new Error(`Không tìm thấy ${entry.name} trong sản phẩm đang bán của shop.`);
    let price = product.finalPrice;
    let stock = product.stockQuantity;
    let variantId = null;
    if (product.hasVariant) {
      const variants: ProductVariant[] = await getVarriantByProductId(product.id);
      const variant = variants.find(v => v.productId === product.id && v.stock > 0 && v.price === entry.price);
      if (!variant) throw new Error(`${entry.name} chưa có phân loại còn hàng ở mức giá của kịch bản.`);
      ({ id: variantId, price, stock } = variant);
    }
    if (!(stock >= 1) || price !== entry.price) throw new Error(`Kiểm tra lại giá và tồn kho của ${entry.name}.`);
    return { productId: product.id, variantId, price, stock: 1, isPin: index === 0 };
  }));
  const thumbnailUrl = catalog.get(lineup[2].sku)?.primaryImageUrl || Array.from(catalog.values()).find(p => p.primaryImageUrl)?.primaryImageUrl;
  if (!thumbnailUrl) throw new Error("Ba sản phẩm chưa có ảnh bìa cho phiên live.");
  const result = await createLivestream({
    title: demoTitle, description: "Khăn lụa, túi đeo chéo và túi tote đi làm.",
    tags: "thời trang", scheduledStartTime: new Date(Date.now() + 60_000),
    thumbnailUrl, livestreamHostId: hostId, products,
  });
  const saved: CreateLivestreamProduct[] = result?.data?.products ?? [];
  return saved.length === products.length && products.every(p => saved.some(s =>
    s.productId === p.productId && s.variantId === p.variantId &&
    s.isPin === p.isPin && s.price === p.price && s.stock >= 1
  ));
}
