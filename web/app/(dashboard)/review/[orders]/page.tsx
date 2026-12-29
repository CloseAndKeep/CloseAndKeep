import type { Metadata } from "next";
import { ReviewOrder } from "./review-order";

// Rendered per request so each load gets its own script nonce (see middleware.ts).
export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Review your order" };

/** `/review/12`, or `/review/12,13,14` to place a CSV file's orders together. */
export default function ReviewOrderPage({ params }: { params: { orders: string } }) {
  return <ReviewOrder orders={decodeURIComponent(params.orders)} />;
}
