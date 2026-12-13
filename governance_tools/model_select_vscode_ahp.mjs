// One Agent Host Protocol 1.1.0 attempt. The Framework owns retry and fallback.
import { randomUUID } from 'node:crypto';
import { isAbsolute, parse as parsePath } from 'node:path';
import { pathToFileURL } from 'node:url';

const ROOT = 'ahp-root://';
const VERSION = '1.1.0';
const PROVIDER = 'copilotcli';
const GITHUB_RESOURCE = 'https://api.github.com';
const ATTEMPT_TIMEOUT_MS = 120_000;
const REQUEST_TIMEOUT_MS = 8_000;

class AhpFailure extends Error {}

function nonempty(value) {
  return typeof value === 'string' && value.trim().length > 0;
}

function token(value) {
  return nonempty(value) && value.isWellFormed() && !/[\s\x00-\x1f\x7f]/u.test(value);
}

async function readInput() {
  process.stdin.setEncoding('utf8');
  let payload = '';
  for await (const chunk of process.stdin) {
    payload += chunk;
  }
  let input;
  try {
    input = JSON.parse(payload);
  } catch {
    throw new AhpFailure('invalid_input');
  }
  const endpoint = typeof input?.endpoint === 'string' &&
    /^ws:\/\/127\.0\.0\.1:([1-9][0-9]{0,4})\/?$/.exec(input.endpoint);
  if (!endpoint || endpoint[0] !== input.endpoint || Number(endpoint[1]) > 65535 ||
      !token(input.connection_token) ||
      (input.github_token != null && !token(input.github_token)) ||
      !nonempty(input.workspace) || !isAbsolute(input.workspace) || input.workspace.includes('\0') ||
      (process.platform === 'win32' && parsePath(input.workspace).root.length === 1) ||
      !token(input.model) || input.model.toLowerCase() === 'auto' || !nonempty(input.task)) {
    throw new AhpFailure('invalid_input');
  }
  return input;
}

async function within(promise, milliseconds, reason) {
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new AhpFailure(reason)), milliseconds);
  });
  try {
    return await Promise.race([promise, timeout]);
  } finally {
    clearTimeout(timer);
  }
}

class AhpConnection {
  constructor(endpoint, connectionToken) {
    const url = new URL(endpoint);
    url.searchParams.set('tkn', connectionToken);
    this.socket = new WebSocket(url);
    this.nextId = 0;
    this.failure = Promise.withResolvers();
    this.opened = new Promise(resolve => this.socket.addEventListener('open', resolve, { once: true }));
    this.socket.addEventListener('error', () => this.fail('host_disconnected'));
    this.socket.addEventListener('close', () => this.fail('host_disconnected'));
    this.socket.addEventListener('message', ({ data }) => {
      try {
        const message = JSON.parse(data);
        if (message?.jsonrpc !== '2.0') {
          this.fail('invalid_host_message');
        } else if (this.pending && message.id === this.pending.id && !message.method) {
          this.pending.resolve(message);
        } else {
          this.onNotification?.(message);
        }
      } catch {
        this.fail('invalid_host_message');
      }
    });
  }

  fail(reason) {
    this.failure.reject(new AhpFailure(reason));
  }

  wait(promise) {
    return Promise.race([this.failure.promise, promise]);
  }

  send(message) {
    if (this.socket.readyState !== WebSocket.OPEN) {
      throw new AhpFailure('host_disconnected');
    }
    try {
      this.socket.send(JSON.stringify({ jsonrpc: '2.0', ...message }));
    } catch {
      throw new AhpFailure('host_send_failed');
    }
  }

  async request(method, params) {
    const response = Promise.withResolvers();
    const id = ++this.nextId;
    this.pending = { id, resolve: response.resolve };
    try {
      this.send({ id, method, params });
      const message = await within(this.wait(response.promise), REQUEST_TIMEOUT_MS, 'host_request_timeout');
      if (message.error || !Object.hasOwn(message, 'result')) {
        throw new AhpFailure('host_request_rejected');
      }
      return message.result;
    } finally {
      this.pending = undefined;
    }
  }

