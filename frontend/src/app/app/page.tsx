import { Suspense } from "react";
import { RecallWorkspace } from "@/components/workspace/recall-workspace";

export default function AppPage() {
  return (
    <Suspense fallback={<div className="min-h-screen bg-canvas" />}>
      <RecallWorkspace />
    </Suspense>
  );
}
