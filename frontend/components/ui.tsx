/** Reusable UI primitives – no external component lib needed */

import React from "react";

// ── Badge ─────────────────────────────────────────────────────────────
const badgeColors: Record<string, string> = {
  green: "bg-green-100 text-green-800",
  red: "bg-red-100 text-red-800",
  yellow: "bg-yellow-100 text-yellow-800",
  blue: "bg-blue-100 text-blue-800",
  orange: "bg-orange-100 text-orange-800",
  purple: "bg-purple-100 text-purple-800",
  gray: "bg-gray-100 text-gray-700",
};

export function Badge({
  color = "gray",
  children,
}: {
  color?: keyof typeof badgeColors;
  children: React.ReactNode;
}) {
  return (
    <span
      className={`inline-flex items-center px-2 py-0.5 rounded text-xs font-semibold ${
        badgeColors[color] ?? badgeColors.gray
      }`}
    >
      {children}
    </span>
  );
}

// ── Status → badge colour mapping ─────────────────────────────────────
export function statusColor(status: string): keyof typeof badgeColors {
  const s = status.toLowerCase();
  if (s.includes("resolved") || s.includes("closed")) return "green";
  if (s.includes("disputed")) return "red";
  if (s.includes("progress")) return "blue";
  if (s.includes("pending")) return "yellow";
  if (s.includes("submitted")) return "purple";
  return "gray";
}

export function urgencyColor(u: string): keyof typeof badgeColors {
  if (u === "CRITICAL") return "red";
  if (u === "HIGH") return "orange";
  if (u === "MEDIUM") return "yellow";
  return "gray";
}

export function sentimentColor(s: string): keyof typeof badgeColors {
  if (!s) return "gray";
  const l = s.toLowerCase();
  if (l.includes("positiv")) return "green";
  if (l.includes("negativ") || l.includes("angry")) return "red";
  return "yellow";
}

// ── Card ─────────────────────────────────────────────────────────────
export function Card({
  children,
  className = "",
}: {
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <div
      className={`bg-white rounded-xl shadow-sm border border-slate-200 p-4 ${className}`}
    >
      {children}
    </div>
  );
}

// ── Spinner ───────────────────────────────────────────────────────────
export function Spinner({ size = 5 }: { size?: number }) {
  return (
    <div
      className={`w-${size} h-${size} border-2 border-blue-500 border-t-transparent rounded-full animate-spin inline-block`}
    />
  );
}

// ── Section Header ────────────────────────────────────────────────────
export function SectionHeader({
  title,
  subtitle,
  action,
}: {
  title: string;
  subtitle?: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="flex items-center justify-between mb-4">
      <div>
        <h2 className="text-lg font-semibold text-slate-900">{title}</h2>
        {subtitle && <p className="text-sm text-slate-500 mt-0.5">{subtitle}</p>}
      </div>
      {action && <div>{action}</div>}
    </div>
  );
}

// ── Tooltip ───────────────────────────────────────────────────────────
export function Tooltip({
  text,
  children,
}: {
  text: string;
  children: React.ReactNode;
}) {
  return (
    <span className="relative group cursor-help">
      {children}
      <span className="absolute left-1/2 -translate-x-1/2 bottom-full mb-1 hidden group-hover:block z-50 bg-slate-800 text-white text-xs rounded px-2 py-1 whitespace-nowrap shadow-lg">
        {text}
      </span>
    </span>
  );
}

// ── Empty State ───────────────────────────────────────────────────────
export function EmptyState({ message }: { message: string }) {
  return (
    <div className="flex flex-col items-center justify-center py-12 text-slate-400">
      <svg
        className="w-12 h-12 mb-3"
        fill="none"
        viewBox="0 0 24 24"
        stroke="currentColor"
      >
        <path
          strokeLinecap="round"
          strokeLinejoin="round"
          strokeWidth={1.5}
          d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2"
        />
      </svg>
      <p className="text-sm">{message}</p>
    </div>
  );
}

// ── Alert Banner ──────────────────────────────────────────────────────
export function AlertBanner({
  type,
  message,
  onClose,
}: {
  type: "error" | "success" | "info";
  message: string;
  onClose?: () => void;
}) {
  const colors = {
    error: "bg-red-50 border-red-200 text-red-800",
    success: "bg-green-50 border-green-200 text-green-800",
    info: "bg-blue-50 border-blue-200 text-blue-800",
  };
  return (
    <div
      className={`flex items-start justify-between border rounded-lg p-3 text-sm ${colors[type]}`}
    >
      <span>{message}</span>
      {onClose && (
        <button onClick={onClose} className="ml-3 opacity-60 hover:opacity-100">
          ✕
        </button>
      )}
    </div>
  );
}

// ── Policy Decision display ───────────────────────────────────────────
export function PolicyDecisionCard({
  action,
  reason,
  confidence,
}: {
  action: string;
  reason: string;
  confidence: number;
}) {
  const isHold = action?.toUpperCase().includes("HOLD");
  const isAllow = action?.toUpperCase().includes("ALLOW");
  const colorClass = isHold
    ? "border-yellow-300 bg-yellow-50"
    : isAllow
    ? "border-green-300 bg-green-50"
    : "border-slate-200 bg-slate-50";

  return (
    <div className={`rounded-lg border p-3 text-sm ${colorClass}`}>
      <div className="flex items-center gap-2 mb-1">
        <span className="font-semibold text-slate-700">Policy Gate:</span>
        <Badge color={isHold ? "yellow" : isAllow ? "green" : "gray"}>
          {action}
        </Badge>
        <span className="ml-auto text-slate-500 text-xs">
          Confidence: {(confidence * 100).toFixed(0)}%
        </span>
      </div>
      <p className="text-slate-600">{reason}</p>
    </div>
  );
}
