const http = require('http');
const fs = require('fs');
const path = require('path');
const { WebSocketServer } = require('ws');

const PORT = 9090;
const AUDIO_DIR = path.join(__dirname, 'recordings');
let requestCount = 0;

if (!fs.existsSync(AUDIO_DIR)) fs.mkdirSync(AUDIO_DIR, { recursive: true });

// --- WebSocket ---
const watchClients = new Set();

function broadcastToWatch(type, data) {
    const msg = JSON.stringify({ type, ...data, timestamp: new Date().toISOString() });
    for (const ws of watchClients) {
        if (ws.readyState === 1) ws.send(msg);
    }
    console.log(`[WS] broadcast ${type} to ${watchClients.size} client(s)`);
}

function sendToWatch(type, data) {
    broadcastToWatch(type, data);
}

// --- Pages ---
function renderRecordingsPage() {
    const files = fs.readdirSync(AUDIO_DIR)
        .filter(f => f.endsWith('.wav'))
        .sort((a, b) => b.localeCompare(a));

    const rows = files.map(f => {
        const stat = fs.statSync(path.join(AUDIO_DIR, f));
        const sizeKB = (stat.size / 1024).toFixed(1);
        const ts = f.match(/recording_(\d+)\.wav/);
        const date = ts ? new Date(parseInt(ts[1])).toLocaleString() : f;
        return `
        <tr>
            <td>${f}</td>
            <td>${date}</td>
            <td>${sizeKB} KB</td>
            <td><audio controls preload="none" src="/recordings/${f}"></audio></td>
            <td><a href="/recordings/${f}" download>descargar</a></td>
        </tr>`;
    }).join('');

    return `<!DOCTYPE html>
<html><head>
<meta charset="utf-8">
<title>T-Watch Recordings</title>
<style>
    body { font-family: system-ui; background: #1a1a2e; color: #eee; margin: 2rem; }
    h1 { color: #0ff; }
    table { border-collapse: collapse; width: 100%; }
    th, td { padding: 8px 12px; text-align: left; border-bottom: 1px solid #333; }
    th { color: #0ff; }
    a { color: #7df; }
    audio { height: 32px; }
    .empty { color: #888; padding: 2rem; }
</style>
</head><body>
<h1>T-Watch S3 Recordings</h1>
<p>${files.length} archivo(s)</p>
${files.length === 0 ? '<p class="empty">Sin grabaciones. Usa el boton "Grabar 5s" en el reloj.</p>' : `
<table>
<tr><th>Archivo</th><th>Fecha</th><th>Tamano</th><th>Reproducir</th><th></th></tr>
${rows}
</table>`}
</body></html>`;
}

