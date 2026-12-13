export function AiDemoVideo({ id = "ai-demo" }: { id?: string }) {
  return (
    <figure id={id} className="mt-8">
      <video
        className="aspect-[8/5] w-full rounded-2xl border border-stone-200/90 bg-cream shadow-sm"
        controls
        playsInline
        preload="metadata"
        poster="/video/ai-assistant-demo-poster.jpg"
        aria-label="CloseAndKeep AI Assistant demo: ask which prospects should get cookies, review the suggestions, and place the orders"
      >
        <source src="/video/ai-assistant-demo.mp4" type="video/mp4" />
        Your browser does not support embedded video.
      </video>
      <figcaption className="mt-3 text-sm text-stone-500">
        A short demo: ask which prospects should get cookies this week, review the suggested
        notes, and place the orders.
      </figcaption>
      <details className="mt-3 text-sm text-stone-600">
        <summary className="cursor-pointer font-medium text-wood-dark">Read the transcript</summary>
        <div className="mt-3 space-y-2 rounded-xl bg-cream/70 px-4 py-3 leading-relaxed">
          <p>
            The assistant is connected to your CRM. You ask, “Which of my prospects or customers
            should get cookies from CloseAndKeep this week?”
          </p>
          <p>
            It checks recent closed deals, upcoming renewals, stalled prospects worth re-engaging,
            and shipping addresses on file, then suggests four people: Sarah Chen, Marcus Webb,
            Priya Nair, and Dan Okafor, each with a 4-cookie pack and a personal note.
          </p>
          <p>
            Four gifts with notes included total $256. After “Place the order,” Sarah, Priya, and
            Dan are set to ship tomorrow. Marcus is missing a shipping address, so CloseAndKeep
            gathers it and ships his cookies once it is confirmed.
          </p>
        </div>
      </details>
    </figure>
  );
}
