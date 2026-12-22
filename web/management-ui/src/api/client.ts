const API_ROOT = "/manage/api/";

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

let unauthorizedHandler: ((reason?: string) => void) | null = null;

export function setUnauthorizedHandler(fn: ((reason?: string) => void) | null) {
  unauthorizedHandler = fn;
}

export async function apiRequest<T = any>(
  path: string,
  body?: unknown,
  options: { silentAuth?: boolean } = {},
): Promise<T> {
  const init: RequestInit = { credentials: "same-origin" };
  if (body !== undefined) {
    init.method = "POST";
    init.headers = {
      "Content-Type": "application/json",
      "X-Requested-With": "fetch",
    };
    init.body = JSON.stringify(body);
  }
  const response = await fetch(API_ROOT + path, init);
  let data: any = {};
  try {
    data = await response.json();
  } catch {
    data = {};
  }
  if (!response.ok) {
    if (response.status === 401 && !options.silentAuth && unauthorizedHandler) {
      unauthorizedHandler("登录已过期，请重新登录。");
    }
    const detail =
      data && typeof data === "object" && typeof data.detail === "string"
        ? data.detail
        : "请求失败";
    throw new ApiError(detail, response.status);
  }
  return data as T;
}

export async function copyText(text: string): Promise<void> {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const area = document.createElement("textarea");
  area.value = text;
  area.readOnly = true;
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.append(area);
  area.select();
  const ok = document.execCommand("copy");
  area.remove();
  if (!ok) {
    throw new Error("浏览器未允许自动复制，请手动复制。");
  }
}

export function formatDateTime(value?: string | number | null): string {
  if (value === null || value === undefined || value === "") return "—";
  const date =
    typeof value === "number"
      ? new Date(value > 1e12 ? value : value * 1000)
      : new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString("zh-CN", {
    timeZone: "Asia/Shanghai",
    hour12: false,
  });
}

export function shortUuid(value?: string | null): string {
  const text = String(value || "");
  if (!text) return "—";
  if (text.length <= 16) return text;
  return `${text.slice(0, 8)}…${text.slice(-4)}`;
}

export function safeImageUrl(url?: string | null): string | null {
  if (typeof url !== "string") return null;
  if (
    url.startsWith("http://") ||
    url.startsWith("https://") ||
    (url.startsWith("/") && !url.startsWith("//"))
  ) {
    return url;
  }
  return null;
}

export function splitList(value?: string | null): string[] {
  return String(value || "")
    .split(/[,，\s]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

export function formatNumber(value?: number | null): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return String(value).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}
