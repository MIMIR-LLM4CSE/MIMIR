import React, { useEffect, useId, useRef, useState } from "react";

export interface PickerOption {
  value: string;
  label: string;
  /** A second, dim line or tooltip: the full name when the label is shortened. */
  title?: string;
}

interface Props {
  value: string;
  options: PickerOption[];
  onChange: (value: string) => void;
  ariaLabel: string;
  /** Where the list opens: under the button (the status bar) or over it. */
  placement?: "down" | "up";
  className?: string;
  title?: string;
}

/** Past this many options the list gets a filter field: an endpoint can serve dozens. */
const FILTER_FROM = 8;

/**
 * A choice among a few values, drawn like the panel's other menus. A native `<select>`
 * opens a list the system draws, which no stylesheet reaches: this one is a button and
 * a listbox, with the keys a select has (arrows, Home, End, Enter, Escape) and a filter
 * once the list is long.
 */
export const Picker: React.FC<Props> = ({
  value, options, onChange, ariaLabel, placement = "down", className = "", title,
}) => {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const rootRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const filterRef = useRef<HTMLInputElement>(null);
  const listId = useId();

  const needle = query.trim().toLowerCase();
  const shown = needle
    ? options.filter((o) => `${o.label} ${o.value}`.toLowerCase().includes(needle))
    : options;
  const current = options.find((o) => o.value === value);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (!rootRef.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);

  // Opening puts the cursor on the value chosen, and the focus where the keys go.
  useEffect(() => {
    if (!open) return;
    setQuery("");
    setActive(Math.max(0, options.findIndex((o) => o.value === value)));
    requestAnimationFrame(() => (filterRef.current ?? listRef.current)?.focus());
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  useEffect(() => {
    listRef.current?.querySelector<HTMLElement>(`[data-index="${active}"]`)
      ?.scrollIntoView?.({ block: "nearest" });
  }, [active, open]);

  const close = () => {
    setOpen(false);
    buttonRef.current?.focus();
  };
  const choose = (option: PickerOption | undefined) => {
    if (!option) return;
    if (option.value !== value) onChange(option.value);
    close();
  };
  const onKeyDown = (e: React.KeyboardEvent) => {
    const last = shown.length - 1;
    const step: Record<string, number> = { ArrowDown: 1, ArrowUp: -1 };
    if (e.key in step) {
      e.preventDefault();
      setActive((i) => Math.min(last, Math.max(0, i + step[e.key])));
    } else if (e.key === "Home" || e.key === "End") {
      e.preventDefault();
      setActive(e.key === "Home" ? 0 : last);
    } else if (e.key === "Enter") {
      e.preventDefault();
      choose(shown[active]);
    } else if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      close();
    } else if (e.key === "Tab") {
      setOpen(false);
    }
  };

  return (
    <div className={`picker ${className}`} ref={rootRef}>
      <button
        ref={buttonRef}
        type="button"
        className="picker-btn"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-label={`${ariaLabel}: ${current?.label ?? value}`}
        title={title ?? current?.title ?? current?.label}
        onClick={() => setOpen((o) => !o)}
        onKeyDown={(e) => {
          if (!open && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
            e.preventDefault();
            setOpen(true);
          }
        }}
      >
        <span className="picker-value">{current?.label ?? value}</span>
        <span className="picker-caret" aria-hidden="true" />
      </button>
      {open && (
        <div className={`picker-menu is-${placement}`} onKeyDown={onKeyDown}>
          {options.length > FILTER_FROM && (
            <input
              ref={filterRef}
              className="picker-filter"
              placeholder="Filter…"
              aria-label={`Filter ${ariaLabel.toLowerCase()}`}
              value={query}
              onChange={(e) => { setQuery(e.target.value); setActive(0); }}
            />
          )}
          <ul
            ref={listRef}
            id={listId}
            className="picker-list"
            role="listbox"
            aria-label={ariaLabel}
            tabIndex={-1}
            aria-activedescendant={shown[active] ? `${listId}-${active}` : undefined}
          >
            {shown.length === 0 && <li className="picker-empty">Nothing matches.</li>}
            {shown.map((option, i) => (
              <li
                key={option.value}
                id={`${listId}-${i}`}
                data-index={i}
                role="option"
                aria-selected={option.value === value}
                className={`picker-option${i === active ? " is-active" : ""}`}
                title={option.title}
                onMouseEnter={() => setActive(i)}
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => choose(option)}
              >
                <span className="picker-check" aria-hidden="true">{option.value === value ? "✓" : ""}</span>
                <span className="picker-label">{option.label}</span>
                {option.title && option.title !== option.label && (
                  <span className="picker-sub">{option.title}</span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
};
