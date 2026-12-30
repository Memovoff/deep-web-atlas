#!/usr/bin/env node
/**
 * Browser accessibility audit for DEEP WEB ATLAS.
 *
 * Drives an installed Chrome/Chromium through the DevTools protocol (no
 * Playwright/Puppeteer dependency), injects axe-core from node_modules and
 * checks 1440 / 1024 / 390 px layouts, the system dialog, horizontal overflow
 * and console errors. Requires network access only to the local app URL.
 *
 * Usage:
 *   node scripts/a11y-audit.mjs --url http://127.0.0.1:8000/ [--out report.json]
 *   CHROME_PATH=/path/to/chrome node scripts/a11y-audit.mjs
 */

import { spawn } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const FRONTEND_DIR = path.resolve(__dirname, '..');

function parseArgs(argv) {
  const args = {
    url: 'http://127.0.0.1:8000/',
    chrome: process.env.CHROME_PATH || '',
    out: '',
    timeout: 30000,
    email: process.env.ATLAS_A11Y_EMAIL || '',
    password: process.env.ATLAS_A11Y_PASSWORD || '',
    name: 'Accessibility audit',
    register: false,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const key = argv[i];
    const value = argv[i + 1];
    if (key === '--url' && value) {
      args.url = value;
      i += 1;
    } else if (key === '--chrome' && value) {
      args.chrome = value;
      i += 1;
    } else if (key === '--out' && value) {
      args.out = value;
      i += 1;
    } else if (key === '--timeout' && value) {
      args.timeout = Number(value);
      i += 1;
    } else if (key === '--email' && value) {
      args.email = value;
      i += 1;
    } else if (key === '--password' && value) {
      args.password = value;
      i += 1;
    } else if (key === '--name' && value) {
      args.name = value;
      i += 1;
    } else if (key === '--register') {
      args.register = true;
    }
  }
  return args;
}

function extractSessionCookie(headers) {
  const values = typeof headers.getSetCookie === 'function'
    ? headers.getSetCookie()
    : [headers.get('set-cookie') || ''];
  for (const header of values) {
    if (!header) continue;
    const first = header.split(';')[0];
    if (first.startsWith('atlas_session=')) {
      return first.slice('atlas_session='.length);
    }
  }
  return '';
}

