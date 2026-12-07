// Server version, fetched once from the public /health endpoint so the
// console never hardcodes a release number. Cached as a promise: every
// caller shares the same request.
let cached = null;

export function getVersion() {
  if (!cached) {
    cached = fetch("/health", { credentials: "same-origin" })
      .then((r) => r.json())
      .then((d) => {
        const v = d && d.version;
        if (!v || v === "dev") return "dev";
        return v.startsWith("v") ? v : `v${v}`;
      })
      .catch(() => "dev");
  }
  return cached;
}
