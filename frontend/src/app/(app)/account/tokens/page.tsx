import { Suspense } from "react";

import { TokensPanel } from "@/features/account/tokens-panel";
import { requirePage } from "@/shared/lib/current-user";

async function Tokens() {
  await requirePage("/account/tokens");
  return (
    <div data-testid="page-account-tokens">
      <TokensPanel />
    </div>
  );
}

export default function AccountTokensPage() {
  return (
    <Suspense fallback={null}>
      <Tokens />
    </Suspense>
  );
}
