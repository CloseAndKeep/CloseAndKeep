import type { MetadataRoute } from "next";
import { getSiteUrl } from "@/lib/site";

export default function robots(): MetadataRoute.Robots {
  const siteUrl = getSiteUrl();

  return {
    rules: [
      {
        userAgent: "*",
        allow: "/",
        disallow: [
          "/dashboard",
          "/orders",
          "/prospects",
          "/follow-ups",
          "/api-keys",
          "/gifts",
          "/admin",
          "/login",
          "/ship/",
          "/pay/",
        ],
      },
    ],
    sitemap: `${siteUrl}/sitemap.xml`,
  };
}
