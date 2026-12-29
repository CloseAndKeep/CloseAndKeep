/** Shown by the button that places an order. */
export function PlacingNote() {
  return (
    <p className="mt-4 text-sm text-stone-600">
      By placing this order, you agree to our{" "}
      <a href="/terms" target="_blank">
        Terms of Service
      </a>{" "}
      and will not be charged until the order can be fulfilled.
    </p>
  );
}
