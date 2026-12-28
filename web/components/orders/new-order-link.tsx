/** Opens the order form with a full page load, so its security policy applies (see `lib/card-pages.ts`). */
export function NewOrderLink({
  prospectId,
  className,
  children,
}: {
  prospectId?: number;
  className: string;
  children: React.ReactNode;
}) {
  return (
    <a
      href={prospectId ? `/orders/new?prospect_id=${prospectId}` : "/orders/new"}
      className={className}
    >
      {children}
    </a>
  );
}
