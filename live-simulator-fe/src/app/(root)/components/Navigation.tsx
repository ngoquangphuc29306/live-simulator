"use client";
import * as React from "react";
import Link from "next/link";
import {
  NavigationMenuItem,
  NavigationMenuTrigger,
  NavigationMenuContent,
  NavigationMenuLink,
  NavigationMenuList,
} from "@/components/ui/navigation-menu";
import Image from "next/image";
import {
  Bell,
  CircleArrowOutDownRight,
  CircleUser,
  ScrollText,
  ShoppingCart,
  UserRound,
  Store,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { toast } from "sonner";
import { useRouter, usePathname } from "next/navigation";

import { NavigationMenu } from "@radix-ui/react-navigation-menu";
import { Skeleton } from "@/components/ui/skeleton";
import { useAuth } from "@/lib/AuthContext";
import SearchBar from "./SearchBar";
import { useCart } from "@/lib/CartContext";
import { useNotificationStore } from "@/lib/notificationStore";
import NotificationDropdown from "./NotificationDropDown";
export function Navigation() {
  const unreadNoti = useNotificationStore((s) => s.unreadCount);
  const pathname = usePathname();
  const { user, loading, logout } = useAuth();
  const router = useRouter();
  const { cartCount, resetCart } = useCart();
  const currentPath = pathname;
  const handleLogout = () => {
    logout();
    resetCart();
  };
  const handleClick = () => {
    const token = localStorage.getItem("token");

    if (!token) {
      toast.error("Vui lòng đăng nhập.");
      router.push(
        `/authentication/login?redirect=${encodeURIComponent(currentPath)}`
      );
    } else {
    }
  };
  const handleClickCart = () => {
    const token = localStorage.getItem("token");

    if (!token) {
      toast.error("Vui lòng đăng nhập.");
      router.push(
        `/authentication/login?redirect=${encodeURIComponent(currentPath)}`
      );
    } else {
      router.push(`/customer/cart`);
    }
  };

  return (
    <NavigationMenu className="w-full bg-momo shadow max-w-none h-full px-2 sm:px-5 xl:px-16 flex items-center justify-between text-white">
      <div className="flex min-w-0 flex-1 items-center gap-1 sm:gap-2">
        <Link
          href="/home"
          className="flex items-center justify-center flex-row 
             hover:text-white hover:bg-momo
             active:bg-momo active:text-white 
             focus:bg-momo focus:text-white 
              px-2 py-1 rounded-md"
        >
          <Image
            src="/logo2 .png"
            alt="Stream Card Logo"
            width={96}
            height={96}
            priority
            className="w-11 h-11 object-contain"
          />
          <div className="text-xl text-momo-light font-semibold font-sans">
            LiveHunt
          </div>
        </Link>
        <Link href="/home#gian-hang" aria-label="Khám phá gian hàng" className="inline-flex shrink-0 items-center gap-1.5 rounded-md px-2 py-2 text-sm hover:bg-white/10">
          <Store aria-hidden className="size-4" /><span className="hidden lg:inline">Gian hàng</span>
        </Link>
        <SearchBar />
      </div>
      <div className="flex items-center justify-end h-full">
        <div className=" px-1 gap-1 sm:pr-5 sm:gap-5 flex sm:border-r ">
          <Button
            onClick={handleClickCart}
            className="relative w-10 h-10 flex items-center justify-center cursor-pointer text-white bg-momo-deep hover:bg-momo hover:text-white rounded-full"
          >
            <ShoppingCart className="min-w-[25px] min-h-[25px]" />

            {cartCount > 0 && (
              <span className="absolute -top-1.5 -right-2.5 bg-momo text-white text-[12.5px] min-w-[18px] h-[18px] flex items-center justify-center rounded-full px-[4px] font-bold leading-none shadow-md">
                {cartCount > 99 ? "99+" : cartCount}
              </span>
            )}
          </Button>
          <NotificationDropdown>
            <Button
              onClick={handleClick}
              className="relative w-10 h-10 cursor-pointer flex items-center justify-center text-white bg-momo-deep hover:bg-momo hover:text-white rounded-full"
            >
              <Bell className="min-w-[22px] min-h-[22px]" />
              {unreadNoti > 0 && (
                <span className="absolute -top-1.5 -right-2.5 bg-momo text-white text-[12px] min-w-[18px] h-[18px] flex items-center justify-center rounded-full px-[4px] font-bold leading-none shadow-md">
                  {unreadNoti > 99 ? "99+" : unreadNoti}
                </span>
              )}
            </Button>
          </NotificationDropdown>
          {/* <Button
            onClick={handleClick}
            className="w-10 h-10  flex items-center text-2xl cursor-pointer text-white justify-center rounded-full bg-momo-deep hover:bg-momo hover:text-white pr-4"
          >
            <MessageCircleMore className="min-w-[25px] min-h-[25px] " />
          </Button> */}
        </div>
        {loading ? (
          <div className="flex items-center space-x-4">
            <Skeleton className="h-12 w-12 rounded-full" />
            <div className="space-y-2">
              <Skeleton className="h-4 w-[150px]" />
              <Skeleton className="h-4 w-[150px]" />
            </div>
          </div>
        ) : !user ? (
          <Link
            href={`/authentication/login?redirect=${encodeURIComponent(
              pathname
            )}`}
          >
            <Button className="bg-gradient-to-r ml-1 sm:ml-5 from-momo  via-momo-accent  to-momo cursor-pointer text-white">
              Đăng nhập
            </Button>
          </Link>
        ) : (
          <NavigationMenuList>
            <NavigationMenuItem>
              <NavigationMenuTrigger
                className="bg-momo text-slate-200 
  hover:bg-momo focus:bg-momo active:bg-momo 
  focus:text-slate-200 active:text-slate-200 
  ring-0 shadow-none border-none cursor-pointer
  flex items-center gap-2 max-w-[200px] h-fit text-white active:text-white focus:text-white hover:text-white"
              >
                {user.avatarURL ? (
                  <Image
                    src={user.avatarURL}
                    alt="Avatar"
                    width={44}
                    height={44}
                    className="w-10 h-10 object-cover rounded-full shrink-0"
                  />
                ) : (
                  <div className="w-10 h-10 rounded-full bg-momo-deep flex items-center justify-center text-white ">
                    <UserRound size={25} />
                  </div>
                )}
                <span className="text-slate-200 truncate">{user.username}</span>
              </NavigationMenuTrigger>

              <NavigationMenuContent className="mt-16 py-2 rounded-md bg-white text-black shadow-xl">
                <ul className="grid w-[200px] gap-4">
                  <li>
                    {(user.role === 2 || user.role === 3) && (
                      <NavigationMenuLink asChild>
                        <Link
                          href={user.shopId ? "/shop/dashboard" : "/shop/register"}
                          className="flex-row items-center gap-2"
                        >
                          <Store />
                          Quản lý shop
                        </Link>
                      </NavigationMenuLink>
                    )}
                    <NavigationMenuLink asChild>
                      <Link
                        href={`/customer/profile`}
                        className="flex-row items-center gap-2"
                      >
                        <CircleUser />
                        Hồ sơ cá nhân
                      </Link>
                    </NavigationMenuLink>
                    <NavigationMenuLink asChild>
                      <Link
                        href={`/customer/manage-orders`}
                        className="flex-row items-center gap-2"
                      >
                        <ScrollText />
                        Đơn hàng
                      </Link>
                    </NavigationMenuLink>
                    <NavigationMenuLink asChild>
                      <div
                        className="flex-row items-center gap-2"
                        onClick={handleLogout}
                      >
                        <CircleArrowOutDownRight />
                        Đăng xuất
                      </div>
                    </NavigationMenuLink>
                  </li>
                </ul>
              </NavigationMenuContent>
            </NavigationMenuItem>
          </NavigationMenuList>
        )}
      </div>
    </NavigationMenu>
  );
}

export default Navigation;