  async subscribe(channel) {
    const { snapshot } = await this.request('subscribe', { channel });
    if (snapshot?.resource !== channel || typeof snapshot.state !== 'object' || !snapshot.state) {
      throw new AhpFailure('subscription_mismatch');
    }
    return snapshot;
  }

  dispatch(channel, clientSeq, action) {
    this.send({ method: 'dispatchAction', params: { channel, clientSeq, action } });
  }

  async close() {
    if (this.socket.readyState === WebSocket.CLOSED) return;
    const closed = new Promise(resolve => this.socket.addEventListener('close', resolve, { once: true }));
    this.socket.close();
    // A peer may never acknowledge the closing handshake. Process exit is the backstop.
    await within(closed, 1_000, 'host_close_timeout').catch(() => {});
  }
}

async function requireModel(connection, model) {
  const hasModel = agents => Array.isArray(agents) && agents.some(agent =>
    agent?.provider === PROVIDER && Array.isArray(agent.models) && agent.models.some(entry => entry?.id === model));
  const changed = Promise.withResolvers();
  let snapshotSeq;
  let latest;
  connection.onNotification = ({ method, params }) => {
    if (method === 'action' && params?.channel === ROOT && params.action?.type === 'root/agentsChanged') {
      latest = params;
      if (latest.serverSeq > snapshotSeq && hasModel(latest.action.agents)) changed.resolve();
    }
  };
  try {
    const snapshot = await connection.subscribe(ROOT);
    snapshotSeq = snapshot.fromSeq;
    const agents = latest?.serverSeq > snapshotSeq ? latest.action.agents : snapshot.state.agents;
    if (!hasModel(agents)) {
      // Authentication can finish before the host publishes its provider model catalog.
      await within(connection.wait(changed.promise), REQUEST_TIMEOUT_MS, 'model_not_advertised');
      if (!hasModel(latest?.action.agents)) throw new AhpFailure('model_not_advertised');
    }
  } finally {
    connection.onNotification = undefined;
  }
}

function modelCall(usage, model) {
  const call = usage?._meta?.['vscode.modelCall'];
  // AHP and the Copilot SDK mint distinct session IDs. The caller verifies the
  // SDK ID against the native ledger using the call identities from this turn.
  const validIds = nonempty(call?.sdkSessionId) && nonempty(call.apiCallId) && nonempty(call.providerCallId);
  if (call?.schemaVersion !== 1 || call.model !== model || !validIds ||
      usage.model !== model || !['inputTokens', 'outputTokens'].every(field =>
        Number.isSafeInteger(call[field]) && call[field] >= 0 && usage[field] === call[field])) {
    return undefined;
  }
  const { schemaVersion, sdkSessionId, apiCallId, providerCallId, inputTokens, outputTokens } = call;
  return { schemaVersion, sdkSessionId, model, apiCallId, providerCallId, inputTokens, outputTokens };
}

function sameCall(left, right) {
  return left && right && Object.keys(left).every(field => left[field] === right[field]);
}

function toolRequiresInteraction(action) {
  return action.type === 'chat/toolCallAuthRequired' ||
    (action.type === 'chat/toolCallComplete' && action.requiresResultConfirmation === true) ||
    (action.type === 'chat/toolCallReady' && !['not-needed', 'setting', 'user-action'].includes(action.confirmed));
}

