import type { Metadata } from "next";
import { ReviewOrder } from "./review-order";

// Rendered per request so each load gets its own script nonce (see middleware.ts).
export const dynamic = "force-dynamic";
// The link is private to the seller, so don't pass it on to other sites.
export const metadata: Metadata = { title: "Review your order", referrer: "same-origin" };

export default function ReviewOrderPage({ params }: { params: { token: string } }) {
  return <ReviewOrder token={params.token} />;
}
