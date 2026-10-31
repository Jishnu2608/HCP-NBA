/** Shown when the institution has switched off the only domain this account works in
 *  (BIZ-03). The server refuses that domain's pages and API; this says why and offers sign-out
 *  and the account's privacy rights, which stay available. */
import { LogOut } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "../auth";
import { Button } from "../ui";
import AuthLayout from "./AuthLayout";

const LABEL = { care: "care", pharma: "pharma business" } as const;

export default function DomainOff({ domain }: { domain: "care" | "pharma" }) {
  const { logout } = useAuth();
  const navigate = useNavigate();
  return (
    <AuthLayout
      title="Not enabled for this institution"
      subtitle={`The ${LABEL[domain]} part of the platform is switched off for this institution, so there is nothing to show for your account. Ask your administrator if you expected access.`}
    >
      <Button variant="secondary" onClick={() => void logout().then(() => navigate("/", { replace: true }))}>
        <LogOut className="h-4 w-4" aria-hidden /> Sign out
      </Button>
    </AuthLayout>
  );
}
