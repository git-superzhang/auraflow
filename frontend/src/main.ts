import { createPinia } from 'pinia'
import { createApp } from 'vue'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'

import App from './App.vue'
import { configureAuth } from './api/client'
import router from './router'
import { useAuthStore } from './stores/auth'
import './style.css'

const app = createApp(App)
const pinia = createPinia()

app.use(pinia)

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      refetchOnWindowFocus: false,
      staleTime: 5_000,
    },
  },
})
app.use(VueQueryPlugin, { queryClient })
app.use(router)

// token 注入 / 自动刷新 / 登出跳转的桥接（避免 store 与 client 循环依赖）
const auth = useAuthStore(pinia)
configureAuth({
  getToken: () => auth.accessToken,
  refresh: () => auth.refreshAccess(),
  onUnauthorized: () => {
    auth.logout()
    if (router.currentRoute.value.name !== 'login') {
      void router.push({
        name: 'login',
        query: { redirect: router.currentRoute.value.fullPath },
      })
    }
  },
})

app.mount('#app')
