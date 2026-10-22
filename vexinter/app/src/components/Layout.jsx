import { NavLink, Outlet, useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { getToken, setToken } from '../api';
import { useTheme } from '../theme';

const I = {
  panel: ['M22 12h-4l-3 9L9 3l-3 9H2'],
  executions: ['M12 2 2 7l10 5 10-5-10-5z', 'M2 12l10 5 10-5', 'M2 17l10 5 10-5'],
  decisions: ['M22 12h-6l-2 3h-4l-2-3H2',
    'M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z'],
  agents: ['M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2',
    'M9 3a4 4 0 1 0 0 8 4 4 0 0 0 0-8z',
    'M22 21v-2a4 4 0 0 0-3-3.87', 'M16 3.13a4 4 0 0 1 0 7.75'],
  metrics: ['M3 3v18h18', 'M7 15v3', 'M12 10v8', 'M17 6v12'],
};
const Icon = ({ paths }) => <svg viewBox="0 0 24 24">
  {paths.map((d, i) => <path key={i} d={d} />)}</svg>;

export default function Layout() {
  const { t, i18n } = useTranslation();
  const { theme, setTheme } = useTheme();
  const nav = useNavigate();
  if (!getToken()) nav('/login');
  const items = [['/', 'panel'], ['/executions', 'executions'],
    ['/cases', 'decisions'], ['/agents', 'agents'], ['/metrics', 'metrics']];
  return <div className="app">
    <aside>
      <div className="logo"><img src="../src/assets/vexinter-logo.svg" alt="Logo" height="40" /></div>
      <nav>{items.map(([to, k]) =>
        <NavLink key={to} to={to} end={to === '/'}
          className={({ isActive }) => isActive ? 'on' : ''}>
          <Icon paths={I[k]} /><span>{t(`nav.${k}`)}</span>
        </NavLink>)}</nav>
      <div className="side-foot">
        <span className="live"><span className="dot" />{t('common.live')}</span>
        <div className="row">
          <button className={'tbtn' + (i18n.language === 'es' ? ' on' : '')}
            onClick={() => { i18n.changeLanguage('es');
              localStorage.setItem('vex_lang', 'es'); }}>ES</button>
          <button className={'tbtn' + (i18n.language === 'en' ? ' on' : '')}
            onClick={() => { i18n.changeLanguage('en');
              localStorage.setItem('vex_lang', 'en'); }}>EN</button>
          <button className="tbtn" title={t('common.theme')}
            onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>
            {theme === 'dark' ? '☾' : '☀'}</button>
          <button className="tbtn" title={t('common.logout')}
            onClick={() => { setToken(null); nav('/login'); }}>⏻</button>
        </div>
      </div>
    </aside>
    <main><Outlet /></main>
  </div>;
}