import { GitPullRequest, CircleDot, Phone, MessageSquare, Mail } from "lucide-react";
import type { SourceKind } from "@/lib/types";

export function SourceIcon({ kind }: { kind: SourceKind }) {
  const iconClass = "w-[15px] h-[15px] text-ink-secondary";
  return (
    <span className="w-8 h-8 rounded-[8px] bg-subtle flex items-center justify-center shrink-0">
      {kind === "github_pr" && <GitPullRequest className={iconClass} strokeWidth={1.75} />}
      {kind === "github_issue" && <CircleDot className={iconClass} strokeWidth={1.75} />}
      {kind === "call_note" && <Phone className={iconClass} strokeWidth={1.75} />}
      {kind === "slack" && <MessageSquare className={iconClass} strokeWidth={1.75} />}
      {kind === "email" && <Mail className={iconClass} strokeWidth={1.75} />}
    </span>
  );
}

export function sourceKindLabel(kind: SourceKind): string {
  switch (kind) {
    case "github_pr":
      return "GitHub PR";
    case "github_issue":
      return "GitHub issue";
    case "call_note":
      return "call note";
    case "slack":
      return "Slack";
    case "email":
      return "email";
  }
}

export function sourceShortLabel(kind: SourceKind): string {
  switch (kind) {
    case "github_pr":
      return "PR";
    case "github_issue":
      return "issue";
    case "call_note":
      return "call note";
    case "slack":
      return "Slack";
    case "email":
      return "email";
  }
}
