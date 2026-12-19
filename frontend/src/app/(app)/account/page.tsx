import { ComingSoon } from "@/shared/components/shell/coming-soon";

// Replaced by the Profile tab in T-0007.
export default function AccountPage() {
  return (
    <ComingSoon
      href="/account"
      title="Account settings"
      summary="Your profile, password and access tokens."
      phase="5a"
      testId="page-account"
    />
  );
}
