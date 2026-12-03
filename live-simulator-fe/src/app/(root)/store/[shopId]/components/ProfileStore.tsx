import { Store, MessageCircle } from "lucide-react";
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar";
import { Button } from "@/components/ui/button";
import type { Shop } from "@/types/shop/shop";
import Link from "next/link";

export default function ProfileStore({ shop, onOpenShop }: { shop: Shop; onOpenShop: () => void }) {
  return (
    <header className="bg-white px-4 py-5 sm:px-8 sm:py-7">
      <Link href="/home#gian-hang" className="text-sm text-slate-600 hover:underline">‹ Tất cả gian hàng</Link>
      {shop.coverImageURL && <div className="mt-4 h-24 overflow-hidden rounded-lg bg-slate-100 sm:h-36">
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src={shop.coverImageURL} alt="" className="size-full object-cover" onError={event => { event.currentTarget.parentElement!.hidden = true; }} />
      </div>}
      <div className="mt-5 flex flex-wrap items-center gap-4">
        <Avatar className="size-16 rounded-xl">
          {shop.logoURL && <AvatarImage src={shop.logoURL} alt="" className="object-cover" />}
          <AvatarFallback className="rounded-xl bg-slate-100"><Store className="size-7 text-slate-600" /></AvatarFallback>
        </Avatar>
        <div className="min-w-0 flex-1"><h1 className="text-2xl font-semibold text-slate-900">{shop.shopName}</h1>
          {shop.description && <p className="mt-1 max-w-2xl text-sm text-slate-600">{shop.description}</p>}
        </div>
        <Button variant="outline" onClick={onOpenShop}><MessageCircle className="size-4" />Nhắn tin</Button>
      </div>
    </header>
  );
}
