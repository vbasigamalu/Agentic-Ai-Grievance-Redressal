import { NextRequest, NextResponse } from "next/server";
import nodemailer from "nodemailer";

interface NotifyPayload {
  to?: string;
  subject?: string;
  body?: string;
  html?: string;
  event_type?: string;
  reference_number?: string;
  is_simulated?: boolean;
  is_identity_hiding?: boolean;
  citizen_self_receipt?: boolean;
  extra?: Record<string, unknown>;
}

function escapeHtml(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function buildProfessionalHtmlEmail({
  subject,
  body,
  referenceNumber,
}: {
  subject: string;
  body: string;
  referenceNumber?: string;
}): string {
  const blocks = body
    .split(/\n{2,}/)
    .map((b) => b.trim())
    .filter(Boolean);

  const renderedBlocks = blocks
    .map((block) => {
      const lines = block.split("\n").map((l) => l.trim()).filter(Boolean);
      const isKeyValueList =
        lines.length >= 2 &&
        lines.every((l) => /^[A-Za-z0-9 /()_-]{2,40}:\s+.+$/.test(l));

      if (isKeyValueList) {
        const rows = lines
          .map((line) => {
            const idx = line.indexOf(":");
            const label = escapeHtml(line.slice(0, idx).trim());
            const val = escapeHtml(line.slice(idx + 1).trim());
            return `
              <tr>
                <td style="padding:8px 12px;border-bottom:1px solid #e2e8f0;color:#475569;font-size:13px;font-weight:600;width:38%;vertical-align:top;">${label}</td>
                <td style="padding:8px 12px;border-bottom:1px solid #e2e8f0;color:#0f172a;font-size:13px;vertical-align:top;">${val}</td>
              </tr>`;
          })
          .join("");
        return `
          <table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="margin:16px 0;border:1px solid #e2e8f0;border-radius:8px;border-collapse:separate;background:#f8fafc;">
            ${rows}
          </table>`;
      }

      return `<p style="margin:0 0 14px 0;color:#1e293b;font-size:14px;line-height:1.6;">${lines
        .map(escapeHtml)
        .join("<br />")}</p>`;
    })
    .join("");

  const refBadge = referenceNumber
    ? `<span style="display:inline-block;background:#eff6ff;color:#1d4ed8;border:1px solid #bfdbfe;border-radius:999px;padding:4px 10px;font-size:12px;font-weight:600;">Ref: ${escapeHtml(referenceNumber)}</span>`
    : "";

  return `<!DOCTYPE html>
<html lang="en">
  <body style="margin:0;padding:24px 12px;background:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;">
    <table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="max-width:600px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;overflow:hidden;">
      <tr>
        <td style="background:#1e3a8a;padding:18px 24px;color:#ffffff;">
          <div style="font-size:16px;font-weight:700;letter-spacing:0.2px;">Civic Grievance Redressal Portal</div>
          <div style="font-size:12px;color:#dbeafe;margin-top:2px;">Official Citizen Service Notification</div>
        </td>
      </tr>
      <tr>
        <td style="padding:24px;">
          <div style="margin-bottom:14px;">${refBadge}</div>
          <h2 style="margin:0 0 16px 0;font-size:17px;color:#0f172a;font-weight:700;">${escapeHtml(subject)}</h2>
          ${renderedBlocks}
        </td>
      </tr>
      <tr>
        <td style="background:#f8fafc;border-top:1px solid #e2e8f0;padding:14px 24px;color:#64748b;font-size:12px;line-height:1.5;">
          This is an automated notification from the Civic Grievance Redressal Desk. Please do not share sensitive personal credentials via email.
        </td>
      </tr>
    </table>
  </body>
</html>`;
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

  // Safety & privacy guard: never email redacted or .invalid demo addresses,
  // and block unredacted third-party webhooks on identity_hiding unless it's a private citizen self-receipt.
  const isSimulatedOnly =
    !enableRealEmail ||
    Boolean(payload.is_simulated) ||
    (Boolean(payload.is_identity_hiding) && !Boolean(payload.citizen_self_receipt)) ||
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

  const rawFrom = process.env.SMTP_FROM?.trim() || user;
  const from = rawFrom.includes("<")
    ? rawFrom
    : `"Civic Grievance Redressal Portal" <${rawFrom}>`;

  try {
    const transporter = nodemailer.createTransport({
      host,
      port,
      secure: port === 465,
      auth: { user, pass },
    });

    const html =
      payload.html?.trim() ||
      buildProfessionalHtmlEmail({
        subject,
        body,
        referenceNumber: payload.reference_number,
      });

    const info = await transporter.sendMail({
      from,
      to,
      subject,
      text: body,
      html,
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
