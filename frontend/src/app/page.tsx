import { Suspense } from "react";

import { Badge } from "@/shared/components/ui/badge";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/shared/components/ui/card";
import { getBackendStatus, type BackendStatus } from "@/shared/lib/backend-health";

const statusVariant = {
  ok: "default",
  degraded: "secondary",
  unreachable: "destructive",
} as const satisfies Record<BackendStatus, "default" | "secondary" | "destructive">;

async function BackendStatusBadge() {
  const status = await getBackendStatus();
  return (
    <Badge variant={statusVariant[status]} data-testid="backend-status">
      {`backend: ${status}`}
    </Badge>
  );
}

export default function Home() {
  return (
    <main className="flex flex-1 items-center justify-center p-8">
      <Card className="w-full max-w-md">
        <CardHeader>
          <CardTitle>heron-dwh</CardTitle>
          <CardDescription>Financial data warehouse and analytics</CardDescription>
        </CardHeader>
        <CardContent>
          <Suspense fallback={<Badge variant="outline">backend: checking</Badge>}>
            <BackendStatusBadge />
          </Suspense>
        </CardContent>
      </Card>
    </main>
  );
}
