import { orderStatusLabel } from "@/lib/order-status";

/** An order as the admin pages get it from the API. */
export type AdminOrder = {
  id: number;
  gift_id: string;
  recipient_name: string;
  recipient_email: string | null;
  shipping_company: string | null;
  shipping_street: string | null;
  shipping_street2: string | null;
  shipping_city: string | null;
  shipping_state: string | null;
  shipping_postal_code: string | null;
  shipping_address: string | null;
  note: string;
  status: string;
  status_options: string[];
  payment_status: string;
  cancel_reason: "declined" | "link_expired" | null;
  price_cents: number | null;
  paid_at: string | null;
  refunded: boolean;
  card_label: string | null;
  card_problem: string | null;
  promo_code: string | null;
  discount_percentage: number | null;
  tracking_number: string | null;
  admin_notes: string | null;
  requested_at: string;
  placed_at: string | null;
  owner_email: string;
  owner_name: string | null;
  owner_company: string | null;
  prospect_name: string;
  prospect_email: string;
  address_requested: boolean;
  address_link_open_count: number;
  address_link_first_opened_at: string | null;
  address_link_last_opened_at: string | null;
  address_submitted_at: string | null;
  address_declined_at: string | null;
};

export type Tone = "gray" | "amber" | "green" | "blue" | "red";
type Badge = { label: string; tone: Tone };

const DELIVERY_TONES: Record<string, Tone> = {
  ready: "amber",
  needs_card: "amber",
  queued: "amber",
  ordered: "blue",
  shipped: "blue",
  delivered: "green",
};

/** Where the gift is, whether or not it's paid. */
export function deliveryLabel(status: string): string {
  return ["ready", "needs_card", "queued"].includes(status)
    ? "To order"
    : orderStatusLabel(status);
}

export function deliveryBadge(status: string): Badge {
  return { label: deliveryLabel(status), tone: DELIVERY_TONES[status] ?? "gray" };
}

/** Whether we have the money, wherever the gift is. */
export function paymentBadge(order: Pick<AdminOrder, "status" | "payment_status">): Badge {
  if (order.payment_status === "paid") return { label: "Charged", tone: "green" };
  if (order.payment_status === "charging") return { label: "Checking charge", tone: "amber" };
  if (order.status === "needs_card") return { label: "Card problem", tone: "red" };
  return { label: "Not charged", tone: "gray" };
}

/** The tabs on the orders page. */
export const ORDER_TABS = [
  { label: "Needs action", statuses: ["ready", "queued"] },
  { label: "Card problem", statuses: ["needs_card"] },
  { label: "Waiting for address", statuses: ["no_address"] },
  { label: "On the way", statuses: ["ordered", "shipped"] },
  { label: "Delivered", statuses: ["delivered"] },
  { label: "Canceled", statuses: ["canceled"] },
  { label: "Not placed", statuses: ["draft"] },
  { label: "All", statuses: [] },
];
