// AH-294 real-smoke: статик свежего dist + прокси /api на живой бэкенд (только чтение клиентом)
const http = require('http');
const fs = require('fs');
const path = require('path');
const DIST = '/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/worktrees/AH-294/ai-harness/frontend/dist';
const LIVE = 'http://host.docker.internal:8000';
const MIME = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png', '.ico': 'image/x-icon', '.json': 'application/json', '.map': 'application/json' };
http.createServer((req, res) => {
  if (req.url.startsWith('/api/')) {
    const p = http.request(LIVE + req.url, { method: req.method, headers: { 'Content-Type': 'application/json' } }, pr => {
      res.writeHead(pr.statusCode, pr.headers); pr.pipe(res);
    });
    p.on('error', () => { res.writeHead(502); res.end('{"error":"live backend unreachable"}'); });
    req.pipe(p); return;
  }
  const file = path.join(DIST, req.url === '/' ? 'index.html' : req.url.split('?')[0]);
  fs.readFile(file, (err, data) => {
    if (err) { fs.readFile(path.join(DIST, 'index.html'), (e2, d2) => {
      if (e2) { res.writeHead(404); res.end('no dist'); } else { res.writeHead(200, { 'Content-Type': 'text/html' }); res.end(d2); }
    }); return; }
    res.writeHead(200, { 'Content-Type': MIME[path.extname(file)] || 'application/octet-stream' });
    res.end(data);
  });
}).listen(4173, () => console.log('preview on 4173, dist from task branch, api -> live :8000'));
