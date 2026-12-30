import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import '@fontsource-variable/golos-text';
import '@fontsource-variable/literata';
import '@fontsource-variable/literata/wght-italic.css';
import '@fontsource-variable/jetbrains-mono';
import './styles/index.css';
import App from './App';
import { AtlasProvider } from './state/AtlasContext';

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <BrowserRouter>
      <AtlasProvider>
        <App />
      </AtlasProvider>
    </BrowserRouter>
  </StrictMode>,
);