function renderDashboard() {
    return `<!DOCTYPE html>
<html><head>
<meta charset="utf-8">
<title>T-Watch Dashboard</title>
<style>
    body { font-family: system-ui; background: #1a1a2e; color: #eee; margin: 2rem; max-width: 600px; }
    h1 { color: #0ff; }
    h2 { color: #7df; margin-top: 2rem; }
    input, textarea, button, select { font-size: 16px; padding: 8px 12px; border-radius: 6px; border: 1px solid #444; background: #16213e; color: #eee; }
    input, textarea { width: 100%; box-sizing: border-box; margin: 4px 0; }
    button { cursor: pointer; background: #0f3460; border-color: #0ff; color: #0ff; margin: 4px 2px; }
    button:hover { background: #1a4a7a; }
    .status { padding: 8px; border-radius: 4px; margin: 8px 0; }
    .ok { background: #0a3; color: #fff; }
    .err { background: #a00; color: #fff; }
    #log { background: #0d1117; padding: 12px; border-radius: 6px; max-height: 200px; overflow-y: auto; font-family: monospace; font-size: 13px; margin-top: 8px; }
    .log-entry { margin: 2px 0; }
    .connected { color: #0f0; }
    .disconnected { color: #f44; }
    .links { margin: 1rem 0; }
    .links a { color: #7df; margin-right: 1rem; }
</style>
</head><body>
<h1>T-Watch S3 Dashboard</h1>
<div class="links">
    <a href="/recordings">Recordings</a>
</div>
<p>Watch clients: <span id="clients">0</span></p>

<h2>Notificacion</h2>
<input type="text" id="notif-title" placeholder="Titulo" value="Alerta">
<textarea id="notif-body" rows="2" placeholder="Mensaje"></textarea>
<button onclick="sendNotif()">Enviar al reloj</button>
<div id="notif-status"></div>

<h2>Comando</h2>
<select id="cmd-type">
    <option value="vibrate">Vibrar</option>
    <option value="beep">Beep</option>
    <option value="screen_off">Apagar pantalla</option>
    <option value="screen_on">Encender pantalla</option>
</select>
<button onclick="sendCmd()">Enviar</button>

<h2>Log</h2>
<div id="log"></div>

<script>
const ws = new WebSocket(location.origin.replace('http','ws') + '/ws/dashboard');
const log = document.getElementById('log');

function addLog(msg) {
    const d = document.createElement('div');
    d.className = 'log-entry';
    d.textContent = new Date().toLocaleTimeString() + ' ' + msg;
    log.prepend(d);
    if (log.children.length > 50) log.lastChild.remove();
}

ws.onopen = () => addLog('Dashboard connected');
ws.onmessage = (e) => {
    const data = JSON.parse(e.data);
    if (data.type === 'clients') document.getElementById('clients').textContent = data.count;
    else if (data.type === 'watch_msg') addLog('Watch: ' + data.message);
    else addLog('Server: ' + JSON.stringify(data));
};
ws.onclose = () => addLog('Dashboard disconnected');

function sendNotif() {
    const title = document.getElementById('notif-title').value;
    const body = document.getElementById('notif-body').value;
    fetch('/api/notify', {
        method: 'POST',
        headers: {'Content-Type':'application/json'},
        body: JSON.stringify({title, body})
    }).then(r => r.json()).then(d => {
        document.getElementById('notif-status').innerHTML =
            '<div class="status ok">Enviado a ' + d.sent_to + ' cliente(s)</div>';
        addLog('Sent notification: ' + title);
    });
}

function sendCmd() {
    const cmd = document.getElementById('cmd-type').value;
    fetch('/api/command', {
        method: 'POST',
        headers: {'Content-Type':'application/json'},
        body: JSON.stringify({command: cmd})
    }).then(r => r.json()).then(d => addLog('Sent command: ' + cmd));
}
</script>
</body></html>`;
}

