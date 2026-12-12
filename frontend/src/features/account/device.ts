/** A short, human description of a session's client from its User-Agent (display only). */
export function describeDevice(userAgent: string | null | undefined): string {
  if (!userAgent) return "Unknown device";
  const ua = userAgent;
  if (/^(curl|python-requests|python-httpx|k6|Go-http-client|okhttp|PostmanRuntime)/i.test(ua)) {
    return `API client · ${ua.split(/[/ ]/)[0]}`;
  }
  const browser =
    /Edg\//.test(ua) ? "Edge" :
    /OPR\/|Opera/.test(ua) ? "Opera" :
    /Firefox\//.test(ua) ? "Firefox" :
    /Chrome\//.test(ua) ? "Chrome" :
    /Safari\//.test(ua) ? "Safari" :
    "Browser";
  const os =
    /iPhone|iPad|iPod/.test(ua) ? "iOS" :
    /Android/.test(ua) ? "Android" :
    /Mac OS X|Macintosh/.test(ua) ? "macOS" :
    /Windows/.test(ua) ? "Windows" :
    /CrOS/.test(ua) ? "ChromeOS" :
    /Linux/.test(ua) ? "Linux" :
    null;
  return os ? `${browser} on ${os}` : browser;
}

export interface PasswordForm {
  current: string;
  next: string;
  confirm: string;
}

/** Same rules as the API (12–72 characters), checked before the request. */
export function passwordErrors(form: PasswordForm): Partial<Record<keyof PasswordForm, string>> {
  const errors: Partial<Record<keyof PasswordForm, string>> = {};
  if (!form.current) errors.current = "Enter your current password.";
  if (form.next.length < 12) errors.next = "Use at least 12 characters.";
  else if (form.next.length > 72) errors.next = "Use at most 72 characters.";
  else if (form.next === form.current) errors.next = "Choose a password different from the current one.";
  if (form.confirm !== form.next) errors.confirm = "The passwords do not match.";
  return errors;
}
