/** Shown by the button that places an order. */
export function PlacingNote() {
  return (
    <p className="mt-3 text-xs leading-relaxed text-stone-500">
      By placing this order, you agree to our{" "}
      <a href="/terms" target="_blank">
        Terms of Service
      </a>
      . You will not be charged until the order can be fulfilled.
    </p>
  );
}
