import type { Tone } from "@/lib/admin-orders";

const TONES: Record<Tone, string> = {
  gray: "bg-stone-100 text-stone-700",
  amber: "bg-amber-100 text-amber-900",
  green: "bg-emerald-100 text-emerald-800",
  blue: "bg-sky-100 text-sky-800",
  red: "bg-rose-100 text-rose-800",
};

export function Badge({ label, tone }: { label: string; tone: Tone }) {
  return (
    <span
      className={`whitespace-nowrap rounded-full px-2.5 py-0.5 text-xs font-medium ${TONES[tone]}`}
    >
      {label}
    </span>
  );
}
