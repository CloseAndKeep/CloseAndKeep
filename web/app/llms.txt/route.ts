import { getSiteUrl, siteDescription, siteName } from "@/lib/site";

export const dynamic = "force-static";

export function GET() {
  const siteUrl = getSiteUrl();

  const body = `# ${siteName}

> ${siteDescription}

${siteName} helps sales and customer teams send thoughtful cookie follow-up gifts. Log who you are following up with, choose a cookie pack, add a personal note, and place the order. The card is charged once per gift, when the gift is sent. Track outcomes as won, lost, or open.

## Pages

- [Home](${siteUrl}/): Product overview and how it works
- [Pricing](${siteUrl}/pricing): Per-order cookie pack pricing (no subscription required)
- [API](${siteUrl}/developers): Start gift orders via API key; a person reviews and places each one
- [Use with AI](${siteUrl}/developers/ai): MCP Connect for Claude/ChatGPT/Cursor (OAuth), plus AI Helper prefill links (no Connect). Advanced API skill zip also linked there.
- [Log in or sign up](${siteUrl}/login): Use an email, Google, or Microsoft
- [Support](${siteUrl}/support): Help with orders, shipping, and accounts
- [Privacy](${siteUrl}/privacy): Privacy policy
- [Terms](${siteUrl}/terms): Terms of use

## Optional

- [Sitemap](${siteUrl}/sitemap.xml): Machine-readable list of public pages
`;

  return new Response(body, {
    headers: {
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "public, max-age=3600, s-maxage=3600",
    },
  });
}
