import { ComingSoon } from "@/shared/components/shell/coming-soon";

export default function AuditPage() {
  return (
    <ComingSoon
      minimum="super_admin"
      title="Audit log"
      summary="Every change to users and access tokens, with who made it and when."
      phase="5d"
      testId="page-audit"
    />
  );
}
