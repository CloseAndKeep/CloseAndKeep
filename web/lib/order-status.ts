/** What we call each order status. Statuses are documented on `GiftOrderModel.status` in the API. */
const SELLER_LABELS: Record<string, string> = {
  draft: "Not placed yet",
  no_address: "Waiting for address",
  ready: "Getting ready to send",
  queued: "Paid",
  ordered: "Ordered",
  shipped: "Shipped",
  delivered: "Delivered",
  canceled: "Canceled",
};

const TEAM_LABELS: Record<string, string> = {
  ...SELLER_LABELS,
  ready: "Ready to fulfill",
  queued: "Paid, OK to order",
};

export function orderStatusLabel(status: string): string {
  return SELLER_LABELS[status] ?? status;
}

export function teamStatusLabel(status: string): string {
  return TEAM_LABELS[status] ?? status;
}
