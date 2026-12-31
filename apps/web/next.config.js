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
  // Emit a minimal self-contained server bundle for lean multi-stage Docker images.
  // Can be toggled off locally on non-Developer-Mode Windows hosts where pnpm symlinks fail EPERM.
  ...(process.env.NEXT_DISABLE_STANDALONE === "1" ? {} : { output: "standalone" }),
  // Gzip compression for self-hosted `next start` (Vercel edge serves Brotli + gzip automatically).
  compress: true,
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
    const isProd = process.env.NODE_ENV === "production";
    const apiBase = normalizeApiBase(process.env.NEXT_PUBLIC_API_URL);
    const apiWsBase = apiBase.replace(/^https:/, "wss:").replace(/^http:/, "ws:");
    const supabaseUrl = (process.env.NEXT_PUBLIC_SUPABASE_URL || "https://*.supabase.co").replace(/\/+$/, "");
    const supabaseWs = supabaseUrl.replace(/^https:/, "wss:");
    // Next.js 14 App Router emits dynamic inline RSC payload scripts (`self.__next_f.push(...)`)
    // on every route; a static SHA-256 hash blocks hydration and breaks all client interactivity.
    const scriptSrc = [
      "'self'",
      "'unsafe-inline'",
      "https://checkout.razorpay.com",
      ...(isProd ? [] : ["'unsafe-eval'"]),
    ].join(" ");
    const connectSrc = [
      "'self'",
      apiBase,
      apiWsBase,
      supabaseUrl,
      supabaseWs,
      "https://api.razorpay.com",
      "https://lumberjack.razorpay.com",
      "https://checkout.razorpay.com",
      ...(isProd ? [] : ["http://localhost:8000", "ws://localhost:8000"]),
    ].join(" ");
    const csp = [
      "default-src 'self'",
      `script-src ${scriptSrc}`,
      "style-src 'self' 'unsafe-inline'",
      "img-src 'self' data: blob: https://lh3.googleusercontent.com https://avatars.githubusercontent.com",
      "font-src 'self' data:",
      `connect-src ${connectSrc}`,
      "frame-src https://api.razorpay.com https://checkout.razorpay.com",
      "frame-ancestors 'none'",
      "base-uri 'self'",
      "form-action 'self'",
      "object-src 'none'",
      ...(isProd ? ["upgrade-insecure-requests"] : []),
    ].join("; ");

    return [
      {
        source: "/(.*)",
        headers: [
          { key: "Content-Security-Policy", value: csp },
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
        source: "/api/:path((?!v1/|internal/).*)",
        destination: `${apiBase}/api/:path*`,
      },
    ];
  },
};

module.exports = withNextIntl(nextConfig);
