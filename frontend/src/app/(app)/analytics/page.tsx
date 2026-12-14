import { RolePage } from "@/shared/components/auth/role-page";

export default function AnalyticsPage() {
  return (
    <RolePage
      minimum="data_analyst"
      title="Analytics"
      description="Market data and asset analytics."
      testId="page-analytics"
    />
  );
}
