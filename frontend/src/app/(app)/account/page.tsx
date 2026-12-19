import { Suspense } from "react";

import { PasswordForm } from "@/features/account/password-form";
import { ProfileForm } from "@/features/account/profile-form";
import { requirePage } from "@/shared/lib/current-user";

async function Profile() {
  const user = await requirePage("/account");
  return (
    <div data-testid="page-account" className="grid items-start gap-5 lg:grid-cols-2">
      <ProfileForm email={user.email} displayName={user.displayName} role={user.role} />
      <PasswordForm />
    </div>
  );
}

export default function AccountProfilePage() {
  return (
    <Suspense fallback={null}>
      <Profile />
    </Suspense>
  );
}
