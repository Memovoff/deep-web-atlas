/** Engraved compass rose: the emblem of the atlas. Purely decorative. */
export function BrandMark({ size = 34, className = '' }: { size?: number; className?: string }) {
  return (
    <svg
      className={`brand-mark ${className}`}
      width={size}
      height={size}
      viewBox="0 0 44 44"
      fill="none"
      aria-hidden="true"
      focusable="false"
    >
      <circle cx="22" cy="22" r="20" stroke="currentColor" strokeWidth="1.2" opacity="0.8" />
      <circle
        cx="22"
        cy="22"
        r="15.5"
        stroke="currentColor"
        strokeWidth="0.9"
        strokeDasharray="1 2.8"
        opacity="0.65"
      />
      <path
        d="M22 1v4.2M22 38.8V43M1 22h4.2M38.8 22H43"
        stroke="currentColor"
        strokeWidth="1.2"
        strokeLinecap="round"
      />
      <path
        d="M7.3 7.3l2.3 2.3M36.7 7.3l-2.3 2.3M7.3 36.7l2.3-2.3M36.7 36.7l-2.3-2.3"
        stroke="currentColor"
        strokeWidth="0.9"
        strokeLinecap="round"
        opacity="0.6"
      />
      <path d="M22 5.6 L25.3 18.7 L22 22 L18.7 18.7 Z" fill="var(--verdigris)" />
      <path d="M22 38.4 L25.3 25.3 L22 22 L18.7 25.3 Z" fill="currentColor" />
      <path d="M5.6 22 L18.7 25.3 L22 22 L18.7 18.7 Z" fill="currentColor" opacity="0.8" />
      <path d="M38.4 22 L25.3 18.7 L22 22 L25.3 25.3 Z" fill="currentColor" opacity="0.8" />
      <circle cx="22" cy="22" r="2.2" fill="var(--paper)" stroke="currentColor" strokeWidth="1.1" />
    </svg>
  );
}
