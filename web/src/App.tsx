/**
 * 路由表：与 DESIGN.md「页面清单」一一对应。
 *
 * 旧 Streamlit 链接做一次重定向，收藏不失效：
 *   /overview → /trades?tab=analysis      /holdings → /trades?tab=positions
 *   /screener → /market?market=a&sub=stocks   ?page=board → 同上
 */
import { Navigate, Route, Routes, useSearchParams } from 'react-router-dom'
import MarketPage from '@/pages/MarketPage'
import WatchlistPage from '@/pages/WatchlistPage'
import TradesPage from '@/pages/TradesPage'
import ChartPage from '@/pages/ChartPage'
import FuturesDetailPage from '@/pages/FuturesDetailPage'
import MonitorPage from '@/pages/MonitorPage'
import SettingsPage from '@/pages/SettingsPage'

/** 把 ?page=xxx / ?view=code 这类旧参数翻译成新路径。 */
function LegacyRedirect() {
  const [params] = useSearchParams()
  const page = params.get('page')
  const view = params.get('view')
  if (view) return <Navigate to={`/chart?symbol=${view}`} replace />
  switch (page) {
    case 'overview':
      return <Navigate to="/trades?tab=analysis" replace />
    case 'portfolio':
      return <Navigate to="/trades?tab=positions" replace />
    case 'board':
      return <Navigate to="/market?market=a&sub=stocks" replace />
    case 'watchlist':
      return <Navigate to="/watchlist" replace />
    case 'settings':
      return <Navigate to="/settings" replace />
    case 'chart':
      return <Navigate to="/chart" replace />
    default:
      return <Navigate to="/market" replace />
  }
}

export default function App() {
  return (
    <Routes>
      <Route path="/" element={<Navigate to="/market" replace />} />
      <Route path="/market" element={<MarketPage />} />
      <Route path="/watchlist" element={<WatchlistPage />} />
      <Route path="/trades" element={<TradesPage />} />
      <Route path="/chart" element={<ChartPage />} />
      <Route path="/futures" element={<FuturesDetailPage />} />
      <Route path="/monitor" element={<MonitorPage />} />
      <Route path="/settings" element={<SettingsPage />} />
      {/* 旧路径兼容 */}
      <Route path="/overview" element={<Navigate to="/trades?tab=analysis" replace />} />
      <Route path="/holdings" element={<Navigate to="/trades?tab=positions" replace />} />
      <Route path="/screener" element={<Navigate to="/market?market=a&sub=stocks" replace />} />
      <Route path="*" element={<LegacyRedirect />} />
    </Routes>
  )
}
