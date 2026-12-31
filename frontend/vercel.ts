// Vercel project config for the frontend (set the project's Root Directory to `frontend`).
//
// The browser only ever calls /api on the Vercel domain; Vercel forwards those
// requests to the backend server, so the backend address is never baked into
// the bundle and the site login (HTTP Basic) stays same-origin.
//
// Set BACKEND_URL in the Vercel project's Environment Variables, e.g.
// https://api.example.com (no trailing slash, no /api).
import { routes, type VercelConfig } from "@vercel/config/v1";

function backendUrl(): string {
  const raw = (process.env.BACKEND_URL ?? "").trim().replace(/\/+$/, "");
  if (!raw) {
    throw new Error("BACKEND_URL is not set: add it in Vercel → Project Settings → Environment Variables");
  }
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    throw new Error(`BACKEND_URL is not a valid URL: ${raw}`);
  }
  if (url.protocol !== "https:") {
    throw new Error("BACKEND_URL must use https:// so the login and data are encrypted in transit");
  }
  return raw;
}

const BACKEND_URL = backendUrl();

export const config: VercelConfig = {
  framework: "vite",
  buildCommand: "npm run build",
  outputDirectory: "dist",
  rewrites: [
    routes.rewrite("/api/:path*", `${BACKEND_URL}/api/:path*`),
    // Single-page app: every other path is served by index.html (React Router).
    routes.rewrite("/(.*)", "/index.html"),
  ],
};
