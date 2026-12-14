export function formatDate(value: string | null | undefined): string {
  if (!value) {
    return "—";
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  return date.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatDay(value: string | null | undefined): string {
  if (!value) {
    return "—";
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  return date.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

export function timeAgo(value: string | null | undefined): string {
  if (!value) {
    return "never";
  }
  const then = new Date(value).getTime();
  if (Number.isNaN(then)) {
    return "unknown";
  }
  const seconds = Math.max(0, Math.floor((Date.now() - then) / 1000));
  if (seconds < 10) return "just now";
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days}d ago`;
  const months = Math.floor(days / 30);
  if (months < 12) return `${months}mo ago`;
  return `${Math.floor(months / 12)}y ago`;
}

export function formatNumber(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return "—";
  }
  return value.toLocaleString(undefined, {
    maximumFractionDigits: digits,
    minimumFractionDigits: digits,
  });
}

export function formatPercent(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return "—";
  }
  return `${(value * 100).toFixed(digits)}%`;
}

export function formatCurrency(value: number | null | undefined, digits = 4): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return "—";
  }
  return new Intl.NumberFormat(undefined, {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: value > 0 && value < 0.01 ? 4 : 2,
    maximumFractionDigits: Math.max(digits, value > 0 && value < 0.01 ? 4 : 2),
  }).format(value);
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) {
    return "—";
  }
  if (ms < 1000) {
    return `${ms} ms`;
  }
  return `${(ms / 1000).toFixed(1)} s`;
}

export function titleCase(value: string | null | undefined): string {
  if (!value) {
    return "—";
  }
  return value
    .replace(/[_-]+/g, " ")
    .replace(/\b\w/g, (letter) => letter.toUpperCase());
}

export function scoreTone(score: number | null | undefined): "good" | "warn" | "bad" | "muted" {
  if (score === null || score === undefined) return "muted";
  if (score >= 85) return "good";
  if (score >= 65) return "warn";
  return "bad";
}

export function statusTone(status: string | null | undefined): string {
  switch (status) {
    case "up":
    case "pass":
    case "completed":
    case "active":
    case "healthy":
    case "success":
    case "done":
      return "good";
    case "degraded":
    case "warn":
    case "acknowledged":
    case "never_seen":
      return "warn";
    case "down":
    case "fail":
    case "failed":
    case "error":
    case "timeout":
    case "critical":
    case "high":
    case "open":
    case "stale":
      return "bad";
    case "paused":
    case "skipped":
    case "disabled":
    case "revoked":
    case "dismissed":
      return "muted";
    default:
      return "info";
  }
}

export function severityTone(severity: string | null | undefined): string {
  return statusTone(severity);
}

export function shortId(id: string): string {
  return id.slice(0, 8);
}

export function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

export function hostFromUrl(url: string): string {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
}