async function runAttempt(attempt) {
  if (Number(process.versions.node.split('.')[0]) < 22 || typeof WebSocket !== 'function') {
    throw new AhpFailure('node_websocket_unavailable');
  }
  const input = await readInput();
  if (attempt.finished) throw new AhpFailure('host_deadline');
  const connection = new AhpConnection(input.endpoint, input.connection_token);
  attempt.connection = connection;
  attempt.secrets = [input.connection_token, input.github_token].filter(Boolean);
  await within(connection.wait(connection.opened), 5_000, 'host_connect_timeout');

  const clientId = 'ai-governance-' + randomUUID();
  const hello = await connection.request('initialize', {
    channel: ROOT, protocolVersions: [VERSION], clientId, initialSubscriptions: [ROOT],
  });
  if (hello?.protocolVersion !== VERSION) throw new AhpFailure('incompatible_protocol');
  if (input.github_token != null) {
    await connection.request('authenticate', { channel: ROOT, resource: GITHUB_RESOURCE, token: input.github_token });
  }
  await requireModel(connection, input.model);

  const sessionId = randomUUID();
  const sessionUri = 'ahp-session:/' + sessionId;
  await connection.request('createSession', {
    channel: sessionUri, provider: PROVIDER, workingDirectories: [pathToFileURL(input.workspace).href],
    config: { isolation: 'folder' },
  });
  const { state: session } = await connection.subscribe(sessionUri);
  const chatUri = session.defaultChat;
  if (session.provider !== PROVIDER ||
      !nonempty(chatUri) || !chatUri.startsWith('ahp-chat:') ||
      !Array.isArray(session.chats) || !session.chats.some(chat => chat?.resource === chatUri)) {
    throw new AhpFailure('session_mismatch');
  }
  const { state: chat } = await connection.subscribe(chatUri);
  if (chat.resource !== chatUri || (chat.provider ?? PROVIDER) !== PROVIDER || chat.activeTurn ||
      !Array.isArray(chat.turns) || chat.turns.length !== 0) {
    throw new AhpFailure('chat_mismatch');
  }

  const turnId = randomUUID();
  const identity = { session_uri: sessionUri, chat_uri: chatUri, turn_id: turnId };
  attempt.identity = identity;
  const ended = Promise.withResolvers();
  const startedAt = new Date().toISOString();
  const started = performance.now();
  let interactionRequired = false;
  let toolObserved = false;
  let terminalCount = 0;
  const callsByApiId = new Map();
  const providerCallIds = new Set();
  let usageInvalid = false;
  let lastUsage;

  function cancelForInput() {
    if (interactionRequired) return;
    interactionRequired = true;
    ended.resolve('interaction_required');
    connection.dispatch(chatUri, 2, {
      type: 'chat/turnCancelled', turnId, duration: Math.round(performance.now() - started),
    });
  }

  connection.onNotification = ({ method, params }) => {
    if (method === 'auth/required' && [sessionUri, chatUri].includes(params?.channel)) {
      cancelForInput();
      return;
    }
    if (method !== 'action' || params?.channel !== chatUri || !params.action) return;
    const { action, rejectionReason, origin } = params;
    if (action.type === 'chat/inputRequested') {
      // Input requests are scoped to the chat and have no turnId in AHP 1.1.
      cancelForInput();
      return;
    }
    if (action.turnId !== turnId) return;
    if (rejectionReason) {
      if (origin?.clientId === clientId && origin.clientSeq === 1 && action.type === 'chat/turnStarted') {
        ended.resolve('turn_rejected');
      }
      return;
    }
    if (action.type.startsWith('chat/toolCall')) toolObserved = true;
    if (toolRequiresInteraction(action)) cancelForInput();
    if (action.type === 'chat/usage') {
      const call = modelCall(action.usage, input.model);
      if (!call || (lastUsage && call.sdkSessionId !== lastUsage.sdkSessionId)) {
        usageInvalid = true;
        return;
      }
      const prior = callsByApiId.get(call.apiCallId);
      // The host can re-emit the same call with refreshed aggregate metadata.
      if (prior ? !sameCall(prior, call) : providerCallIds.has(call.providerCallId)) {
        usageInvalid = true;
        return;
      }
      callsByApiId.set(call.apiCallId, call);
      providerCallIds.add(call.providerCallId);
      lastUsage = call;
    }
    if (action.type === 'chat/turnComplete') {
      terminalCount++;
      ended.resolve('complete');
    }
    if (action.type === 'chat/turnCancelled') {
      terminalCount++;
      ended.resolve('host_turn_cancelled');
    }
    if (action.type === 'chat/error') {
      terminalCount++;
      const authoritativeError = action.part?.kind === 'error' && typeof action.part.error?.message === 'string';
      ended.resolve(authoritativeError ? 'host_turn_error' : 'turn_unconfirmed');
    }
  };

  // Even a transport error from send cannot prove the host did not receive the turn.
  attempt.sent = true;
  connection.dispatch(chatUri, 1, {
    type: 'chat/turnStarted', turnId, startedAt,
    message: { text: input.task, origin: { kind: 'user' }, model: { id: input.model } },
  });
  const end = await connection.wait(ended.promise);
  if (end !== 'complete') {
    // A turn error can follow provider work whose accounting never materialized.
    const definiteFailure = !interactionRequired && !toolObserved && !usageInvalid &&
      callsByApiId.size === 0 && end === 'turn_rejected';
    return { status: definiteFailure ? 'failed' : 'uncertain', reason: end, ...identity };
  }

  // The completed snapshot gives the host's assembled markdown, including all deltas.
  const { state: finalChat } = await connection.subscribe(chatUri);
  const turn = Array.isArray(finalChat.turns) && finalChat.turns.length === 1 && finalChat.turns[0];
  if (interactionRequired || terminalCount !== 1 || finalChat.resource !== chatUri || finalChat.activeTurn ||
      turn?.id !== turnId || turn.state !== 'complete' || !Array.isArray(turn.responseParts)) {
    throw new AhpFailure('turn_unconfirmed');
  }
  const snapshotUsage = modelCall(turn.usage, input.model);
  // The snapshot retains the last usage update, not the full call history.
  if (usageInvalid || !sameCall(lastUsage, snapshotUsage)) {
    throw new AhpFailure('usage_unconfirmed');
  }
  const markdown = turn.responseParts.filter(part => part?.kind === 'markdown').map(part => part.content);
  const answer = markdown.join('');
  if (!markdown.every(part => typeof part === 'string') || !nonempty(answer)) {
    throw new AhpFailure('answer_unconfirmed');
  }
  return { status: 'completed', ...identity, stdout: answer, model_calls: [...callsByApiId.values()] };
}

