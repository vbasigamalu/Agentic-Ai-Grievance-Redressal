"use client";

import Link from "next/link";
import React, { useState } from "react";

export function TraceLinks({
  referenceNumber,
  langfuseTraceUrl,
  langfuseTraceId,
  align = "left",
}: {
  referenceNumber: string;
  langfuseTraceUrl?: string | null;
  langfuseTraceId?: string | null;
  align?: "left" | "center" | "right";
}) {
  const [copied, setCopied] = useState(false);
  const publicPath = `/trace/${encodeURIComponent(referenceNumber)}`;

  const handleCopy = async () => {
    try {
      const fullUrl =
        typeof window !== "undefined"
          ? `${window.location.origin}${publicPath}`
          : publicPath;
      await navigator.clipboard.writeText(fullUrl);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      // Ignore clipboard permission restrictions
    }
  };

  const justifyClass =
    align === "center"
      ? "justify-center"
      : align === "right"
      ? "justify-end"
      : "justify-start";

  return (
    <div className={`flex flex-wrap items-center gap-2 mt-2 ${justifyClass}`}>
      <Link
        href={publicPath}
        target="_blank"
        rel="noopener noreferrer"
        className="text-xs font-medium text-blue-700 bg-blue-50 hover:bg-blue-100 border border-blue-200 px-2.5 py-1 rounded-md transition"
      >
        View Public AI Trace (No Login) ↗
      </Link>
      <button
        type="button"
        onClick={handleCopy}
        className="text-xs font-medium text-slate-700 bg-slate-100 hover:bg-slate-200 border border-slate-200 px-2.5 py-1 rounded-md transition"
      >
        {copied ? "Copied Jury Link ✓" : "Copy Jury Link"}
      </button>
      {langfuseTraceUrl && (
        <a
          href={langfuseTraceUrl}
          target="_blank"
          rel="noopener noreferrer"
          className="text-xs text-slate-500 hover:text-slate-700 underline"
          title={
            langfuseTraceId
              ? `Owner Langfuse Project Console (${langfuseTraceId}) — may require project access; use Copy Jury Link for external viewers`
              : "Owner Langfuse Project Console"
          }
        >
          Owner Langfuse Console ↗
        </a>
      )}
    </div>
  );
}
