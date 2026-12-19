import { ComingSoon } from "@/shared/components/shell/coming-soon";

export default function OverviewPage() {
  return (
    <ComingSoon
      minimum="data_engineer"
      title="Overview"
      summary="Pipeline health at a glance: loads and builds per day, sources, and open issues."
      phase="5c"
      testId="page-overview"
    />
  );
}
