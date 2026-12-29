import { ProfileCardForm } from "./profile-card-form";

// Rendered per request so each load gets its own script nonce (see middleware.ts).
export const dynamic = "force-dynamic";

export default function ProfileCardPage() {
  return <ProfileCardForm />;
}
