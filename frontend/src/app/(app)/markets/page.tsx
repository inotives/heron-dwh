import { ComingSoon } from "@/shared/components/shell/coming-soon";

export default function MarketsPage() {
  return (
    <ComingSoon
      href="/markets"
      title="Markets"
      summary="Prices, charts and comparisons for every tracked asset."
      phase="5b"
      testId="page-markets"
    />
  );
}
