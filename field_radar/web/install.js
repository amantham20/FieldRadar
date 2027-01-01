// Lets the browser install the dashboard as an app. Browsers only allow it on https or this computer.

if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(console.error)