function redactOutput(result, secrets) {
  // A host error never crosses the boundary. Also guard against a host reflecting
  // either credential in its response text or in a host-supplied identifier.
  const forms = [...new Set(secrets.flatMap(secret => [
    secret, encodeURIComponent(secret), new URLSearchParams({ tkn: secret }).toString().slice(4),
  ]))].sort((left, right) => right.length - left.length);
  const unsafe = value => forms.some(secret => value.includes(secret));
  if ([result.chat_uri, ...(result.model_calls ?? []).flatMap(call => Object.values(call))].some(value =>
    typeof value === 'string' && unsafe(value))) {
    return { status: 'uncertain', reason: 'unsafe_host_output' };
  }
  if (result.stdout !== undefined) {
    for (const secret of forms) result.stdout = result.stdout.replaceAll(secret, '[redacted]');
  }
  return result;
}

const attempt = { secrets: [] };
let result;
try {
  result = await within(runAttempt(attempt), ATTEMPT_TIMEOUT_MS, 'host_deadline');
} catch (error) {
  const reason = error instanceof AhpFailure ? error.message : 'host_transport_error';
  result = { status: attempt.sent ? 'uncertain' : 'failed', reason, ...attempt.identity };
}
attempt.finished = true;
await attempt.connection?.close().catch(() => {});
const output = redactOutput(result, attempt.secrets);
// Flush the single JSON result before forcing any lingering socket handle closed.
process.stdout.write(JSON.stringify(output) + '\n', () => process.exit(0));
