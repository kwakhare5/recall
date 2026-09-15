export function RecallMark({ className = "w-6 h-6" }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      className={className}
      aria-hidden="true"
      xmlns="http://www.w3.org/2000/svg"
    >
      <rect width="24" height="24" rx="7" fill="#161614" />
      <circle cx="12" cy="15.8" r="2.2" fill="none" stroke="#8F8C83" strokeWidth="1.4" />
      <circle cx="12" cy="8.4" r="2.8" fill="#C79A3F" />
    </svg>
  );
}
