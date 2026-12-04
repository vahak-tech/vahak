import { Link } from "react-router";
import { PageHeader } from "@/components/app/page";

export function NotFound() {
  return (
    <>
      <PageHeader title="No such page" />
      <p className="text-sm text-muted-foreground">
        That address does not lead anywhere here.{" "}
        <Link to="/" className="underline underline-offset-4">
          Go to the overview
        </Link>
        .
      </p>
    </>
  );
}
