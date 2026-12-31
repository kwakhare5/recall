import { Suspense } from "react";
import { RecallQueryProvider } from "@/components/workspace/query-provider";
import { RecallWorkspace } from "@/components/workspace/recall-workspace";

export default function AppPage() {
  return (
    <RecallQueryProvider>
      <Suspense fallback={<div className="min-h-screen bg-canvas" />}>
        <RecallWorkspace />
      </Suspense>
    </RecallQueryProvider>
  );
}
