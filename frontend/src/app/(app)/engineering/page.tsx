import { RolePage } from "@/shared/components/auth/role-page";

export default function EngineeringPage() {
  return (
    <RolePage
      minimum="data_engineer"
      title="Engineering"
      description="Ingestion and transformation jobs."
      testId="page-engineering"
    />
  );
}
