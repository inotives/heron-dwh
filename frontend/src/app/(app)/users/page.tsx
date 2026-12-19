import { ComingSoon } from "@/shared/components/shell/coming-soon";

export default function UsersPage() {
  return (
    <ComingSoon
      minimum="super_admin"
      title="Users"
      summary="Add people, set their roles, and turn accounts on or off."
      phase="5d"
      testId="page-users"
    />
  );
}
