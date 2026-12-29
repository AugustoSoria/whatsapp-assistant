export default function Logo({ className = "h-8 w-8" }: { className?: string }) {
  return (
    <svg viewBox="0 0 32 32" className={className} aria-hidden="true">
      <rect width="32" height="32" rx="8" fill="currentColor" />
      <path
        d="M10.5 8.5c-2.4 0-4 1.9-4 4.6 0 2.4.9 3.9 1.6 6.1.6 2 .9 4.3 2.4 4.3 1.6 0 1.6-3.6 3.1-3.6h.8c1.5 0 1.5 3.6 3.1 3.6 1.5 0 1.8-2.3 2.4-4.3.7-2.2 1.6-3.7 1.6-6.1 0-2.7-1.6-4.6-4-4.6-1.6 0-2.3.8-3.5.8s-1.9-.8-3.5-.8z"
        fill="#fff"
      />
    </svg>
  );
}
