import {
  Mail,
  Phone,
  Shield,
  Truck,
  CreditCard,
  Headset,
  MessageCircleQuestion,
} from "lucide-react";
import Image from "next/image";
import Link from "next/link";

export function Footer() {
  return (
    <footer className="bg-gradient-to-b from-gray-900 to-black text-white">
      {/* Main Footer Content */}
      <div className="px-6 md:px-12 lg:px-24 py-14">
        <div className="max-w-7xl mx-auto grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-10">
          {/* Cột 1: Logo và mô tả */}
          <div className="lg:col-span-1">
            <div className="flex items-center space-x-3 mb-5">
              <Image
                src="/livehunt-icon.svg"
                alt="LiveHunt Logo"
                width={96}
                height={96}
                className="w-10 h-10 object-contain"
              />
              <h2 className="text-2xl font-bold text-momo-light">LiveHunt</h2>
            </div>
            <p className="text-gray-300 text-sm leading-relaxed">
              Nền tảng livestream thương mại tích hợp trợ lý AI săn deal, kết nối
              người mua và người bán nhanh chóng, minh bạch và tiện lợi.
            </p>
          </div>

          {/* Cột 2: Điều hướng nhanh */}
          <div>
            <h3 className="text-lg font-semibold mb-5 text-momo-light flex items-center">
              <MessageCircleQuestion className="w-5 h-5 mr-2" />
              Khám phá
            </h3>
            <ul className="space-y-3 text-sm">
              <li>
                <Link
                  href="/home"
                  className="text-gray-300 hover:text-momo-light transition-colors flex items-center"
                >
                  <span className="w-1.5 h-1.5 bg-momo mr-3 shrink-0" />
                  Trang chủ &amp; Phiên live
                </Link>
              </li>
              <li>
                <Link
                  href="/search"
                  className="text-gray-300 hover:text-momo-light transition-colors flex items-center"
                >
                  <span className="w-1.5 h-1.5 bg-momo mr-3 shrink-0" />
                  Tìm kiếm sản phẩm
                </Link>
              </li>
              <li>
                <Link
                  href="/customer/manage-orders"
                  className="text-gray-300 hover:text-momo-light transition-colors flex items-center"
                >
                  <span className="w-1.5 h-1.5 bg-momo mr-3 shrink-0" />
                  Quản lý đơn hàng
                </Link>
              </li>
              <li>
                <Link
                  href="/customer/connected-apps"
                  className="text-gray-300 hover:text-momo-light transition-colors flex items-center"
                >
                  <span className="w-1.5 h-1.5 bg-momo mr-3 shrink-0" />
                  Ứng dụng AI đã kết nối
                </Link>
              </li>
              <li>
                <Link
                  href="/shop"
                  className="text-gray-300 hover:text-momo-light transition-colors flex items-center"
                >
                  <span className="w-1.5 h-1.5 bg-momo mr-3 shrink-0" />
                  Kênh người bán
                </Link>
              </li>
            </ul>
          </div>

          {/* Cột 3: Thông tin liên hệ */}
          <div>
            <h3 className="text-lg font-semibold mb-5 text-momo-light flex items-center">
              <Headset className="w-5 h-5 mr-2" />
              Hỗ trợ
            </h3>
            <div className="space-y-4 text-sm">
              <div className="flex items-start space-x-3">
                <Phone className="w-5 h-5 text-momo-light mt-0.5 flex-shrink-0" />
                <div>
                  <p className="text-white font-medium">Hotline</p>
                  <p className="text-gray-300">1900 1234</p>
                </div>
              </div>
              <div className="flex items-start space-x-3">
                <Mail className="w-5 h-5 text-momo-light mt-0.5 flex-shrink-0" />
                <div>
                  <p className="text-white font-medium">Email</p>
                  <p className="text-gray-300">support@livehunt.vn</p>
                </div>
              </div>
            </div>
          </div>

          {/* Cột 4: Cam kết dịch vụ */}
          <div>
            <div className="space-y-3">
              <div className="flex items-center space-x-3 p-3 bg-gray-800 rounded">
                <Shield className="w-5 h-5 text-momo-light flex-shrink-0" />
                <div>
                  <p className="text-white font-medium text-sm">
                    Ủy quyền an toàn
                  </p>
                  <p className="text-gray-400 text-xs">Kiểm soát hạn mức &amp; thu hồi tức thì</p>
                </div>
              </div>
              <div className="flex items-center space-x-3 p-3 bg-gray-800 rounded">
                <Truck className="w-5 h-5 text-momo-light flex-shrink-0" />
                <div>
                  <p className="text-white font-medium text-sm">
                    Giao hàng toàn quốc
                  </p>
                  <p className="text-gray-400 text-xs">Theo dõi trạng thái đơn trực tiếp</p>
                </div>
              </div>
              <div className="flex items-center space-x-3 p-3 bg-gray-800 rounded">
                <CreditCard className="w-5 h-5 text-momo-light flex-shrink-0" />
                <div>
                  <p className="text-white font-medium text-sm">
                    Thanh toán linh hoạt
                  </p>
                  <p className="text-gray-400 text-xs">Ví MoMo, Thanh toán khi nhận hàng (COD)</p>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      {/* Bottom Bar */}
      <div className="border-t border-gray-800 bg-black">
        <div className="px-6 md:px-12 lg:px-24 py-5">
          <div className="max-w-7xl mx-auto flex flex-col md:flex-row justify-between items-center space-y-3 md:space-y-0">
            <div className="text-gray-400 text-sm">
              © {new Date().getFullYear()} LiveHunt. All rights reserved.
            </div>
            <div className="flex items-center space-x-5 text-sm text-gray-400">
              <Link href="/home" className="hover:text-momo-light transition-colors">
                Phiên live
              </Link>
              <span>|</span>
              <Link href="/customer/manage-orders" className="hover:text-momo-light transition-colors">
                Đơn hàng
              </Link>
              <span>|</span>
              <Link href="/customer/connected-apps" className="hover:text-momo-light transition-colors">
                Quyền truy cập AI
              </Link>
            </div>
          </div>
        </div>
      </div>
    </footer>
  );
}

export default Footer;
