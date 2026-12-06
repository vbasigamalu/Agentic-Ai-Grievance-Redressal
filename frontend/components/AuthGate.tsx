"use client";

import Link from "next/link";
import React, { useCallback, useEffect, useState } from "react";
import {
  fetchCurrentUser,
  getAuthToken,
  loginUser,
  registerCitizen,
  setAuthToken,
  type AuthUser,
} from "@/lib/api";
import { AlertBanner, Spinner } from "@/components/ui";

function parseApiError(err: unknown): string {
  const raw = err instanceof Error ? err.message : String(err);
  const detailMatch = raw.match(/"detail"\s*:\s*"([^"]+)"/);
  if (detailMatch) return detailMatch[1];
  return raw;
}

export function AuthGate({
  requiredRole,
  portalTitle,
  portalSubtitle,
  children,
}: {
  requiredRole: "citizen" | "officer";
  portalTitle: string;
  portalSubtitle: string;
  children: (ctx: { user: AuthUser; logout: () => void }) => React.ReactNode;
}) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [checking, setChecking] = useState(true);
  const [mode, setMode] = useState<"login" | "register">("login");

  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const logout = useCallback(() => {
    setAuthToken(null);
    setUser(null);
    setError(null);
  }, []);

  useEffect(() => {
    let active = true;
    const verifySession = async () => {
      const token = getAuthToken();
      if (!token) {
        if (active) setChecking(false);
        return;
      }
      try {
        const me = await fetchCurrentUser();
        if (active) setUser(me);
      } catch {
        setAuthToken(null);
        if (active) setUser(null);
      } finally {
        if (active) setChecking(false);
      }
    };
    void verifySession();

    const onExpired = () => {
      if (active) {
        setUser(null);
        setError("Your session expired. Please sign in again.");
      }
    };
    window.addEventListener("civic-auth-expired", onExpired);
    return () => {
      active = false;
      window.removeEventListener("civic-auth-expired", onExpired);
    };
  }, []);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const res =
        mode === "register" && requiredRole === "citizen"
          ? await registerCitizen(name.trim(), email.trim(), password)
          : await loginUser(email.trim(), password);

      if (requiredRole === "officer" && res.user.role !== "officer") {
        setAuthToken(null);
        setError("Access denied: This portal requires an Officer account.");
        return;
      }

      setAuthToken(res.access_token);
      setUser(res.user);
      setPassword("");
    } catch (err) {
      setError(parseApiError(err));
    } finally {
      setSubmitting(false);
    }
  };

  if (checking) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-slate-50">
        <div className="flex items-center gap-3 text-slate-600 text-sm">
          <Spinner size={5} />
          <span>Verifying session…</span>
        </div>
      </div>
    );
  }

  if (user && requiredRole === "officer" && user.role !== "officer") {
    return (
      <div className="min-h-screen flex items-center justify-center bg-slate-900 p-4">
        <div className="max-w-md w-full bg-white rounded-2xl shadow-xl p-6 space-y-4">
          <h1 className="text-lg font-bold text-slate-900">{portalTitle}</h1>
          <AlertBanner
            type="error"
            message={`Signed in as ${user.email} (${user.role}). Officer privileges are required to open the Officer & Supervisor Workbench.`}
          />
          <div className="flex gap-2">
            <button
              type="button"
              onClick={logout}
              className="flex-1 py-2.5 bg-slate-900 text-white rounded-xl text-sm font-semibold hover:bg-slate-800 transition"
            >
              Sign out & switch account
            </button>
            <Link
              href="/"
              className="px-4 py-2.5 border border-slate-300 rounded-xl text-sm font-medium text-slate-700 hover:bg-slate-50 transition"
            >
              Citizen Portal
            </Link>
          </div>
        </div>
      </div>
    );
  }

  if (!user) {
    const isOfficerPortal = requiredRole === "officer";
    return (
      <div
        className={`min-h-screen flex items-center justify-center p-4 ${
          isOfficerPortal
            ? "bg-gradient-to-br from-slate-900 via-slate-800 to-slate-900"
            : "bg-gradient-to-br from-blue-50 to-slate-100"
        }`}
      >
        <div className="max-w-md w-full bg-white rounded-2xl shadow-xl border border-slate-200 p-6 space-y-5">
          <div className="text-center space-y-1">
            <div className="text-3xl">{isOfficerPortal ? "⚖️" : "🏛️"}</div>
            <h1 className="text-xl font-bold text-slate-900">{portalTitle}</h1>
            <p className="text-xs text-slate-500">{portalSubtitle}</p>
          </div>

          {!isOfficerPortal && (
            <div className="grid grid-cols-2 bg-slate-100 rounded-xl p-1 text-sm font-medium">
              <button
                type="button"
                onClick={() => {
                  setMode("login");
                  setError(null);
                }}
                className={`py-1.5 rounded-lg transition ${
                  mode === "login"
                    ? "bg-white text-blue-700 shadow-sm"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                Sign In
              </button>
              <button
                type="button"
                onClick={() => {
                  setMode("register");
                  setError(null);
                }}
                className={`py-1.5 rounded-lg transition ${
                  mode === "register"
                    ? "bg-white text-blue-700 shadow-sm"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                Create Account
              </button>
            </div>
          )}

          {error && (
            <AlertBanner
              type="error"
              message={error}
              onClose={() => setError(null)}
            />
          )}

          <form onSubmit={handleSubmit} className="space-y-3.5">
            {mode === "register" && !isOfficerPortal && (
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">
                  Full Name
                </label>
                <input
                  type="text"
                  required
                  minLength={2}
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="Enter your full name"
                  className="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-400"
                />
              </div>
            )}

            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">
                Email Address
              </label>
              <input
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder={
                  isOfficerPortal ? "officer@civic.gov.in" : "you@example.com"
                }
                className="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-400"
              />
            </div>

            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">
                Password
              </label>
              <input
                type="password"
                required
                minLength={6}
                maxLength={72}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Minimum 6 characters"
                className="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-400"
              />
            </div>

            <button
              type="submit"
              disabled={submitting}
              className={`w-full py-2.5 rounded-xl text-sm font-semibold text-white transition flex items-center justify-center gap-2 disabled:opacity-60 ${
                isOfficerPortal
                  ? "bg-slate-900 hover:bg-slate-800"
                  : "bg-blue-600 hover:bg-blue-700"
              }`}
            >
              {submitting ? (
                <Spinner size={4} />
              ) : mode === "register" && !isOfficerPortal ? (
                "Create Citizen Account"
              ) : isOfficerPortal ? (
                "Sign In as Officer"
              ) : (
                "Sign In"
              )}
            </button>
          </form>

          {/* Demo account quick-fill */}
          <div className="bg-slate-50 border border-slate-200 rounded-xl p-3 text-xs text-slate-600 space-y-1.5">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-slate-700">
                Demo {isOfficerPortal ? "Officer" : "Citizen"} Account
              </span>
              <button
                type="button"
                onClick={() => {
                  setMode("login");
                  setEmail(
                    isOfficerPortal
                      ? "officer@civic.gov.in"
                      : "citizen@civic.gov.in"
                  );
                  setPassword(
                    isOfficerPortal ? "Officer@123" : "Citizen@123"
                  );
                  setError(null);
                }}
                className="text-blue-600 font-medium hover:underline"
              >
                Auto-fill
              </button>
            </div>
            <p className="font-mono text-[11px] text-slate-500">
              {isOfficerPortal
                ? "officer@civic.gov.in / Officer@123"
                : "citizen@civic.gov.in / Citizen@123"}
            </p>
          </div>

          <div className="text-center text-xs text-slate-500 pt-1 border-t border-slate-100">
            {isOfficerPortal ? (
              <Link href="/" className="text-blue-600 hover:underline">
                ← Switch to Citizen Portal
              </Link>
            ) : (
              <Link href="/officer" className="text-slate-600 hover:underline">
                Officer Workbench Login →
              </Link>
            )}
          </div>
        </div>
      </div>
    );
  }

  return <>{children({ user, logout })}</>;
}
