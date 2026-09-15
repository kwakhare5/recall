"use client";

import { Search } from "lucide-react";

interface SearchBarProps {
  inputRef: React.RefObject<HTMLInputElement | null>;
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
}

export function SearchBar({ inputRef, value, onChange, onSubmit }: SearchBarProps) {
  return (
    <div className="px-6 mb-6">
      <div className="w-full max-w-[640px] mx-auto relative">
        <Search
          className="w-4 h-4 text-ink-muted absolute left-4 top-1/2 -translate-y-1/2 pointer-events-none"
          strokeWidth={1.9}
        />
        <input
          ref={inputRef}
          type="text"
          value={value}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && onSubmit()}
          placeholder="search a project or topic"
          className="w-full h-[52px] pl-11 pr-14 rounded-[12px] bg-surface border border-line shadow-search text-[15px] text-ink placeholder:text-ink-muted focus:outline-none focus:border-ink-muted transition-colors"
        />
        <kbd className="hidden sm:inline-flex items-center px-2 py-1 rounded-[6px] bg-subtle border border-line-subtle text-[11.5px] font-medium text-ink-muted absolute right-3 top-1/2 -translate-y-1/2">
          ⌘K
        </kbd>
      </div>
    </div>
  );
}
