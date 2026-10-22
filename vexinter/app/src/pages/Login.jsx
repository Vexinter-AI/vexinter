import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { setToken } from '../api';

export default function Login() {
  const { t } = useTranslation();
  const [tok, setTok] = useState('');
  const [err, setErr] = useState(false);
  const [busy, setBusy] = useState(false);
  const nav = useNavigate();
  async function submit(e) {
    e.preventDefault(); setBusy(true); setErr(false);
    const r = await fetch('/v1/metrics', { headers: { 'X-Vex-Admin': tok } });
    setBusy(false);
    if (r.ok) { setToken(tok); nav('/'); } else setErr(true);
  }
  return <div className="login-wrap"><form className="glass login-card" onSubmit={submit}>
    <div><img src="../src/assets/vexinter-logo.svg" alt="Logo" height="40" /></div>
    <p className="muted" style={{ marginBottom: 20 }}>{t('common.consoleSub')}</p>
    <input type="password" autoFocus placeholder={t('common.tokenPh')}
      value={tok} onChange={e => setTok(e.target.value)} />
    <button className="btn btn-primary" style={{ width: '100%', marginTop: 18 }}
      disabled={busy || !tok}>{t('common.enter')}</button>
    {err && <div className="err">{t('common.badToken')}</div>}
  </form></div>;
}