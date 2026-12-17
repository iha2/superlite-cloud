/** Request header the middleware sets to carry the redirect target to app/auth-redirect (it overwrites any client value). */
export const AUTH_REDIRECT_HEADER = "x-auth-redirect-to";

/** Only same-origin relative paths: one leading "/", never "//" or "/\", no control chars. */
export function safeNext(value: string | null | undefined): string {
  if (!value || !value.startsWith("/") || value.startsWith("//") || value.startsWith("/\\")) {
    return "/runs";
  }
  // eslint-disable-next-line no-control-regex
  if (/[\\\u0000-\u001f\u007f]/.test(value)) return "/runs";
  return value;
}
