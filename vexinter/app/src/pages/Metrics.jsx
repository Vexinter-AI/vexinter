import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { api } from '../api';
import { Page, KPI, Spinner, Donut, Bars, STATE_COLOR } from '../components/ui';

export default function Metrics() {
  const { t } = useTranslation();
  const [m, setM] = useState(null);
  const nav = useNavigate();
  useEffect(() => { api('/v1/metrics').then(setM)
    .catch(e => e.auth && nav('/login')); }, []);
  if (!m) return <Spinner />;
  const donut = Object.entries(m.estados_finales || {})
    .map(([k, v]) => ({ name: t(`state.${k}`), value: v,
      color: STATE_COLOR[k] || '#64748b' }));
  const rej = { ...(m.rechazos_de_mensaje_por_motivo || {}),
    ...(m.invocaciones_rechazadas_por_motivo || {}) };
  const bars = Object.entries(rej).map(([name, value]) => ({ name, value }));
  return <Page>
    <h1>{t('metrics.title')}</h1>
    <p className="muted">{t('metrics.subtitle')}</p>
    <div className="cards">
      <KPI value={m.ejecuciones} label={t('kpi.executions')} accent="acc-grad" />
      <KPI value={m.falsos_exitos_detectados} label={t('kpi.falseSuccess')} accent="acc-red" />
      <KPI value={m.discrepancias} label={t('kpi.discrepancies')} />
      <KPI value={m.reintentos_o_compensaciones} label={t('kpi.retriesComp')} />
      <KPI value={m.decisiones_humanas_solicitadas} label={t('kpi.humanDecisions')} />
      <KPI value={m.errores_de_autenticacion || 0} label={t('kpi.authErrors')} />
      <KPI value={m.fallos_de_integridad || 0} label={t('kpi.integrityFails')} accent="acc-red" />
    </div>
    <div className="grid2">
      <div className="glass panel"><b>{t('metrics.finalStates')}</b>
        {donut.length ? <Donut data={donut} />
          : <p className="muted">{t('common.nodata')}</p>}</div>
      <div className="glass panel"><b>{t('metrics.rejectsByReason')}</b>
        {bars.length ? <Bars data={bars} />
          : <p className="muted">{t('common.nodata')}</p>}</div>
    </div>
  </Page>;
}