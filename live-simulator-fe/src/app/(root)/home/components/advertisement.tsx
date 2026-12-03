import Image from "next/image";
import Link from "next/link";
import { ArrowRight, ArrowUpRight } from "lucide-react";

const features = [
  {
    title: "Túi đeo hằng ngày",
    query: "túi",
    image: "https://cdn.shopify.com/s/files/1/0603/2094/0289/files/B1793612285060.jpg?width=480",
    tone: "bg-[#f1e9e5] text-[#412e33]",
  },
  {
    title: "Góc tập yoga",
    query: "yoga",
    image: "https://cdn.shopify.com/s/files/1/0132/3529/0170/products/111011460-Mats-Pro71-Elderberry-01.jpg?width=480",
    tone: "bg-[#efe8f1] text-[#423047]",
  },
];

export default function Advertisement() {
  return (
    <section aria-label="Bộ sưu tập nổi bật" className="my-2 grid min-w-0 gap-3 lg:grid-cols-[1.9fr_1fr]">
      <Link href={{ pathname: "/search", query: { q: "cà phê" } }}
        className="group relative isolate flex min-h-64 items-end overflow-hidden rounded-xl bg-[#38272d] p-6 text-white focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-momo sm:min-h-72 sm:p-8 lg:min-h-80 lg:p-10">
        <Image src="https://cdn.shopify.com/s/files/1/0057/6235/1219/files/Web_Navigation_ElectricKit_Desktop_18eb563b-793e-4b8d-ad4d-ccacfbb303f1.jpg?width=1600"
          alt="" fill priority sizes="(min-width: 1024px) 55vw, 94vw" className="-z-20 object-cover object-[61%_center]" />
        <div aria-hidden className="absolute inset-0 -z-10 bg-gradient-to-r from-[#2c1726]/95 via-[#382131]/70 to-transparent" />
        <div className="max-w-[65%]">
          <p className="mb-3 text-xs font-semibold tracking-wide text-rose-100">Dụng cụ pha chế</p>
          <h2 className="text-3xl font-semibold leading-tight tracking-tight sm:text-4xl lg:text-5xl">Cà phê tại nhà</h2>
          <span className="mt-5 inline-flex items-center gap-2 rounded-full bg-white px-4 py-2 text-sm font-semibold text-[#76164e] group-hover:bg-rose-50">
            Xem sản phẩm <ArrowRight aria-hidden className="size-4" />
          </span>
        </div>
      </Link>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-1">
        {features.map((feature) => (
          <Link key={feature.query} href={{ pathname: "/search", query: { q: feature.query } }}
            className={`group relative isolate flex min-h-28 items-center overflow-hidden rounded-xl px-5 py-4 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-momo sm:min-h-32 ${feature.tone}`}>
            <Image src={feature.image} alt="" fill sizes="(min-width: 1024px) 16vw, 34vw"
              className="!left-auto !w-[43%] object-contain p-2 mix-blend-multiply" />
            <div className="relative w-[58%]">
              <h3 className="text-lg font-semibold leading-tight sm:text-xl">{feature.title}</h3>
              <span className="mt-2 inline-flex items-center gap-1.5 text-sm">Xem sản phẩm <ArrowUpRight aria-hidden className="size-4" /></span>
            </div>
          </Link>
        ))}
      </div>
    </section>
  );
}
