import type { Metadata } from "next";
import Link from "next/link";
import { contactEmail } from "@/lib/site";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { CopyInstructionsButton } from "@/components/ai-helper/copy-instructions-button";
import { CopyTextButton } from "@/components/ai-helper/copy-text-button";
import { AiDemoVideo } from "@/components/marketing/ai-demo-video";

export const metadata: Metadata = {
  title: "Use with AI",
  description:
    "Connect Claude, ChatGPT, or Cursor to place CloseAndKeep cookie gifts — or paste AI Helper instructions for a prefill link.",
  alternates: {
    canonical: "/developers/ai",
  },
  openGraph: {
    url: "/developers/ai",
    title: "CloseAndKeep — Use with AI",
    description:
      "MCP Connect for Claude, ChatGPT, and Cursor. AI Helper stays available with no Connect step.",
  },
};

const EXAMPLE_LINK =
  "https://www.closeandkeep.com/send?name=Dana%20Lee&email=dana%40acme.com&ask_address=1&note=Thanks%20for%20the%20demo%20%E2%80%94%20enjoy%20these%20cookies%21";

// Public MCP URL must be reachable by Claude/ChatGPT/Cursor clouds.
// Production API is the Render service (api.closeandkeep.com is not DNS'd yet).
const MCP_URL =
  process.env.NEXT_PUBLIC_MCP_URL?.replace(/\/$/, "") ||
  "https://closeandkeep-api.onrender.com/mcp";

const CURSOR_DEEPLINK = (() => {
  const config = Buffer.from(
    JSON.stringify({
      url: MCP_URL,
    }),
  ).toString("base64");
  return `cursor://anysphere.cursor-deeplink/mcp/install?name=CloseAndKeep&config=${config}`;
})();

function loadInstructionsText(): string {
  return readFileSync(
    join(process.cwd(), "public/ai-helper-order-cookies/INSTRUCTIONS.txt"),
    "utf8",
  );
}

const EXAMPLE_PROMPTS = [
  {
    prompt:
      "Send 4 cookies to Dana Lee at dana@acme.com to say thanks for the demo.",
    result:
      "Shows you the gift, the total and your card. After you say yes, it places the order with your saved card, and Dana gets an email asking where to send it. Your card is charged when we send the gift.",
  },
  {
    prompt:
      "Send cookies to everyone from today’s demo at Acme: Dana Lee, dana@acme.com, and Sam Park, sam@acme.com. Ship to 500 Main St, Austin, TX 78701.",
    result:
      "Shows both gifts with one total. One yes places both orders. Each gift is charged when we send it.",
  },
  {
    prompt: "Which of my gifts are still waiting for an address?",
    result: "Checks your recent orders and lists the ones with no address yet.",
  },
];

const TROUBLESHOOTING = [
  {
    problem: "It asks you to log in",
    fix: "Log in or sign up with your email, Google or Microsoft. You then go back to the Connect page.",
  },
  {
    problem: "“We could not verify the app asking to connect”",
    fix: "We couldn’t reach the AI app’s website to check that the request is real. Wait a minute, then start again from your AI app.",
  },
  {
    problem: "“This Connect link does not match the app it claims to be from”",
    fix: "Don’t continue from that link. Open your AI app yourself and connect from its settings.",
  },
  {
    problem: "It worked before, but now it asks you to connect again",
    fix: "Access ends after 30 days without use, or when you disconnect. Connect again from your AI app’s settings.",
  },
  {
    problem: "Your prospects or orders are missing",
    fix: "You may have connected a different CloseAndKeep account. Disconnect, log in to the right account on our website, then connect again.",
  },
  {
    problem: "An order you didn’t place shows as “This order isn’t placed yet”",
    fix: "The AI set it up but you didn’t say yes. It won’t be sent unless you place it. Ask the AI to cancel it.",
  },
  {
    problem: "The AI gives you a link instead of placing the order",
    fix: "You don’t have a saved card. Open the link, add a card and tick “Save this payment method”. Next time, the AI can place the order when you say yes.",
  },
  {
    problem: "The recipient didn’t get the address email",
    fix: "It’s sent once the order is placed. If the AI gave you a link, open it and press Place order. Ask the AI for the order’s status, and have the recipient check spam.",
  },
  {
    problem: "You need to change or cancel an order",
    fix: "The AI can’t do that. Email support before the gift ships.",
  },
];

