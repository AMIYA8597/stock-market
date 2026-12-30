/** @type {import('next').NextConfig} */
const createNextIntlPlugin = require('next-intl/plugin');
const withNextIntl = createNextIntlPlugin('./src/i18n.ts');

const PROD_API_URL = "https://neuroquant-api-6g57r5groa-el.a.run.app";

function normalizeApiBase(url) {
  const fallback = process.env.NODE_ENV === "production" || process.env.VERCEL
    ? PROD_API_URL
    : "http://localhost:8000";
  const candidate = (url || fallback).replace(/\/+$/, "");
  return candidate.replace(/\/api\/v1\/?$/i, "");
}

const nextConfig = {
  // Gzip compression for self-hosted `next start` (Vercel edge serves Brotli + gzip automatically).
  compress: true,
  eslint: {
    ignoreDuringBuilds: true,
  },
  reactStrictMode: true,
  transpilePackages: ["@neuroquant/ui", "@neuroquant/types", "react-resizable-panels"],
  images: {
    formats: ["image/avif", "image/webp"],
    minimumCacheTTL: 60 * 60 * 24 * 30,
    remotePatterns: [
      { protocol: "https", hostname: "lh3.googleusercontent.com" },
      { protocol: "https", hostname: "avatars.githubusercontent.com" },
    ],
  },
  experimental: {
    optimizePackageImports: [
      "lucide-react",
      "recharts",
      "d3",
      "framer-motion",
    ],
  },
  async headers() {
    return [
      {
        source: "/(.*)",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "X-XSS-Protection", value: "0" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "Permissions-Policy", value: "geolocation=(), microphone=(), camera=()" },
          { key: "Strict-Transport-Security", value: "max-age=31536000; includeSubDomains; preload" },
        ],
      },
    ];
  },
  async redirects() {
    return [
      {
        source: "/backtesting",
        destination: "/backtest-lab",
        permanent: false,
      },
      {
        source: "/market",
        destination: "/markets",
        permanent: false,
      },
      {
        source: "/market/:symbol",
        destination: "/markets/stocks/:symbol",
        permanent: false,
      },
    ];
  },
  async rewrites() {
    const apiBase = normalizeApiBase(process.env.NEXT_PUBLIC_API_URL);
    return [
      {
        source: "/api/v1/:path*",
        destination: `${apiBase}/api/v1/:path*`,
      },
      {
        source: "/api/:path((?!v1/).*)",
        destination: `${apiBase}/api/:path*`,
      },
    ];
  },
};

module.exports = withNextIntl(nextConfig);
