const path = require('path');

/** @type {import('next').NextConfig} */
// Server-side rewrite target. Falls back to the Docker service name so
// staging deployments don't accidentally loop the proxy back through the
// public URL via NEXT_PUBLIC_BACKEND_URL. For local dev, set BACKEND_URL
// explicitly (e.g. http://127.0.0.1:4000 in .env.local).
const BACKEND_URL = (process.env.BACKEND_URL || 'http://backend:4000').replace(/\/$/, '');

const nextConfig = {
  // Build output dir. Defaults to `.next` (what `next start` reads). The deploy
  // script sets NEXT_BUILD_DIR=.next.tmp so a build writes to a side dir and is
  // atomically swapped into `.next` — the live server never reads a half-written
  // build (no mid-deploy "Cannot find module page.js" 500s). The service runs
  // `next start` WITHOUT this env, so it always serves `.next`.
  distDir: process.env.NEXT_BUILD_DIR || '.next',
  eslint: {
    ignoreDuringBuilds: true,
  },
  typescript: {
    ignoreBuildErrors: true,
  },
  experimental: {
    missingSuspenseWithCSRBailout: false,
    serverActions: {
      bodySizeLimit: '50mb',
    },
    // The /api rewrite proxy defaults to a 30s timeout and answers 500 past it. Live
    // aggregates (risk-posture scores every asset: ~8s here, far longer on a busy box)
    // must not be turned into "didn't respond" by the proxy while the backend is still working.
    // 300s: the "Find exploitable vulnerabilities" classify pass is a real batched LLM call (~78s for ~80
    // findings); a larger run must not be turned into a proxy 500 mid-classify. (Very large multi-asset runs
    // move to a background job + poll on the backend as the proper fix.)
    proxyTimeout: 300000,
    // Next's client Router Cache kept serving the OLD page on in-app navigation after a
    // deploy (looked "not updated" until a hard refresh). 0 = always refetch on navigation,
    // so freshly deployed pages show up without a manual reload.
    staleTimes: { dynamic: 0, static: 0 },
  },
  // Increase timeout for long-running API operations
  serverRuntimeConfig: {
    apiTimeout: 900000, // 15 minutes
  },
  async rewrites() {
    return {
      beforeFiles: [
        {
          source: '/api/compliance/assessments/upload',
          destination: '/api/compliance/assessments/upload',
          has: [{ type: 'header', key: 'content-type', value: '(.*multipart.*)' }],
        },
        // Custom API route for policy parsing with extended timeout
        {
          source: '/api/governance/documents/:documentId/parse-policy',
          destination: '/api/governance/documents/:documentId/parse-policy',
        },
        // SBP/regulatory circular upload: OCR + AI exceeds Next rewrite proxy limit
        {
          source: '/api/governance/regulatory-changes/changes/upload',
          destination: '/api/governance/regulatory-changes/changes/upload',
        },
        // Statutory Audit Import with AI: PDF extract + OpenAI exceeds rewrite proxy limit
        {
          source: '/api/auditor-portal/statutory-audit/observations/upload-parse',
          destination: '/api/auditor-portal/statutory-audit/observations/upload-parse',
        },
      ],
      afterFiles: [
        // Static documentation shipped in public/guide/. Next does not serve
        // directory index files from public/, so /guide would 404 while
        // /guide/index.html worked. This gives it a clean, presentable URL
        // without adding an app route (nothing here can break a page).
        { source: '/guide', destination: '/guide/index.html' },
        { source: '/guide/', destination: '/guide/index.html' },
      ],
      fallback: [
        {
          source: '/api/:path*',
          destination: `${BACKEND_URL}/:path*`,
        },
      ],
    }
  },
  async redirects() {
    return [
      // Connectors were merged into IT Asset Discovery — one place to discover
      // AND connect. The old standalone Connect Wizard URL now lands on the
      // Discovery → Connectors tab so old links / bookmarks still work.
      {
        source: '/admin/integrations/connect',
        destination: '/asset-discovery?tab=connectors',
        permanent: false,
      },
      // Agents has its own page under IT Asset; old links (and their ?f.* filters, carried over) land there.
      { source: '/admin/agents', destination: '/agents', permanent: false },
    ];
  },
  webpack: (config, { isServer }) => {
    if (isServer) {
      config.resolve = config.resolve || {};
      config.resolve.alias = config.resolve.alias || {};
      config.resolve.alias['recharts'] = path.resolve(__dirname, 'src/lib/recharts-mock.js');
    }
    return config;
  },
};

module.exports = nextConfig;
