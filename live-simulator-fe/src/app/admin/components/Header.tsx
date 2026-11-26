"use client";
import { Button } from "@/components/ui/button";

import { SidebarTrigger } from "@/components/ui/sidebar";
import {
  Bell,
  CircleArrowOutDownRight,
  MessageCircleMore,
  UserRound,
  Store,
  ExternalLink,
} from "lucide-react";
import Image from "next/image";
import React from "react";
import { Skeleton } from "@/components/ui/skeleton";
import { useAuth } from "@/lib/AuthContext";
import { useRouter } from "next/navigation";
import {
  NavigationMenuContent,
  NavigationMenuLink,
  NavigationMenuTrigger,
  NavigationMenuItem,
  NavigationMenuList,
} from "@/components/ui/navigation-menu";
import Link from "next/link";
import { NavigationMenu } from "@radix-ui/react-navigation-menu";
function Header() {
  const { user, loading } = useAuth();
  const router = useRouter();
  const { logout } = useAuth();

  const handleLogout = (e: React.MouseEvent) => {
    e.preventDefault();
    logout();
    router.push("/authentication/login");
  };
  return (
    <NavigationMenu className="py-1.5 bg-momo h-full flex justify-between items-center text-white">
      <div className="flex w-64 h-full items-center justify-between pl-5">
        <div className=" flex justify-center items-center ">
          <Image
            src="/logo2 .png"
            alt="Stream Card Logo"
            width={96}
            height={96}
            priority
            className="w-11 h-11 object-contain"
          />
          <div className="text-2xl text-momo-light font-semibold font-sans">
            Stream Cart
          </div>
        </div>

        <SidebarTrigger className="  border-none hover:bg-momo hover:text-white cursor-pointer rounded-lg text-2xl text-white" />
      </div>
      <div className="text-white pr-5 flex gap-5 items-center">
        <div className=" pr-5 gap-5 flex border-r ">
          <Button className="w-10 h-10 flex items-center text-2xl cursor-pointer text-white justify-center rounded-full bg-momo-deep hover:bg-momo hover:text-white pr-4">
            <Bell className="min-w-[25px] min-h-[25px]" />
          </Button>
          <Button
            onClick={() => router.push("/shop/chat")}
            className="w-10 h-10 flex items-center text-2xl cursor-pointer text-white justify-center rounded-full bg-momo-deep hover:bg-momo hover:text-white pr-4"
          >
            <MessageCircleMore className="min-w-[25px] min-h-[25px]" />
          </Button>
        </div>

        {loading ? (
          <div className="flex items-center space-x-4">
            <Skeleton className="h-12 w-12 rounded-full" />
            <div className="space-y-2">
              <Skeleton className="h-4 w-[120px]" />
              <Skeleton className="h-4 w-[120px]" />
            </div>
          </div>
        ) : (
          <NavigationMenuList>
            <NavigationMenuItem>
              <NavigationMenuTrigger
                className="bg-momo text-slate-200 
  hover:bg-momo focus:bg-momo active:bg-momo 
  focus:text-slate-200 active:text-slate-200 
  ring-0 shadow-none border-none cursor-pointer
  flex items-center gap-2  h-fit text-white active:text-white focus:text-white hover:text-white"
              >
                {user?.avatarURL ? (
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
                <div className="text-white font-semibold">Quản lý:</div>
                <span className="text-slate-200 truncate">
                  {user?.username}
                </span>
              </NavigationMenuTrigger>

              <NavigationMenuContent className="mt-16 py-2 rounded-md bg-white text-black shadow-xl">
                <ul className="grid w-[200px] gap-4">
                  {user?.shopId && (
                    <li>
                      <NavigationMenuLink asChild>
                        <Link
                          href={`/store/${user.shopId}`}
                          target="_blank"
                          className="flex items-center gap-2 px-4 py-2 hover:bg-gray-100 rounded"
                        >
                          <Store className="w-4 h-4" />
                          <span>Xem Shop</span>
                          <ExternalLink className="w-3 h-3 ml-auto" />
                        </Link>
                      </NavigationMenuLink>
                    </li>
                  )}
                  <li>
                    <NavigationMenuLink asChild>
                      <Link
                        href="/home"
                        className="flex items-center gap-2 px-4 py-2 hover:bg-gray-100 rounded"
                        onClick={handleLogout}
                      >
                        <CircleArrowOutDownRight className="w-4 h-4" />
                        <span>Đăng xuất</span>
                      </Link>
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

export default Header;
