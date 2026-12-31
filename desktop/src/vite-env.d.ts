/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_SORA_API_BASE?: string;
  readonly VITE_SORA_API_TOKEN?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
