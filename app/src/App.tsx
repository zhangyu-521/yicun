import { Toaster } from 'sonner'
import { ChatApp } from '@/components/chat/ChatApp'
import { AuthProvider } from '@/store/AuthContext'

/** 整个 App 只有一个聊天屏：AuthProvider 保留账号能力，ChatApp 渲染唯一的聊天壳。 */
export default function App() {
  return (
    <AuthProvider>
      <ChatApp />
      <Toaster
        position="top-center"
        theme="light"
        richColors
        closeButton
        offset={16}
        mobileOffset={12}
        toastOptions={{ duration: 4200 }}
      />
    </AuthProvider>
  )
}
