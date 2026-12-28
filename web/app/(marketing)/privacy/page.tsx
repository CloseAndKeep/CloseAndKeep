import type { Metadata } from "next";
import Link from "next/link";
import { contactEmail } from "@/lib/site";

export const metadata: Metadata = {
  title: "Privacy Policy",
  description: "How CloseAndKeep collects, uses, and protects your data.",
  alternates: {
    canonical: "/privacy",
  },
};

function ContactEmailLink() {
  return (
    <a href={`mailto:${contactEmail}`} className="text-wood-dark hover:underline">
      {contactEmail}
    </a>
  );
}

export default function PrivacyPage() {
  return (
    <div className="mx-auto max-w-3xl px-4 py-16 sm:px-6">
      <h1 className="font-display text-4xl tracking-tight text-espresso">Privacy Policy</h1>
      <p className="mt-4 text-sm text-stone-500">Last updated: December 26, 2026</p>

      <div className="mt-8 space-y-8 text-sm leading-relaxed text-stone-700">
        <p>
          CloseAndKeep (&ldquo;CloseAndKeep,&rdquo; &ldquo;we,&rdquo; &ldquo;us,&rdquo; or
          &ldquo;our&rdquo;) respects your privacy and the privacy of the people you send gifts to.
          This Privacy Policy explains what information we collect, how we use it, and the choices
          available to you. It applies to our website, application, and gifting services (the
          &ldquo;Service&rdquo;).
        </p>
        <p>
          Because of how CloseAndKeep works, we collect information about two different groups of
          people: (1) our customers, who create accounts and place orders, and (2) gift recipients,
          whose information is mostly provided to us by our customers. Both are covered below.
        </p>

        <section>
          <h2 className="font-display text-xl text-espresso">1. Information We Collect</h2>

          <h3 className="mt-4 font-medium text-espresso">
            1.1 Information from Account Holders (Customers)
          </h3>
          <ul className="mt-2 list-disc space-y-1 pl-5">
            <li>
              <span className="font-medium text-espresso">Account information:</span> name, work
              email, company name, and a profile photo if you add one.
            </li>
            <li>
              <span className="font-medium text-espresso">Google sign-in:</span> if you sign in with
              Google, we receive your name, email address, profile picture link, and Google account
              ID. We store your name, email address, and account ID to create your account and log
              you in, and otherwise use them like the rest of your account information. We do not
              get access to your Gmail, contacts, or files.
            </li>
            <li>
              <span className="font-medium text-espresso">Microsoft sign-in:</span> if you sign in
              with Microsoft, we receive your name, email address, and Microsoft account ID. We
              store them to create your account and log you in, and otherwise use them like the rest
              of your account information. We do not get access to your Outlook, contacts, or files.
            </li>
            <li>
              <span className="font-medium text-espresso">Order information:</span> gift selections,
              order history, notes/messages you write to recipients, and deal status you
              track (e.g., won/lost/open).
            </li>
            <li>
              <span className="font-medium text-espresso">Payment information:</span> processed
              by Stripe. You enter your card in a form from Stripe, and CloseAndKeep does not
              receive or store full card numbers. We keep Stripe reference IDs for your customer
              record, card, and payments, and show you the card&rsquo;s brand and last 4 digits from
              Stripe.
            </li>
            <li>
              <span className="font-medium text-espresso">Connected services:</span> if you create
              an API key or connect another service, such as a CRM, we store the connection details
              and the information that service sends us so it can work with your account.
            </li>
            <li>
              <span className="font-medium text-espresso">Messages to us:</span> when you email us,
              we keep that correspondence, including your email address, so we can refer to it if you
              contact us again.
            </li>
            <li>
              <span className="font-medium text-espresso">Usage data:</span> technical
              information sent with each request, such as IP address and browser type, which our
              servers and hosting providers may log to run and secure the Service.
            </li>
          </ul>

          <h3 className="mt-4 font-medium text-espresso">
            1.2 Information About Gift Recipients (Third Parties)
          </h3>
          <p className="mt-2">
            When you save a prospect or place an order, you provide us with information about your
            intended recipient, which may include:
          </p>
          <ul className="mt-2 list-disc space-y-1 pl-5">
            <li>Name and email address</li>
            <li>Shipping address</li>
            <li>Company name (if provided)</li>
            <li>Any personal details included in your gift note</li>
          </ul>
          <p className="mt-2">
            Recipients do not create accounts, and most of this information comes from our
            customers. If a customer asks us to collect the shipping address, we email the recipient
            a link, and the recipient can give us the address directly or decline the gift. We use
            recipient information to fulfill and ship the gift and to show the customer their
            prospects, orders, and results, as described below.
          </p>
          <p className="mt-2">
            When a recipient opens the address form, submits an address, or declines a gift, we
            record that event, the time, and whether it came from the email link or a redeem code.
            We do not store IP addresses, device details, or location for these counts. Each account
            can see these counts for its own gifts only.
          </p>

          <h3 className="mt-4 font-medium text-espresso">1.3 Cookies and Similar Technologies</h3>
          <p className="mt-2">
            We use a cookie to keep you logged in, and a short-lived one while you sign in with
            Google or Microsoft. We do not use advertising cookies or third-party
            analytics tools on our website. You can block cookies in your browser settings, but you
            will not be able to log in if you do. Our card form is provided by Stripe,
            which uses its own cookies and device information to run the form and prevent fraud.
          </p>
        </section>

        <section>
          <h2 className="font-display text-xl text-espresso">2. How We Use Information</h2>
          <p className="mt-2">We use the information above to:</p>
          <ul className="mt-2 list-disc space-y-1 pl-5">
            <li>Create and maintain customer accounts;</li>
            <li>Process orders and payments;</li>
            <li>
              Prepare, package, and ship gifts to recipients through our bakery/vendor and shipping
              partners;
            </li>
            <li>
              Send customers order receipts, shipping and delivery updates, and account and billing
              notices;
            </li>
            <li>
              Email recipients to ask for a shipping address, including a reminder, when a customer
              asks us to;
            </li>
            <li>Provide customer support;</li>
            <li>
              Monitor, maintain, and improve the Service, including fraud prevention and security;
            </li>
            <li>Communicate with you about the Service; and</li>
            <li>Comply with legal obligations.</li>
          </ul>
          <p className="mt-2">
            We do not use gift recipient information for our own marketing purposes, and we do not
            sell recipient information.
          </p>
        </section>

        <section>
          <h2 className="font-display text-xl text-espresso">3. How We Share Information</h2>
          <p className="mt-2">We share information only as needed to operate the Service:</p>
          <ul className="mt-2 list-disc space-y-1 pl-5">
            <li>
              <span className="font-medium text-espresso">Service providers:</span> Stripe (payment
              processing), and the bakeries and shipping carriers that prepare and deliver gifts.
              Bakeries and carriers receive what they need to make and deliver the gift, such as the
              recipient&rsquo;s name, address, and gift note, and an email address if they require
              one. They do not receive your payment details.
            </li>
            <li>
              <span className="font-medium text-espresso">Infrastructure providers:</span> Vercel
              (website hosting), Render (application hosting), Neon (database), and Resend and our
              business email provider (email). They process data so we can run the Service.
            </li>
            <li>
              <span className="font-medium text-espresso">Customers and gift recipients:</span> a
              recipient can see the gift and note, and our emails to them show the sender&rsquo;s
              name, company, and profile photo, if provided. The customer who sent the gift can see
              the recipient&rsquo;s shipping address and the status of the gift.
            </li>
            <li>
              <span className="font-medium text-espresso">Services you connect:</span> if you
              connect another service or an AI assistant to your account, or use an API key, we
              disclose your information to it at your direction. That service&rsquo;s own privacy
              policy applies to what it receives.
            </li>
            <li>
              <span className="font-medium text-espresso">Legal and safety reasons:</span> we may
              disclose information if required by law, subpoena, or legal process, or to protect the
              rights, property, or safety of CloseAndKeep, our customers, or others.
            </li>
            <li>
              <span className="font-medium text-espresso">Business transfers:</span> if CloseAndKeep
              is involved in a merger, acquisition, or sale of assets, information may be transferred
              as part of that transaction, subject to this Policy or a successor policy.
            </li>
          </ul>
          <p className="mt-2">
            We do not sell personal information to third parties for their own marketing purposes.
          </p>
        </section>

        <section>
          <h2 className="font-display text-xl text-espresso">4. Data Retention</h2>
          <ul className="mt-2 list-disc space-y-1 pl-5">
            <li>
              Account data is retained for as long as your account is active, and for a reasonable
              period afterward to comply with legal, tax, and accounting obligations.
            </li>
            <li>
              Recipient data (such as name, email, shipping address, and gift note) is retained as
              part of the customer&rsquo;s records for as long as the customer&rsquo;s account is
              active and as needed to fulfill orders, support delivery issues or refund requests, and
              meet legal, tax, and accounting obligations. We do not delete it on a fixed schedule. A
              customer or recipient can ask us to delete it sooner, as described below.
            </li>
            <li>
              Payment metadata is retained per Stripe&rsquo;s and our own recordkeeping requirements
              (typically tied to tax and accounting retention rules).
            </li>
          </ul>
        </section>

        <section>
          <h2 className="font-display text-xl text-espresso">5. Your Rights and Choices</h2>

          <h3 className="mt-4 font-medium text-espresso">5.1 Customers (Account Holders)</h3>
          <p className="mt-2">
            You can view your account information and change your profile photo by logging into
            your account. To access or correct other information, or to request deletion
            of your account, contact us at <ContactEmailLink />. Deletion is subject to our
            legitimate need to retain certain records (e.g., for tax purposes).
          </p>

          <h3 className="mt-4 font-medium text-espresso">5.2 Gift Recipients</h3>
          <p className="mt-2">
            If you received a gift through CloseAndKeep and would like to know what information we
            hold about you, or would like it corrected or deleted, you can contact us at{" "}
            <ContactEmailLink />. We will honor deletion requests once any pending shipment or support matter tied
            to that data is resolved.
          </p>

          <h3 className="mt-4 font-medium text-espresso">
            5.3 State and International Privacy Rights
          </h3>
          <p className="mt-2">
            Depending on where you live, you may have additional rights under laws such as the
            Colorado Privacy Act, the California Consumer Privacy Act (CCPA/CPRA), or the EU/UK
            General Data Protection Regulation (GDPR), including rights to access, correct, delete, or
            port your personal information, and to opt out of certain processing. To exercise these
            rights, contact us at <ContactEmailLink />. We may need to verify your identity before
            responding to a request. We will not discriminate against you for exercising these
            rights.
          </p>
        </section>

        <section>
          <h2 className="font-display text-xl text-espresso">6. Security</h2>
          <p className="mt-2">
            We use reasonable safeguards designed to protect information, including SSL/TLS
            encryption in transit and access controls on our systems.
            No method of transmission or storage is completely secure, and we cannot guarantee
            absolute security.
          </p>
        </section>

        <section>
          <h2 className="font-display text-xl text-espresso">7. Children&rsquo;s Privacy</h2>
          <p className="mt-2">
            The Service is intended for business use by adults and is not directed to children under
            16. We do not knowingly collect personal information from children. If you believe a
            child has provided us information, contact us at <ContactEmailLink /> and we will delete it.
          </p>
        </section>

        <section>
          <h2 className="font-display text-xl text-espresso">8. International Data Transfers</h2>
          <p className="mt-2">
            If you access the Service from outside the United States, your information may be
            transferred to and processed in the United States or other countries where our service
            providers operate, which may have different data protection laws than your country.
          </p>
        </section>

        <section>
          <h2 className="font-display text-xl text-espresso">9. AI Assistants</h2>
          <p className="mt-2">
            You can connect an AI assistant, such as Claude or ChatGPT, to your CloseAndKeep account.
            When you do:
          </p>
          <ul className="mt-2 list-disc space-y-1 pl-5">
            <li>
              <span className="font-medium text-espresso">What we receive:</span> only what the
              assistant sends to our tools, such as a prospect&rsquo;s name and email, a shipping
              address, and a gift note. We do not receive the rest of your chat. We keep these
              details, including gift drafts you do not confirm, as described in Section 4.
            </li>
            <li>
              <span className="font-medium text-espresso">What the assistant receives:</span> the
              prospects, gift options, and orders from your account that it asks for. The company
              that provides the assistant handles that information, and your chat, under its own
              privacy policy.
            </li>
            <li>
              <span className="font-medium text-espresso">Payments:</span> when you
              confirm an order, we use the card saved in your account. The assistant can see its
              brand and last 4 digits. If you have no saved card, you add one on our website. We
              never ask for card numbers in chat.
            </li>
            <li>
              <span className="font-medium text-espresso">Access:</span> we store the name of the
              assistant and hashed access tokens. To end access right away, disconnect the
              assistant on the AI connections page in your account. Otherwise, access ends after 30
              days without use.
            </li>
          </ul>
        </section>

        <section>
          <h2 className="font-display text-xl text-espresso">10. Third-Party Links</h2>
          <p className="mt-2">
            Our Service may contain links to third-party websites. This Privacy Policy does not apply to those third-party sites, and we
            encourage you to review their privacy policies.
          </p>
        </section>

        <section>
          <h2 className="font-display text-xl text-espresso">11. Changes to This Policy</h2>
          <p className="mt-2">
            We may update this Privacy Policy from time to time. If we make material changes, we will
            update the &ldquo;Last updated&rdquo; date above and, where appropriate, notify customers
            by email or through the Service.
          </p>
        </section>

        <section>
          <h2 className="font-display text-xl text-espresso">12. Contact Us</h2>
          <p className="mt-2">
            If you have questions about this Privacy Policy or want to exercise your privacy rights,
            contact us at:
          </p>
          <p className="mt-2">
            CloseAndKeep
            <br />
            <ContactEmailLink />
          </p>
        </section>
      </div>

      <p className="mt-10 text-xs text-stone-500">
        Parts of this policy are adapted from the{" "}
        <a
          href="https://github.com/basecamp/policies"
          className="text-wood-dark hover:underline"
        >
          Basecamp open-source policies
        </a>{" "}
        /{" "}
        <a
          href="https://creativecommons.org/licenses/by/4.0/"
          className="text-wood-dark hover:underline"
        >
          CC BY 4.0
        </a>
        .
      </p>

      <p className="mt-10 text-sm text-stone-500">
        <Link href="/" className="text-wood-dark hover:underline">
          ← Back home
        </Link>
      </p>
    </div>
  );
}
