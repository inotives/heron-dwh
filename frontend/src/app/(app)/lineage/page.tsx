import { ComingSoon } from "@/shared/components/shell/coming-soon";

export default function LineagePage() {
  return (
    <ComingSoon
      minimum="data_engineer"
      title="Data lineage"
      summary="How each source flows through staging and intermediate models into the marts."
      phase="5c"
      testId="page-lineage"
    />
  );
}