// --- HTTP Server ---
const server = http.createServer((req, res) => {
    requestCount++;
    const timestamp = new Date().toISOString();
    console.log(`[${timestamp}] #${requestCount} ${req.method} ${req.url} from ${req.socket.remoteAddress}`);

    if (req.url === '/' || req.url === '/dashboard') {
        res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
        res.end(renderDashboard());
        return;
    }

    if (req.url === '/recordings' || req.url === '/recordings/') {
        res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
        res.end(renderRecordingsPage());
        return;
    }

    if (req.url.startsWith('/recordings/') && req.method === 'GET') {
        const filename = decodeURIComponent(req.url.replace('/recordings/', ''));
        const filepath = path.join(AUDIO_DIR, path.basename(filename));
        if (fs.existsSync(filepath)) {
            const stat = fs.statSync(filepath);
            res.writeHead(200, { 'Content-Type': 'audio/wav', 'Content-Length': stat.size });
            fs.createReadStream(filepath).pipe(res);
        } else {
            res.writeHead(404);
            res.end('Not found');
        }
        return;
    }

    res.setHeader('Content-Type', 'application/json');

    if (req.url === '/api/ping') {
        res.writeHead(200);
        res.end(JSON.stringify({ status: 'ok', message: 'pong', clients: watchClients.size, timestamp }));
    } else if (req.url === '/api/notify' && req.method === 'POST') {
        let body = '';
        req.on('data', c => body += c);
        req.on('end', () => {
            const data = JSON.parse(body);
            broadcastToWatch('notification', { title: data.title, body: data.body });
            res.writeHead(200);
            res.end(JSON.stringify({ status: 'ok', sent_to: watchClients.size }));
        });
    } else if (req.url === '/api/command' && req.method === 'POST') {
        let body = '';
        req.on('data', c => body += c);
        req.on('end', () => {
            const data = JSON.parse(body);
            broadcastToWatch('command', { command: data.command });
            res.writeHead(200);
            res.end(JSON.stringify({ status: 'ok', sent_to: watchClients.size }));
        });
    } else if (req.url === '/api/audio' && req.method === 'POST') {
        const chunks = [];
        req.on('data', chunk => chunks.push(chunk));
        req.on('end', () => {
            const buffer = Buffer.concat(chunks);
            const filename = `recording_${Date.now()}.wav`;
            const filepath = path.join(AUDIO_DIR, filename);
            fs.writeFileSync(filepath, buffer);
            console.log(`  Audio saved: ${filepath} (${(buffer.length/1024).toFixed(1)} KB)`);
            res.writeHead(200);
            res.end(JSON.stringify({ status: 'ok', filename, size: buffer.length, timestamp }));
        });
    } else if (req.url === '/api/chat' && req.method === 'POST') {
        let body = '';
        req.on('data', c => body += c);
        req.on('end', () => {
            console.log(`  Chat: ${body}`);
            broadcastDashboard('watch_msg', { message: body });
            res.writeHead(200);
            res.end(JSON.stringify({ status: 'ok', echo: body, timestamp }));
        });
    } else {
        res.writeHead(200);
        res.end(JSON.stringify({ status: 'ok', endpoints: ['/api/ping','/api/notify','/api/command','/api/chat','/api/audio','/recordings'], clients: watchClients.size }));
    }
});

// --- WebSocket Server ---
const wss = new WebSocketServer({ server });

const dashboardClients = new Set();

function broadcastDashboard(type, data) {
    const msg = JSON.stringify({ type, ...data });
    for (const ws of dashboardClients) {
        if (ws.readyState === 1) ws.send(msg);
    }
}

function updateClientCount() {
    broadcastDashboard('clients', { count: watchClients.size });
}

wss.on('connection', (ws, req) => {
    const url = req.url || '';

    if (url.startsWith('/ws/dashboard')) {
        dashboardClients.add(ws);
        console.log(`[WS] Dashboard connected (${dashboardClients.size})`);
        ws.send(JSON.stringify({ type: 'clients', count: watchClients.size }));
        ws.on('close', () => { dashboardClients.delete(ws); console.log('[WS] Dashboard disconnected'); });
        return;
    }

    // Watch client
    watchClients.add(ws);
    console.log(`[WS] Watch connected (${watchClients.size} total)`);
    updateClientCount();

    ws.send(JSON.stringify({ type: 'welcome', message: 'Connected to server' }));

    ws.on('message', (data) => {
        try {
            const msg = JSON.parse(data);
            console.log(`[WS] Watch says: ${JSON.stringify(msg)}`);
            broadcastDashboard('watch_msg', { message: JSON.stringify(msg) });
        } catch (e) {
            console.log(`[WS] Watch raw: ${data}`);
        }
    });

    ws.on('close', () => {
        watchClients.delete(ws);
        console.log(`[WS] Watch disconnected (${watchClients.size} remaining)`);
        updateClientCount();
    });

    ws.on('error', (err) => {
        console.log(`[WS] Watch error: ${err.message}`);
        watchClients.delete(ws);
        updateClientCount();
    });
});

server.listen(PORT, '0.0.0.0', () => {
    console.log(`Server running on http://0.0.0.0:${PORT}`);
    console.log(`Dashboard:   http://localhost:${PORT}/`);
    console.log(`Recordings:  http://localhost:${PORT}/recordings`);
    console.log(`WebSocket:   ws://localhost:${PORT}/ws/watch`);
    console.log(`Notify API:  POST /api/notify {title, body}`);
    console.log(`Command API: POST /api/command {command}\n`);
});
