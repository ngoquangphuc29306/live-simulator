// Shared display labels for the widget and the task console. API values stay intact.
const LiveHuntFormat = (() => {
  const attributes = new Map([
    ["capacity_liter", ["Dung tích", "lít"]], ["warranty_months", ["Bảo hành", "tháng"]],
    ["power_w", ["Công suất", "W"]], ["storage_gb", ["Dung lượng", "GB"]],
    ["weight_kg", ["Khối lượng", "kg"]], ["color", ["Màu sắc"]], ["size", ["Kích cỡ"]],
    ["model_code", ["Mã sản phẩm"]], ["brand", ["Thương hiệu"]], ["material", ["Chất liệu"]],
  ]);
  const number = new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 12 });
  const events = new Map([
    ["SPEECH_GAP", "Âm thanh bị gián đoạn"],
    ["SPEECH_WAIT_EXTENDED", "Đang chờ người bán nói tiếp"],
    ["SPEECH_NO_FACTS", "Chưa nghe được thông tin để xác nhận điều kiện"],
    ["SPEECH_INVALIDATED", "Thông tin người bán cung cấp cần được xác minh lại"],
    ["BUDGET_UPDATED", "Đã cập nhật ngân sách"],
    ["LIVE_PRODUCT_CHANGED", "Shop vừa cập nhật sản phẩm trong live"],
    ["PRICE_CHANGED", "Giá sản phẩm đã thay đổi"],
    ["OUT_OF_STOCK", "Sản phẩm đã hết hàng"],
  ]);

  const reasonLabels = new Set([
    "Đang phát trực tiếp", "Sắp lên sóng trong 2 giờ tới", "Lịch phát trong 24 giờ tới",
    "Lịch sắp phát", "Khớp chủ đề bạn tìm", "Đang mở bán trực tiếp", "Trong lịch live sắp phát",
    "Đang ghim trên live", "Trong tầm giá quen thuộc", "Giá niêm yết trong mức yêu cầu",
    "Giá hiện tại vượt mức yêu cầu · chờ deal đủ điều kiện", "Gần ngân sách (chờ mã giảm giá)", "Bạn đã mua gần đây",
  ]);

  function reasons(values) {
    const shown = new Set();
    for (const value of Array.isArray(values) ? values : []) {
      if (typeof value !== "string") continue;
      if (reasonLabels.has(value) || /^Giảm \d{1,2}% giá live$/.test(value)) shown.add(value);
      else if (value.startsWith("Hợp gu: ")) shown.add("Hợp gu mua sắm");
      else if (value.startsWith("Khớp thông số đã lưu (")) shown.add("Khớp thông số đã lưu");
      if (shown.size === 2) break;
    }
    return [...shown];
  }

  function attribute(key, value) {
    const format = attributes.get(key);
    if (!format || (typeof value !== "string" && !Number.isFinite(value))) return "";
    if (typeof value === "string" && !value.trim()) return "";
    const [label, unit] = format;
    const numeric = typeof value === "number" || (unit && /^-?\d+(?:[.,]\d+)?$/.test(value));
    const display = numeric ? number.format(Number(String(value).replace(",", "."))) : String(value);
    return label + ": " + display + (numeric && unit ? " " + unit : "");
  }

  function condition(text) {
    if (typeof text !== "string") return "";
    const match = text.match(/^([a-z][a-z0-9_]*)(?::\s*|\s+|$)(.*)$/);
    if (match && attributes.has(match[1])) {
      return match[2] ? attribute(match[1], match[2]) : attributes.get(match[1])[0];
    }
    // The console also receives already-localized condition labels from the API.
    return /^(?:Dung tích|Bảo hành|Công suất|Dung lượng|Bộ nhớ|Cân nặng|Khối lượng|Màu|Size|Kích cỡ|Chất liệu|Thương hiệu|Mã sản phẩm|Loại sản phẩm|Còn hàng|Trong ngân sách|Đơn giá tối đa)(?:\s|:|$)/iu.test(text) ? text : "";
  }

  function timeline(text) {
    const line = String(text || "").trim();
    if (events.has(line)) return events.get(line);
    if (/^[A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+$/.test(line)) return "Đã cập nhật tiến trình săn deal";
    return line;
  }

  return { attribute, condition, reasons, timeline };
})();
