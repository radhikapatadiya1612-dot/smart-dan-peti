const { spawn } = require('child_process');
const fs = require('fs');
const path = require('path');

const port = process.env.PORT || 5174;
const tunnelFilePath = path.join(__dirname, 'backend', 'tunnel_url.txt');

console.log('\x1b[36m====================================================\x1b[0m');
console.log('\x1b[1m\x1b[33m  🌐 Launching Smart Dan Peti Trusted HTTPS Tunnel...\x1b[0m');
console.log(`  • Local App Target: http://localhost:${port}`);
console.log('  • Zero password prompt • Globally trusted TLS certificate');
console.log('  • Auto-opens mobile rear camera immediately on QR scan');
console.log('\x1b[36m====================================================\x1b[0m\n');

const isWin = process.platform === 'win32';

const ssh = spawn('ssh', [
  '-T',
  '-o', 'StrictHostKeyChecking=no',
  '-o', 'ServerAliveInterval=30',
  '-R', `80:localhost:${port}`,
  'nokey@localhost.run',
  '--', '--output', 'json'
], {
  stdio: ['pipe', 'pipe', 'pipe'],
  shell: false
});

function handleOutput(data) {
  const str = data.toString();
  const match = str.match(/https:\/\/[a-zA-Z0-9.-]+\.lhr\.life/);
  if (match) {
    const tunnelUrl = match[0];
    try {
      fs.writeFileSync(tunnelFilePath, tunnelUrl, 'utf8');
    } catch (e) {}

    console.log('\x1b[32m====================================================\x1b[0m');
    console.log('\x1b[1m\x1b[32m  🎉 TRUSTED HTTPS MOBILE TUNNEL CONNECTED!\x1b[0m');
    console.log(`  • Mobile Scanner URL : \x1b[1m\x1b[33m${tunnelUrl}/scanner\x1b[0m`);
    console.log(`  • Desktop Dashboard  : \x1b[36m${tunnelUrl}\x1b[0m`);
    console.log('  • QR codes in dashboard now auto-use this HTTPS link!');
    console.log('\x1b[32m====================================================\x1b[0m\n');
  }
}

ssh.stdout?.on('data', handleOutput);
ssh.stderr?.on('data', handleOutput);

ssh.on('error', (err) => {
  console.error('SSH tunnel error:', err.message);
});

function cleanup() {
  try {
    if (fs.existsSync(tunnelFilePath)) fs.unlinkSync(tunnelFilePath);
  } catch (e) {}
  try {
    if (isWin && ssh.pid) {
      spawn('taskkill', ['/pid', ssh.pid, '/f', '/t']);
    } else {
      ssh.kill('SIGTERM');
    }
  } catch (e) {}
  process.exit(0);
}

process.on('SIGINT', cleanup);
process.on('SIGTERM', cleanup);
process.on('exit', cleanup);