async function authenticateBrowser(client, baseUrl, args) {
  if (!args.email || !args.password) {
    throw new Error(
      'Authentication required: pass --email/--password or set ATLAS_A11Y_EMAIL/ATLAS_A11Y_PASSWORD',
    );
  }
  const origin = new URL(baseUrl).origin;
  let response = await fetch(`${origin}/api/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify({ email: args.email, password: args.password }),
  });
  if (response.status === 401 && args.register) {
    response = await fetch(`${origin}/api/auth/register`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({
        email: args.email,
        display_name: args.name,
        password: args.password,
      }),
    });
  }
  if (!response.ok) {
    throw new Error(`Authentication failed with HTTP ${response.status}`);
  }
  const cookieValue = extractSessionCookie(response.headers);
  if (!cookieValue) throw new Error('Authentication response did not set atlas_session cookie');
  await client.send('Network.enable');
  await client.send('Network.setCookie', {
    name: 'atlas_session',
    value: cookieValue,
    url: origin,
    path: '/',
    httpOnly: true,
    sameSite: 'Lax',
    secure: origin.startsWith('https:'),
  });
}

function findChrome(explicit) {
  const candidates = [];
  if (explicit) candidates.push(explicit);
  if (process.env.CHROME_PATH) candidates.push(process.env.CHROME_PATH);
  if (process.platform === 'win32') {
    candidates.push(
      'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
      'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
      path.join(os.homedir(), 'AppData', 'Local', 'Google', 'Chrome', 'Application', 'chrome.exe'),
      'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
      'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
    );
  } else if (process.platform === 'darwin') {
    candidates.push(
      '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
      '/Applications/Chromium.app/Contents/MacOS/Chromium',
    );
  } else {
    candidates.push(
      '/usr/bin/google-chrome',
      '/usr/bin/google-chrome-stable',
      '/usr/bin/chromium',
      '/usr/bin/chromium-browser',
    );
  }
  for (const candidate of candidates) {
    if (candidate && fs.existsSync(candidate)) return candidate;
  }
  throw new Error(
    `Chrome/Chromium not found. Set CHROME_PATH or pass --chrome. Tried: ${candidates.join(', ')}`,
  );
}

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const address = server.address();
      const port = typeof address === 'object' && address ? address.port : 0;
      server.close(() => resolve(port));
    });
  });
}

async function wait(ms) {
  await new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitFor(fn, timeoutMs, interval = 200) {
  const deadline = Date.now() + timeoutMs;
  let lastError = null;
  while (Date.now() < deadline) {
    try {
      const value = await fn();
      if (value) return value;
    } catch (error) {
      lastError = error;
    }
    await wait(interval);
  }
  throw lastError ?? new Error('Timed out waiting for condition');
}

class CdpClient {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.nextId = 1;
    this.pending = new Map();
    this.listeners = new Map();
    this.closed = false;
  }

  async open() {
    await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('WebSocket open timeout')), 10000);
      this.ws.addEventListener('open', () => {
        clearTimeout(timer);
        resolve();
      });
      this.ws.addEventListener('error', (event) => {
        clearTimeout(timer);
        reject(new Error(`WebSocket error: ${event?.message ?? 'unknown'}`));
      });
    });
    this.ws.addEventListener('message', (event) => {
      let message;
      try {
        message = JSON.parse(String(event.data));
      } catch {
        return;
      }
      if (message.id && this.pending.has(message.id)) {
        const { resolve, reject } = this.pending.get(message.id);
        this.pending.delete(message.id);
        if (message.error) reject(new Error(`${message.error.message} (${message.error.code})`));
        else resolve(message.result);
      } else if (message.method) {
        const handlers = this.listeners.get(message.method) ?? [];
        for (const handler of handlers) {
          try {
            handler(message.params);
          } catch {
            // Listeners are diagnostic only.
          }
        }
      }
    });
    this.ws.addEventListener('close', () => {
      this.closed = true;
      for (const { reject } of this.pending.values()) {
        reject(new Error('WebSocket closed'));
      }
      this.pending.clear();
    });
  }

  on(method, handler) {
    const list = this.listeners.get(method) ?? [];
    list.push(handler);
    this.listeners.set(method, list);
  }

  send(method, params = {}) {
    if (this.closed) return Promise.reject(new Error('CDP connection closed'));
    const id = this.nextId;
    this.nextId += 1;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  close() {
    try {
      this.ws.close();
    } catch {
      // already closed
    }
  }
}

async function evaluate(client, expression, { awaitPromise = false } = {}) {
  const result = await client.send('Runtime.evaluate', {
    expression,
    awaitPromise,
    returnByValue: true,
    userGesture: true,
  });
  if (result.exceptionDetails) {
    const detail =
      result.exceptionDetails.exception?.description ??
      result.exceptionDetails.text ??
      'evaluation failed';
    throw new Error(detail);
  }
  return result.result?.value;
}

const AXE_RUN = `(async () => {
  const result = await window.axe.run(document, {
    resultTypes: ['violations'],
    rules: { 'color-contrast': { enabled: true } }
  });
  return result.violations.map((violation) => ({
    id: violation.id,
    impact: violation.impact,
    help: violation.help,
    nodes: violation.nodes.slice(0, 5).map((node) => ({
      target: node.target,
      html: (node.html || '').slice(0, 200),
      failureSummary: (node.failureSummary || '').slice(0, 300)
    }))
  }));
})()`;

async function waitForApp(client, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const state = await evaluate(
      client,
      `(() => {
        const title = document.querySelector('.plate__title');
        const busy = document.querySelector('[aria-busy="true"]');
        const loading = document.querySelector('.plate__veil');
        return {
          ready: Boolean(title) && !busy && !loading,
          title: title ? title.textContent : null,
          textLength: document.body ? document.body.innerText.length : 0
        };
      })()`,
    ).catch(() => null);
    if (state && state.ready) return state;
    await wait(150);
  }
  return null;
}

async function auditViewport(client, axeSource, viewport, url) {
  await client.send('Emulation.setDeviceMetricsOverride', {
    width: viewport.width,
    height: viewport.height,
    deviceScaleFactor: 1,
    mobile: false,
  });
  await client.send('Page.navigate', { url });
  await waitFor(
    async () => await evaluate(client, 'document.readyState === "complete"'),
    15000,
  );
  const appState = await waitForApp(client, 10000);
  await wait(350);
  const axeLoaded = await evaluate(client, `(() => { ${axeSource}; return typeof window.axe; })()`);
  if (axeLoaded !== 'object') throw new Error(`axe-core failed to load: window.axe is ${axeLoaded}`);
  const violations = await evaluate(client, AXE_RUN, { awaitPromise: true });
  const layout = await evaluate(
    client,
    `(() => {
      const doc = document.documentElement;
      const body = document.body;
      const interactive = Array.from(document.querySelectorAll('button, a[href], input, select, textarea'));
      const unnamed = interactive.filter((element) => {
        const style = window.getComputedStyle(element);
        if (style.display === 'none' || style.visibility === 'hidden') return false;
        const label = element.getAttribute('aria-label')
          || element.getAttribute('title')
          || (element.labels && element.labels.length ? element.labels[0].textContent : '')
          || element.textContent
          || element.getAttribute('alt')
          || '';
        return !label.trim();
      }).length;
      return {
        innerWidth: window.innerWidth,
        scrollWidth: doc.scrollWidth,
        horizontalOverflow: doc.scrollWidth > window.innerWidth + 1,
        bodyScrollWidth: body ? body.scrollWidth : null,
        unnamedInteractive: unnamed
      };
    })()`,
  );
  return {
    viewport,
    appTitle: appState?.title ?? null,
    violations,
    layout,
  };
}

async function auditSystemDialog(client, axeSource, url) {
  await client.send('Emulation.setDeviceMetricsOverride', {
    width: 1440,
    height: 900,
    deviceScaleFactor: 1,
    mobile: false,
  });
  await client.send('Page.navigate', { url });
  await waitFor(async () => await evaluate(client, 'document.readyState === "complete"'), 15000);
  await waitForApp(client, 10000);
  const clicked = await evaluate(
    client,
    `(() => {
      const button = Array.from(document.querySelectorAll('button')).find((item) =>
        (item.getAttribute('title') || '').includes('О системе')
        || (item.textContent || '').includes('О системе'));
      if (!button) return false;
      button.click();
      return true;
    })()`,
  );
  if (!clicked) return { opened: false, violations: [] };
  await waitFor(
    async () => await evaluate(client, "Boolean(document.querySelector('[role=\"dialog\"][aria-modal=\"true\"]'))"),
    5000,
  );
  await wait(250);
  const axeLoaded = await evaluate(client, `(() => { ${axeSource}; return typeof window.axe; })()`);
  if (axeLoaded !== 'object') throw new Error(`axe-core failed to load: window.axe is ${axeLoaded}`);
  const violations = await evaluate(client, AXE_RUN, { awaitPromise: true });
  return { opened: true, violations };
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const chromePath = findChrome(args.chrome);
  const axeSource = fs.readFileSync(
    path.join(FRONTEND_DIR, 'node_modules', 'axe-core', 'axe.min.js'),
    'utf8',
  );
  const port = await freePort();
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'atlas-a11y-'));
  const chrome = spawn(
    chromePath,
    [
      '--headless=new',
      '--use-gl=angle',
      '--use-angle=swiftshader',
      '--enable-unsafe-swiftshader',
      '--ignore-gpu-blocklist',
      '--no-sandbox',
      '--disable-dev-shm-usage',
      '--no-first-run',
      '--no-default-browser-check',
      '--disable-extensions',
      '--disable-background-networking',
      '--disable-sync',
      '--hide-scrollbars',
      '--mute-audio',
      `--remote-debugging-port=${port}`,
      `--user-data-dir=${profile}`,
      '--window-size=1440,900',
      'about:blank',
    ],
    { stdio: ['ignore', 'ignore', 'pipe'] },
  );
  let stderr = '';
  chrome.stderr.on('data', (chunk) => {
    stderr = (stderr + String(chunk)).slice(-4000);
  });

  let client = null;
  try {
    const target = await waitFor(async () => {
      const response = await fetch(`http://127.0.0.1:${port}/json/list`);
      if (!response.ok) return null;
      const list = await response.json();
      return list.find((item) => item.type === 'page' && item.webSocketDebuggerUrl) ?? null;
    }, 20000, 250);

    client = new CdpClient(target.webSocketDebuggerUrl);
    await client.open();
    await client.send('Page.enable');
    await client.send('Runtime.enable');
    await client.send('Log.enable');
    await authenticateBrowser(client, args.url, args);

    const consoleErrors = [];
    client.on('Runtime.exceptionThrown', (params) => {
      const detail = params?.exceptionDetails;
      consoleErrors.push(
        `exception: ${detail?.exception?.description ?? detail?.text ?? 'unknown'}`,
      );
    });
    client.on('Runtime.consoleAPICalled', (params) => {
      if (params?.type !== 'error') return;
      const text = (params.args ?? [])
        .map((arg) => arg.value ?? arg.description ?? '')
        .join(' ')
        .trim();
      if (text) consoleErrors.push(`console.error: ${text}`);
    });
    client.on('Log.entryAdded', (params) => {
      if (params?.entry?.level === 'error') {
        const text = params.entry.text || '';
        if (!/favicon/i.test(text)) consoleErrors.push(`log.error: ${text}`);
      }
    });

    const viewports = [
      { name: 'desktop', width: 1440, height: 900 },
      { name: 'tablet', width: 1024, height: 768 },
      { name: 'phone', width: 390, height: 844 },
    ];
    const audits = [];
    for (const viewport of viewports) {
      if (audits.length > 0) consoleErrors.length = 0;
      const audit = await auditViewport(client, axeSource, viewport, args.url);
      audits.push({ ...audit, consoleErrors: [...consoleErrors] });
    }
    consoleErrors.length = 0;
    const dialogAudit = await auditSystemDialog(client, axeSource, args.url);
    dialogAudit.consoleErrors = [...consoleErrors];

    const report = {
      url: args.url,
      authenticatedAs: args.email,
      generatedAt: new Date().toISOString(),
      chrome: chromePath,
      viewports: audits,
      systemDialog: dialogAudit,
      passed: true,
    };
    const problems = [];
    for (const audit of audits) {
      if (audit.violations.length > 0) {
        problems.push(`${audit.viewport.name}: ${audit.violations.length} axe violation(s)`);
      }
      if (audit.layout.horizontalOverflow) {
        problems.push(
          `${audit.viewport.name}: horizontal overflow ${audit.layout.scrollWidth}px > ${audit.layout.innerWidth}px`,
        );
      }
      if (audit.consoleErrors.length > 0) {
        problems.push(`${audit.viewport.name}: ${audit.consoleErrors.length} console error(s)`);
      }
    }
    if (!dialogAudit.opened) problems.push('system dialog did not open');
    if (dialogAudit.violations.length > 0) {
      problems.push(`system dialog: ${dialogAudit.violations.length} axe violation(s)`);
    }
    if (dialogAudit.consoleErrors.length > 0) {
      problems.push(`system dialog: ${dialogAudit.consoleErrors.length} console error(s)`);
    }
    report.problems = problems;
    report.passed = problems.length === 0;

    const output = JSON.stringify(report, null, 2);
    if (args.out) fs.writeFileSync(args.out, `${output}\n`, 'utf8');
    console.log(output);
    if (!report.passed) {
      console.error(`\nAccessibility audit FAILED: ${problems.join('; ')}`);
      process.exitCode = 1;
    } else {
      console.error('\nAccessibility audit PASSED: no axe violations, overflow or console errors.');
    }
  } catch (error) {
    console.error('Accessibility audit could not complete:', error?.message ?? error);
    if (stderr) console.error('Chrome stderr tail:\n', stderr.slice(-1200));
    process.exitCode = 1;
  } finally {
    client?.close();
    try {
      chrome.kill();
    } catch {
      // ignore
    }
    await wait(200);
    try {
      fs.rmSync(profile, { recursive: true, force: true });
    } catch {
      // Chrome may still hold files briefly; temp profile is harmless.
    }
  }
}

await main();
