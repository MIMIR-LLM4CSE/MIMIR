import React from "react";

/** Monochrome line icons for the composer's controls: they paint in currentColor, so
 *  they follow the theme and the mode colour where a colour emoji would not. */
const Svg: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <svg
    className="ui-icon"
    viewBox="0 0 16 16"
    fill="none"
    stroke="currentColor"
    strokeWidth={1.4}
    strokeLinecap="round"
    strokeLinejoin="round"
    aria-hidden="true"
    focusable="false"
  >
    {children}
  </svg>
);

export const PlusIcon = () => (
  <Svg>
    <path d="M8 3v10M3 8h10" />
  </Svg>
);

export const EjectIcon = () => (
  <Svg>
    <path d="M8 3l5 6H3zM3 12.5h10" />
  </Svg>
);

export const PlanIcon = () => (
  <Svg>
    <path d="M6 4h8M6 8h8M6 12h8" />
    <path d="M2.5 4h.01M2.5 8h.01M2.5 12h.01" strokeWidth={2} />
  </Svg>
);

export const AskIcon = () => (
  <Svg>
    <path d="M2.5 3.5h11v7h-6l-3 2.5v-2.5h-2z" />
  </Svg>
);

export const LockIcon = () => (
  <Svg>
    <rect x="3" y="7" width="10" height="7" rx="1.5" />
    <path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2" />
  </Svg>
);

export const BoltIcon = () => (
  <Svg>
    <path d="M9 1.5L3.5 9H8l-1 5.5L12.5 7H8z" />
  </Svg>
);

export const BoltCircleIcon = () => (
  <Svg>
    <circle cx="8" cy="8" r="6.3" />
    <path d="M8.8 3.8L5.5 8.6h2.6l-.9 3.6 3.3-4.8H7.9z" />
  </Svg>
);

export const SendIcon = () => (
  <Svg>
    <path d="M8 13V3M3.5 7.5L8 3l4.5 4.5" />
  </Svg>
);

export const StopIcon = () => (
  <Svg>
    <rect x="4" y="4" width="8" height="8" rx="1.5" fill="currentColor" />
  </Svg>
);

export const DetachIcon = () => (
  <Svg>
    <path d="M6.5 9.5l-2 2a2.1 2.1 0 0 1-3-3l2-2M9.5 6.5l2-2a2.1 2.1 0 0 1 3 3l-2 2" />
    <path d="M10 13.5v1M13.5 10h1M6 2.5v-1M2.5 6h-1" />
  </Svg>
);

export const PanelIcon = () => (
  <Svg>
    <rect x="2" y="3" width="12" height="10" rx="1.8" />
    <path d="M6.2 3v10" />
  </Svg>
);

export const SlidersIcon = () => (
  <Svg>
    <path d="M2.5 5h6M12 5h1.5M2.5 11H4M7.5 11h6" />
    <circle cx="10.2" cy="5" r="1.7" />
    <circle cx="5.8" cy="11" r="1.7" />
  </Svg>
);

/** Points right; the stylesheet turns it. */
export const ChevronIcon = () => (
  <Svg>
    <path d="M6.5 4.5 10 8l-3.5 3.5" />
  </Svg>
);
