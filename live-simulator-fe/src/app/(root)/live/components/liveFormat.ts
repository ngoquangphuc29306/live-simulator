export const formatVnd = (n: number) => `${Math.round(n).toLocaleString("vi-VN")}đ`;

/** 0 when there is no real discount. */
export const discountPercent = (price: number, originalPrice?: number) =>
  originalPrice && originalPrice > price ? Math.round((1 - price / originalPrice) * 100) : 0;

/** 300000 -> "300k", 83200 -> "83,2k" */
export const shortAmount = (n: number) =>
  n >= 1000 ? `${(Math.round(n / 100) / 10).toLocaleString("vi-VN")}k` : `${n}đ`;
