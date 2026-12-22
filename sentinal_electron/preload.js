const { contextBridge, ipcRenderer } = require('electron');

// Expose a flag so Sentinel UI knows it's running inside Electron
contextBridge.exposeInMainWorld('sentinelEnv', {
  isElectron: true,
  platform: process.platform,
});

// Emergency alarm: the Stop button on the full-screen alert.
contextBridge.exposeInMainWorld('sentinelEmergency', {
  stop: () => ipcRenderer.send('emergency-stop'),
});
