import type { ReactNode } from "react";

const P = { fill: "none", stroke: "currentColor", strokeWidth: 2, strokeLinecap: "round", strokeLinejoin: "round" } as const;

export const Icon = {
  grid: (c = "") => (<svg className={c} width="18" height="18" viewBox="0 0 24 24" {...P} aria-hidden="true"><rect x="3" y="3" width="7" height="7" rx="1" /><rect x="14" y="3" width="7" height="7" rx="1" /><rect x="3" y="14" width="7" height="7" rx="1" /><rect x="14" y="14" width="7" height="7" rx="1" /></svg>),
  camera: (c = "") => (<svg className={c} width="18" height="18" viewBox="0 0 24 24" {...P} aria-hidden="true"><path d="M3 8l2-3h4l1-2h4l1 2h4l2 3v11H3z" /><circle cx="12" cy="13" r="4" /></svg>),
  download: (c = "") => (<svg className={c} width="18" height="18" viewBox="0 0 24 24" {...P} aria-hidden="true"><path d="M12 3v12M7 10l5 5 5-5M4 17v3h16v-3" /></svg>),
  gear: (c = "") => (<svg className={c} width="18" height="18" viewBox="0 0 24 24" {...P} aria-hidden="true"><circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z" /></svg>),
  back: (c = "") => (<svg className={c} width="18" height="18" viewBox="0 0 24 24" {...P} aria-hidden="true"><path d="M15 5l-7 7 7 7" /></svg>),
  plus: (c = "") => (<svg className={c} width="16" height="16" viewBox="0 0 24 24" {...P} strokeWidth={2.4} aria-hidden="true"><path d="M12 5v14M5 12h14" /></svg>),
  search: (c = "") => (<svg className={c} width="16" height="16" viewBox="0 0 24 24" {...P} aria-hidden="true"><circle cx="11" cy="11" r="7" /><path d="M20 20l-4-4" /></svg>),
  spark: (c = "") => (<svg className={c} width="16" height="16" viewBox="0 0 24 24" {...P} aria-hidden="true"><path d="M12 3l2 5 5 2-5 2-2 5-2-5-5-2 5-2z" /></svg>),
  rotate: (c = "") => (<svg className={c} width="20" height="20" viewBox="0 0 24 24" {...P} aria-hidden="true"><path d="M20 11a8 8 0 1 1-3-6.3M20 4v5h-5" /></svg>),
  upload: (c = "") => (<svg className={c} width="18" height="18" viewBox="0 0 24 24" {...P} aria-hidden="true"><path d="M12 15V3M7 8l5-5 5 5M4 17v3h16v-3" /></svg>),
  lock: (c = "") => (<svg className={c} width="14" height="14" viewBox="0 0 24 24" {...P} aria-hidden="true"><rect x="5" y="11" width="14" height="10" rx="2" /><path d="M8 11V7a4 4 0 0 1 8 0v4" /></svg>),
  tree: (c = "") => (<svg className={c} width="18" height="18" viewBox="0 0 24 24" {...P} aria-hidden="true"><rect x="9" y="2" width="6" height="5" rx="1" /><rect x="2" y="17" width="6" height="5" rx="1" /><rect x="16" y="17" width="6" height="5" rx="1" /><path d="M12 7v5M5 17v-5h14v5" /></svg>),
  chart: (c = "") => (<svg className={c} width="18" height="18" viewBox="0 0 24 24" {...P} aria-hidden="true"><path d="M4 20h16M7 16v-5M12 16V6M17 16v-8" /></svg>),
  logo: (c = "") => (<svg className={c} width="18" height="18" viewBox="0 0 24 24" {...P} stroke="#fff" aria-hidden="true"><path d="M4 7V4h3M20 7V4h-3M4 17v3h3M20 17v3h-3M7 12h10" /></svg>),
};

export function Badge({ tone, children }: { tone: "orig" | "accent" | "ok" | "bad" | "plain"; children: ReactNode }) {
  const t = {
    orig: "bg-orig-soft text-orig",
    accent: "bg-accent-soft text-accent",
    ok: "bg-ok-soft text-ok",
    bad: "bg-bad-soft text-bad",
    plain: "bg-[#F1F3F6] text-ink",
  }[tone];
  return <span className={`inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-[11px] font-medium ${t}`}>{children}</span>;
}

export function Button({ variant = "primary", className = "", ...p }: React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "secondary" | "dark" | "ghost" | "danger" }) {
  const v = {
    primary: "bg-accent text-white hover:bg-accent-dark font-semibold",
    secondary: "bg-white border border-[#D5D9E0] text-ink hover:bg-[#F7F8FA]",
    dark: "bg-ink text-white hover:bg-ink-2 font-semibold",
    ghost: "text-ink hover:bg-[#EEF0F3]",
    danger: "bg-bad text-white hover:opacity-90 font-semibold",
  }[variant];
  return <button {...p} className={`inline-flex h-11 items-center justify-center gap-2 rounded-[10px] px-4 text-sm ${v} ${className}`} />;
}

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="flex flex-col gap-1.5 text-xs text-[#4A5263]">
      {label}
      {children}
    </label>
  );
}

export const inputCls = "h-[42px] rounded-lg border border-[#D5D9E0] bg-white px-2.5 text-sm text-ink outline-none focus:border-accent";
