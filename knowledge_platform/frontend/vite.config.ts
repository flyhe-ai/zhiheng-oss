import {defineConfig} from 'vite';
export default defineConfig({build:{rollupOptions:{onwarn(warning,warn){
  // Ant Design marks client entry modules; this is a standalone client bundle.
  if(warning.code==='MODULE_LEVEL_DIRECTIVE'&&warning.message.includes('use client'))return;
  warn(warning);
},output:{manualChunks(id){
  if(id.includes('/node_modules/@antv/'))return 'graph-vendor';
  if(id.includes('/node_modules/echarts/')||id.includes('/node_modules/zrender/'))return 'chart-vendor';
  if(id.includes('/node_modules/'))return 'ui-vendor';
}}},chunkSizeWarningLimit:1400}});
