import { Navigate, Route, Routes } from 'react-router'
import { Toaster } from 'sonner'
import { AppShell } from '@/components/AppShell'
import AddressesPage from '@/pages/AddressesPage'
import GoalsPage from '@/pages/GoalsPage'
import ReviewPage from '@/pages/ReviewPage'
import TodayPage from '@/pages/TodayPage'
import { AddressProvider } from '@/store/AddressContext'
import { AppProvider } from '@/store/AppContext'
import { AuthProvider } from '@/store/AuthContext'

export default function App() {
  return (
    <AuthProvider>
      <AppProvider>
        <AddressProvider>
          <Routes>
            <Route element={<AppShell />}>
              <Route path="/" element={<TodayPage />} />
              <Route path="/goals" element={<GoalsPage />} />
              <Route path="/review" element={<ReviewPage />} />
              <Route path="/addresses" element={<AddressesPage />} />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Route>
          </Routes>
          <Toaster position="top-center" richColors closeButton />
        </AddressProvider>
      </AppProvider>
    </AuthProvider>
  )
}
