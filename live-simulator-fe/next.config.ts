import type { NextConfig } from 'next'

// Uploaded pictures are served by the platform's own API.
const apiHost = process.env.NEXT_PUBLIC_API_BASE_URL?.startsWith('https://')
  ? new URL(process.env.NEXT_PUBLIC_API_BASE_URL).hostname
  : undefined

const nextConfig: NextConfig = {
  images: {
    remotePatterns: [
      ...(apiHost ? [{ protocol: 'https' as const, hostname: apiHost }] : []),
      {
        protocol: "https",
        hostname: "i.pinimg.com",
      },
      {
        protocol: "https",
        hostname: "fra.cloud.appwrite.io",
      },
      {
        protocol: "https",
        hostname: "qr.sepay.vn",
      },
      {
        protocol: "https",
        hostname: "api.vietqr.io",
      },
      {
        protocol: "https",
        hostname: "vietqr.net",
      },
    ],
  },
}

export default nextConfig
