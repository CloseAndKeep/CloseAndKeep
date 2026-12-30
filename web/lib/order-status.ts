/** What sellers see for each order status. Documented on `GiftOrderModel.status` in the API. */
const SELLER_LABELS: Record<string, string> = {
  draft: "Not placed yet",
  no_address: "Waiting for address",
  ready: "Getting ready to send",
  needs_card: "Needs another card",
  queued: "Paid, being sent",
  ordered: "Ordered",
  shipped: "Shipped",
  delivered: "Delivered",
  canceled: "Canceled",
};

export function orderStatusLabel(status: string): string {
  return SELLER_LABELS[status] ?? status;
}
