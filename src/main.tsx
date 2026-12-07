import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import '@aurodesignsystem/design-tokens/dist/themes/alaska/CSSCustomProperties--alaska.css'
import './styles/main.scss'
import App from './App.tsx'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