export default function DevelopersAiPage() {
  const instructionsText = loadInstructionsText();

  return (
    <div className="mx-auto max-w-3xl px-4 py-16 sm:px-6">
      <p className="text-sm text-stone-500">
        <Link href="/developers" className="font-medium text-wood-dark hover:underline">
          API
        </Link>
        <span className="mx-2">/</span>
        Use with AI
      </p>
      <h1 className="mt-3 font-display text-4xl tracking-tight text-espresso">Use with AI</h1>
      <p className="mt-4 max-w-2xl text-lg text-stone-600">
        Connect your AI provider (Claude, ChatGPT, Copilot) and place orders straight through your
        chat.
      </p>
      <AiDemoVideo id="ai-demo-developers" />

      <section className="mt-12 space-y-4">
        <h2 className="font-display text-2xl text-espresso">Connect your AI</h2>
        <p className="text-sm text-stone-600">
          MCP URL (same for every host). You need a verified CloseAndKeep account.
        </p>
        <div className="flex flex-wrap items-center gap-3">
          <code className="rounded-md bg-cream/80 px-3 py-2 text-xs text-espresso">{MCP_URL}</code>
          <CopyTextButton text={MCP_URL} label="Copy MCP URL" />
          <Link
            href="/ai-connections"
            className="text-sm font-medium text-wood-dark hover:underline"
          >
            Manage connections
          </Link>
        </div>

        <div className="mt-8 space-y-8">
          <div>
            <h3 className="font-display text-xl text-espresso">Claude</h3>
            <ol className="mt-2 list-decimal space-y-2 pl-5 text-sm text-stone-700">
              <li>Copy the MCP URL above.</li>
              <li>Claude → Settings → Connectors → Add custom connector.</li>
              <li>Paste the URL → Connect → log in to CloseAndKeep → Allow.</li>
            </ol>
          </div>
          <div>
            <h3 className="font-display text-xl text-espresso">ChatGPT</h3>
            <ol className="mt-2 list-decimal space-y-2 pl-5 text-sm text-stone-700">
              <li>Copy the MCP URL above.</li>
              <li>Open ChatGPT settings for custom MCP / connectors (labels vary).</li>
              <li>Paste the URL → Connect → log in to CloseAndKeep → Allow.</li>
            </ol>
          </div>
          <div>
            <h3 className="font-display text-xl text-espresso">Cursor</h3>
            <ol className="mt-2 list-decimal space-y-2 pl-5 text-sm text-stone-700">
              <li>
                <a
                  href={CURSOR_DEEPLINK}
                  className="font-medium text-wood-dark underline"
                >
                  Add to Cursor
                </a>{" "}
                (installs the MCP URL only — no secret in the link).
              </li>
              <li>Or paste the MCP URL into Cursor MCP settings.</li>
              <li>Connect → log in to CloseAndKeep → Allow.</li>
            </ol>
          </div>
        </div>

        <p className="text-sm text-stone-600">
          Ask for a gift in your own words. The AI shows you the gift, the total and your saved card.
          Say yes to place the order. Your card is charged when we send the gift, not when you order
          it. No saved card yet? You get a link to add one and place the order.
        </p>
        <div className="text-sm text-stone-700">
          <p>Once connected, your AI can:</p>
          <ul className="mt-2 list-disc space-y-1 pl-5">
            <li>Add the people you send gifts to as prospects</li>
            <li>Set up one gift or several for you to check, then place them when you say yes</li>
            <li>Look up your orders and check whether one is paid or sent</li>
          </ul>
          <p className="mt-2">
            It can&rsquo;t change or cancel an order. To stop access, use{" "}
            <Link href="/ai-connections" className="font-medium text-wood-dark hover:underline">
              AI connections
            </Link>
            . Need help? See{" "}
            <a href="#troubleshooting" className="font-medium text-wood-dark hover:underline">
              Troubleshooting
            </a>
            .
          </p>
        </div>
      </section>

      <section id="examples" className="mt-12 space-y-4 text-sm leading-relaxed text-stone-700">
        <h2 className="font-display text-2xl text-espresso">Things to ask</h2>
        <ul className="space-y-4">
          {EXAMPLE_PROMPTS.map(({ prompt, result }) => (
            <li key={prompt}>
              <p className="font-medium text-espresso">“{prompt}”</p>
              <p className="mt-1">{result}</p>
            </li>
          ))}
        </ul>
      </section>

      <section
        id="troubleshooting"
        className="mt-12 space-y-4 text-sm leading-relaxed text-stone-700"
      >
        <h2 className="font-display text-2xl text-espresso">Troubleshooting</h2>
        <dl className="space-y-4">
          {TROUBLESHOOTING.map(({ problem, fix }) => (
            <div key={problem}>
              <dt className="font-medium text-espresso">{problem}</dt>
              <dd className="mt-1">{fix}</dd>
            </div>
          ))}
        </dl>
        <p>
          Still stuck? Email{" "}
          <a
            href={`mailto:${contactEmail}`}
            className="font-medium text-wood-dark hover:underline"
          >
            {contactEmail}
          </a>{" "}
          with the AI app you use and the exact message you see.
        </p>
      </section>

      <section id="ai-helper" className="mt-16 space-y-3 text-sm leading-relaxed text-stone-700">
        <h2 className="font-display text-2xl text-espresso">AI Helper (no Connect)</h2>
        <p>
          Paste instructions once into a shared Claude Project or ChatGPT GPT. The AI returns a
          prefill <code className="text-xs">/send?…</code> link — it does not place the order.
        </p>
        <div className="flex flex-wrap items-center gap-3">
          <CopyInstructionsButton text={instructionsText} />
          <a
            href="/ai-helper-order-cookies/INSTRUCTIONS.txt"
            download="ai-helper-order-cookies-INSTRUCTIONS.txt"
            className="inline-flex items-center rounded-full border border-stone-300 bg-white px-5 py-2.5 text-sm font-medium text-espresso transition hover:border-wood hover:text-wood-dark"
          >
            Download .txt
          </a>
        </div>
        <p className="rounded-xl bg-cream/80 px-4 py-3 text-xs break-all text-stone-600">
          Example link shape: {EXAMPLE_LINK}
        </p>
      </section>

      <section className="mt-12 space-y-3 text-sm leading-relaxed text-stone-700">
        <h2 className="font-display text-2xl text-espresso">Privacy</h2>
        <p>
          Recipient name, email, address, and gift note go to the AI host you connect (and to
          CloseAndKeep when an order is created). The AI sees your saved card’s brand and last 4
          digits, never the full number.
        </p>
      </section>

      <section className="mt-12 space-y-3 text-sm leading-relaxed text-stone-700">
        <h2 className="font-display text-2xl text-espresso">Advanced: API skill</h2>
        <p>
          Power users / CRM scripts can still use a <code className="text-xs">cak_</code> API key
          and the skill zip. Most sellers should use Connect or AI Helper.
        </p>
        <p>
          <a
            href="/skills/closeandkeep-orders.zip"
            download="closeandkeep-orders.zip"
            className="font-medium text-wood-dark hover:underline"
          >
            Download closeandkeep-orders.zip
          </a>
          {" · "}
          <Link href="/api-keys" className="font-medium text-wood-dark hover:underline">
            API keys
          </Link>
          {" · "}
          <Link href="/developers" className="font-medium text-wood-dark hover:underline">
            HTTP examples
          </Link>
        </p>
      </section>
    </div>
  );
}
