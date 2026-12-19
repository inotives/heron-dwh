import { ComingSoon } from "@/shared/components/shell/coming-soon";

export default function CustomSourcesPage() {
  return (
    <ComingSoon
      minimum="data_engineer"
      title="Custom sources"
      summary="Your own data sources, registered next to the built-in ones."
      phase="5c"
      testId="page-custom-sources"
    />
  );
}
