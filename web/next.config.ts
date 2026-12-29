import type { NextConfig } from "next";

// Built to static files and served by Muster itself, so one process runs the whole site
// and the browser talks to the API on its own origin.
const dev = process.env.NODE_ENV === "development";

const config: NextConfig = {
  trailingSlash: true,
  reactStrictMode: true,
  ...(dev
    ? {
        skipTrailingSlashRedirect: true,
        async rewrites() {
          const api = process.env.MUSTER_API ?? "http://localhost:8080";
          return [{ source: "/v1/:path*", destination: `${api}/v1/:path*` }];
        },
      }
    : { output: "export" }),
};

export default config;
