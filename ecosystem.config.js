// PM2 ecosystem config — Linux production (deployed to YOUR_SERVER_IP).
//
// Only ONE app is registered by default: the new FastAPI chat backend.
// The legacy `knowledge-map` serve.py app still lives in PM2's process
// list from an earlier deploy — if you need to roll back to the old
// single-file stack, run `pm2 stop km-chat-backend && pm2 start knowledge-map`.
// Both bind to the same :8091, so they are mutually exclusive.
//
// Why `watch: false`: an earlier config set `watch: ['serve.py']`, and
// re-uploading the project caused a ~30x restart storm. Use explicit
// `pm2 restart km-chat-backend` when you push new code.
//
// P2 fix per 2026-04 audit: backend/run.py also defaults to UVICORN_RELOAD=0
// (uvicorn.reload=False). Earlier reload=True conflicted with PM2 because
// even `watch: false` here doesn't stop uvicorn's own WatchFiles loop from
// firing on every git deploy. Now both layers are off in prod; for local
// hot-reload set UVICORN_RELOAD=1 explicitly. See backend/run.py.

module.exports = {
  apps: [
    {
      name: 'km-chat-backend',
      script: 'run.py',
      // Use the venv python directly so PM2 never picks up the wrong
      // interpreter (e.g. if a newer system python gets installed later).
      interpreter: '/opt/knowledge-map-agent/backend/.venv/bin/python',
      cwd: '/opt/knowledge-map-agent/backend',
      watch: false,
      autorestart: true,
      max_restarts: 10,
      min_uptime: '10s',            // crash within 10s counts as "failed" restart
      max_memory_restart: '500M',   // FastAPI + SQLAlchemy shouldn't exceed this
      env: { PYTHONUNBUFFERED: '1', PORT: '8001' },
      out_file: '/root/.pm2/logs/km-chat-backend-out.log',
      error_file: '/root/.pm2/logs/km-chat-backend-error.log',
      merge_logs: true,
    },
  ],
};
