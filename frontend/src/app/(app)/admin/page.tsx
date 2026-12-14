import { RolePage } from "@/shared/components/auth/role-page";

export default function AdminPage() {
  return (
    <RolePage
      minimum="super_admin"
      title="Admin"
      description="Users and access."
      testId="page-admin"
    />
  );
}
