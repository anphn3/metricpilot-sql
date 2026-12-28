import type { ReactNode } from "react";

/** One set: 16 px, one stroke, the color of the text beside it. A word always stands next to it. */
function Icon({ children }: { children: ReactNode }) {
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 16 16"
      width="16"
      height="16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      className="shrink-0"
    >
      {children}
    </svg>
  );
}

/** An icon in front of a word, both on the line of the text around them. */
export function Marked({ icon, tone = "", children }: { icon: ReactNode; tone?: string; children: ReactNode }) {
  return (
    <span className={`inline-flex items-baseline gap-1.5 whitespace-nowrap ${tone}`}>
      <span className="self-center">{icon}</span>
      <span>{children}</span>
    </span>
  );
}

export const Check = () => (
  <Icon>
    <path d="m3 8.5 3.2 3L13 4.5" />
  </Icon>
);
export const Barred = () => (
  <Icon>
    <circle cx="8" cy="8" r="6" />
    <path d="M3.9 3.9 12.1 12.1" />
  </Icon>
);
export const Warning = () => (
  <Icon>
    <path d="M8 2.2 14.3 13.3H1.7Z" />
    <path d="M8 6.5v3M8 11.4v.1" />
  </Icon>
);
export const Down = () => (
  <Icon>
    <path d="m4 6 4 4 4-4" />
  </Icon>
);
export const Ascending = () => (
  <Icon>
    <path d="M8 12.5v-9M4.5 7 8 3.5 11.5 7" />
  </Icon>
);
export const Descending = () => (
  <Icon>
    <path d="M8 3.5v9M4.5 9 8 12.5 11.5 9" />
  </Icon>
);
