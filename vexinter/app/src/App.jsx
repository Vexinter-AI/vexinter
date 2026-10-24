import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom';
import { ThemeProvider } from './theme';
import Layout from './components/Layout';
import Login from './pages/Login';
import Dashboard from './pages/Dashboard';
import Executions from './pages/Executions';
import TaskDetail from './pages/TaskDetail';
import Cases from './pages/Cases';
import Agents from './pages/Agents';
import Metrics from './pages/Metrics';
import { getToken } from './api';

const Guard = ({ children }) => getToken() ? children
  : <Navigate to="/login" replace />;

export default function App() {
  return <ThemeProvider><BrowserRouter basename={import.meta.env.BASE_URL.replace(/\/$/, '')}>
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route element={<Layout />}>
        <Route path="/" element={<Guard><Dashboard /></Guard>} />
        <Route path="/executions" element={<Guard><Executions /></Guard>} />
        <Route path="/tasks/:id" element={<Guard><TaskDetail /></Guard>} />
        <Route path="/cases" element={<Guard><Cases /></Guard>} />
        <Route path="/agents" element={<Guard><Agents /></Guard>} />
        <Route path="/metrics" element={<Guard><Metrics /></Guard>} />
      </Route>
    </Routes>
  </BrowserRouter></ThemeProvider>;
}