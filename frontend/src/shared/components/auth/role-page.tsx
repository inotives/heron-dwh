import { Suspense } from "react";

import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/shared/components/ui/card";
import { requireRole } from "@/shared/lib/current-user";
import type { Role } from "@/shared/lib/session";

type RolePageProps = {
  minimum: Role;
  title: string;
  description: string;
  testId: string;
};

async function RoleGatedContent({ minimum, title, description, testId }: RolePageProps) {
  // Defense in depth: proxy.ts already redirected lower roles.
  await requireRole(minimum);
  return (
    <Card className="max-w-2xl" data-testid={testId}>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
        <CardDescription>{description}</CardDescription>
      </CardHeader>
      <CardContent className="text-sm text-muted-foreground">Placeholder page.</CardContent>
    </Card>
  );
}

/** A placeholder page shown only to `minimum` and higher roles. */
export function RolePage(props: RolePageProps) {
  return (
    <Suspense fallback={null}>
      <RoleGatedContent {...props} />
    </Suspense>
  );
}
