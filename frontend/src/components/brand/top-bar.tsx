"use client";

import { Plus } from "lucide-react";
import { RecallMark } from "./recall-mark";

interface TopBarProps {
  onGoHome: () => void;
  onAddThread: () => void;
  rightSlot?: React.ReactNode;
}

export function TopBar({ onGoHome, onAddThread, rightSlot }: TopBarProps) {
  return (
    <header className="w-full h-16 px-6 flex items-center justify-between">
      <button
        type="button"
        onClick={onGoHome}
        className="inline-flex items-center gap-2.5 cursor-pointer group"
        aria-label="recall home"
      >
        <RecallMark className="w-6 h-6 transition-transform group-hover:scale-105" />
        <span className="text-[15px] font-semibold tracking-[-0.01em] text-ink">
          recall
        </span>
      </button>

      {rightSlot ?? (
        <button
          type="button"
          onClick={onAddThread}
          className="inline-flex items-center gap-1.5 h-9 px-4 rounded-full bg-ink text-surface text-[13px] font-medium hover:bg-[#2a2a26] transition-colors cursor-pointer"
        >
          <Plus className="w-3.5 h-3.5" strokeWidth={2.2} />
          add thread
        </button>
      )}
    </header>
  );
}
