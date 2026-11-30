import { NextRequest, NextResponse } from "next/server";
import nodemailer from "nodemailer";

interface NotifyPayload {
  to?: string;
  subject?: string;
  body?: string;
  reference_number?: string;
  is_simulated?: boolean;
  is_identity_hiding?: boolean;
}

const REDACTED_TARGETS = new Set([
  "",
  "[REDACTED_IDENTITY_HIDING_POLICY]",
  "[PROTECTED_CHANNEL]",
  "[REDACTED]",
]);

export async function POST(req: NextRequest) {
  let payload: NotifyPayload;
  try {
    payload = (await req.json()) as NotifyPayload;
  } catch {
    return NextResponse.json(
      { ok: false, error: "Invalid JSON payload" },
      { status: 400 }
    );
  }

  const to = (payload.to ?? "").trim();
  const subject =
    payload.subject?.trim() ||
    `[${payload.reference_number ?? "GRIEVANCE"}] Status Update`;
  const body = payload.body?.trim() || "Your grievance status has been updated.";

  const enableRealEmail =
    (process.env.ENABLE_REAL_EMAIL ?? "false").toLowerCase() === "true";

  // Safety & privacy guard: never email redacted or .invalid demo addresses
  const isSimulatedOnly =
    !enableRealEmail ||
    Boolean(payload.is_simulated) ||
    Boolean(payload.is_identity_hiding) ||
    REDACTED_TARGETS.has(to) ||
    !to.includes("@") ||
    to.endsWith(".invalid");

  if (isSimulatedOnly) {
    return NextResponse.json({
      ok: true,
      simulated: true,
      reason: enableRealEmail
        ? "Recipient is simulated/redacted or invalid for real SMTP delivery."
        : "ENABLE_REAL_EMAIL is false (safe demo simulation mode).",
      reference_number: payload.reference_number ?? null,
      to_masked: REDACTED_TARGETS.has(to) ? to : to ? "***" : null,
      subject,
    });
  }

  const host = process.env.SMTP_HOST;
  const port = Number(process.env.SMTP_PORT ?? "587");
  const user = process.env.SMTP_USER?.trim();
  const pass = process.env.SMTP_PASS?.replace(/\s+/g, "");
  const from = process.env.SMTP_FROM ?? user;

  if (!host || !user || !pass) {
    return NextResponse.json(
      {
        ok: false,
        simulated: true,
        error: "SMTP_HOST / SMTP_USER / SMTP_PASS not configured",
      },
      { status: 500 }
    );
  }

  try {
    const transporter = nodemailer.createTransport({
      host,
      port,
      secure: port === 465,
      auth: { user, pass },
    });

    const info = await transporter.sendMail({
      from,
      to,
      subject,
      text: body,
    });

    return NextResponse.json({
      ok: true,
      simulated: false,
      messageId: info.messageId,
      reference_number: payload.reference_number ?? null,
    });
  } catch (err) {
    return NextResponse.json(
      {
        ok: false,
        simulated: false,
        error: err instanceof Error ? err.message : "SMTP send failed",
      },
      { status: 500 }
    );
  }
}
