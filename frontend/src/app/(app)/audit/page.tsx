import { ComingSoon } from "@/shared/components/shell/coming-soon";

export default function AuditPage() {
  return (
    <ComingSoon
      href="/audit"
      title="Audit log"
      summary="Every change to users and access tokens, with who made it and when."
      phase="5d"
      testId="page-audit"
    />
  );
}
