const KEY = 'vex_token';
export const getToken = () => localStorage.getItem(KEY);
export const setToken = t => t ? localStorage.setItem(KEY, t)
                                : localStorage.removeItem(KEY);

export async function api(path, { method = 'GET', body, query } = {}) {
  const url = query ? path + '?' + new URLSearchParams(query) : path;
  const r = await fetch(url, {
    method,
    headers: { 'X-Vex-Admin': getToken() || '', 'Content-Type': 'application/json' },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (r.status === 403) { setToken(null);
    throw Object.assign(new Error('unauthorized'), { auth: true }); }
  if (!r.ok) {
    let d = {}; try { d = await r.json(); } catch { /* sin cuerpo */ }
    throw Object.assign(new Error(d.detail || `HTTP ${r.status}`),
                        { status: r.status, detail: d });
  }
  return r.status === 204 ? null : r.json();
}