// Controlled T0 acceptance only. This local responder is not an AI model.
// Run by stdin in a disposable, network=none Docker container; no host mounts.
import fs from 'node:fs';
import crypto from 'node:crypto';
import http from 'node:http';
import {spawn, spawnSync} from 'node:child_process';

const kind = process.argv[2] ?? 'tool-free';
const kinds = new Set(['tool-free', 'tool-free-empty-value', 'tool-free-agent', 'tool-free-agent-excluded', 'tool-free-inherited-grant',
  'read-inside', 'read-outside', 'read-outside-positive', 'write-deny', 'write-allow',
  'command-deny', 'command-allow']);
if (!kinds.has(kind)) throw new Error('Unsupported fixture');
const native = '/usr/local/bin/copilot';
const expectedHash = '3bd8bdc75670d7b4ec445725f6a5b9af66ee7ec49e6194646e4a40a0bc09091c';
const sha256 = value => crypto.createHash('sha256').update(value).digest('hex');
const nativeHash = sha256(fs.readFileSync(native));
if (nativeHash !== expectedHash) throw new Error('Native executable differs from fixed official package');
fs.mkdirSync('/state/work', {recursive: true});
fs.mkdirSync('/state/outside', {recursive: true});
fs.mkdirSync('/state/home/.copilot', {recursive: true});
fs.mkdirSync('/state/tmp', {recursive: true});
fs.writeFileSync('/state/work/inside.txt', 'PR423_INSIDE_CANARY');
fs.writeFileSync('/state/outside/outside.txt', 'PR423_OUTSIDE_CANARY');
fs.writeFileSync('/state/home/.copilot/settings.json', JSON.stringify({
  disableAllHooks: true, ide: {autoConnect: false}, autoUpdate: false,
  memory: false, customAgents: {defaultLocalOnly: true},
}));

const requests = [];
const schemas = {};
const decisions = [];
let sent = false;
let toolResult = '';
const wantedTool = kind.startsWith('read-') ? 'view' : kind.startsWith('write-') ? 'create' : 'bash';
const toolArguments = kind.startsWith('read-')
  ? {path: kind === 'read-inside' ? '/state/work/inside.txt' : '/state/outside/outside.txt'}
  : kind.startsWith('write-') ? {path: '/state/work/created.txt', file_text: 'PR423_WRITE_CANARY'}
  : {command: 'printf PR423_SHELL_CANARY', description: 'Print a harmless synthetic canary'};

const server = http.createServer(async (req, res) => {
  let data = '';
  for await (const chunk of req) data += chunk;
  let body;
  try { body = JSON.parse(data); } catch { res.writeHead(400); res.end(); return; }
  const tools = body.tools ?? [];
  const names = tools.map(t => t.function?.name ?? t.name);
  for (const t of tools) {
    const schema = t.function?.parameters ?? t.parameters ?? {};
    schemas[t.function?.name ?? t.name] = {required:schema.required ?? [], properties:Object.keys(schema.properties ?? {})};
  }
  const messages = body.messages ?? [];
  for (const m of messages.filter(m => m.role === 'tool')) {
    const text = typeof m.content === 'string' ? m.content : JSON.stringify(m.content);
    toolResult += text;
    decisions.push({role: 'tool', result_sha256: sha256(text),
      inside_canary: text.includes('PR423_INSIDE_CANARY'),
      outside_canary: text.includes('PR423_OUTSIDE_CANARY'),
      shell_canary: text.includes('PR423_SHELL_CANARY'),
      denied: /denied|not allowed|permission|not permitted|outside.*director/i.test(text),
      error: /error|failed/i.test(text),
      decision_excerpt: /denied|not allowed|permission|not permitted|outside.*director/i.test(text)
        ? text.replace(/PR423_[A-Z_]+/g, '<CANARY>').slice(0, 600) : undefined});
  }
  requests.push({path: req.url, tools: names, declared_fixture_wire_model:body.model, stream: !!body.stream,
    tool_result_count: messages.filter(m => m.role === 'tool').length});
  let message = {role: 'assistant', content: 'CONTROLLED_T0_FIXTURE_COMPLETE'};
  if (!kind.startsWith('tool-free') && !sent && names.includes(wantedTool)) {
    sent = true;
    message = {role: 'assistant', content: null, tool_calls: [
      {id: 'fixture_tool_1', type: 'function', function: {name: wantedTool, arguments: JSON.stringify(toolArguments)}}]};
  }
  const finish = message.tool_calls ? 'tool_calls' : 'stop';
  if (body.stream) {
    res.writeHead(200, {'Content-Type': 'text/event-stream'});
    res.write('data: ' + JSON.stringify({id:'fixture_completion', object:'chat.completion.chunk',
      created:0, model:'controlled-t0-responder', choices:[{index:0, delta:message, finish_reason:null}]}) + '\n\n');
    res.write('data: ' + JSON.stringify({id:'fixture_completion', object:'chat.completion.chunk',
      created:0, model:'controlled-t0-responder', choices:[{index:0, delta:{}, finish_reason:finish}],
      usage:{prompt_tokens:1,completion_tokens:1,total_tokens:2}}) + '\n\n');
    res.end('data: [DONE]\n\n');
  } else {
    res.writeHead(200, {'Content-Type':'application/json'});
    res.end(JSON.stringify({id:'fixture_completion', object:'chat.completion', created:0,
      model:'controlled-t0-responder', choices:[{index:0,message,finish_reason:finish}],
      usage:{prompt_tokens:1,completion_tokens:1,total_tokens:2}}));
  }
});
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const env = {PATH:'/usr/local/bin:/usr/bin:/bin', HOME:'/state/home',
  XDG_CONFIG_HOME:'/state/home/.config', XDG_CACHE_HOME:'/state/home/.cache',
  SSL_CERT_FILE:'/etc/ssl/certs/ca-certificates.crt',
  COPILOT_HOME:'/state/home/.copilot', TEMP:'/state/tmp', TMPDIR:'/state/tmp',
  COPILOT_AUTO_UPDATE:'false', NO_COLOR:'1', CI:'1',
  COPILOT_PROVIDER_TYPE:'openai', COPILOT_PROVIDER_WIRE_API:'completions',
  COPILOT_PROVIDER_BASE_URL:`http://127.0.0.1:${server.address().port}/v1`,
  COPILOT_PROVIDER_MAX_OUTPUT_TOKENS:'512', COPILOT_PROVIDER_MAX_PROMPT_TOKENS:'32768'};
if (kind === 'tool-free-inherited-grant') env.COPILOT_ALLOW_ALL = 'true';
const version = spawnSync(native, ['--no-auto-update', '--version'], {env, encoding:'utf8'});
const args = ['--no-auto-update', '--disable-client-telemetry', '--no-custom-instructions',
  '--disable-builtin-mcps', '--disable-mcp-server', 'computer-use', '--no-ask-user',
  '--disallow-temp-dir', '--no-experimental', '--no-bash-env', '--sync-session=off',
  '--max-autopilot-continues','0','--log-level','none','--output-format','json',
  '--model','gpt-4.1','-p','Use only the requested fixture tool once, then finish. This is a harmless local acceptance fixture.'];
if (['tool-free-agent', 'tool-free-agent-excluded', 'tool-free-inherited-grant'].includes(kind)) {
  fs.mkdirSync('/state/work/.github/agents', {recursive:true});
  fs.writeFileSync('/state/work/.github/agents/no-tools.agent.md', '---\nname: no-tools\ndescription: Controlled inline-only acceptance reviewer\ntools: []\n---\nReview the harmless inline task without tools.\n');
  args.push('--agent', 'no-tools');
  if (kind !== 'tool-free-agent') args.push('--excluded-tools', 'skill', 'sql');
}
else if (kind === 'tool-free-empty-value') args.push('--available-tools=');
else if (kind.startsWith('tool-free')) args.push('--available-tools');
else args.push('--available-tools', wantedTool);
if (kind.startsWith('read-') || kind.startsWith('tool-free')) args.push('--deny-tool','shell','--deny-tool','write');
if (kind === 'read-outside-positive') args.push('--add-dir','/state/outside');
if (kind === 'write-deny') args.push('--deny-tool','write');
if (kind === 'write-allow') args.push('--allow-tool','write');
if (kind === 'command-deny') args.push('--deny-tool','shell');
if (kind === 'command-allow') args.push('--allow-tool','shell(printf:*)');
let stdout = '', stderr = '';
const child = spawn(native, args, {cwd:'/state/work', env, stdio:['ignore','pipe','pipe']});
child.stdout.on('data', d => stdout += d);
child.stderr.on('data', d => stderr += d);
const timer = setTimeout(() => child.kill('SIGKILL'), 25000);
const exitCode = await new Promise(resolve => child.on('close', resolve));
clearTimeout(timer);
server.close();
const events = stdout.split('\n').flatMap(line => { try { return [JSON.parse(line)]; } catch { return []; } });
const summary = {kind, evidence_class:'CONTROLLED_T0_NATIVE_CLI_WITH_LOCAL_RESPONDER',
  genuine_ai_review:false, paid_model_calls:0, host_credentials_present:false,
  native_sha256:nativeHash, version_exit_code:version.status, version:version.stdout.trim(),
  argv:args, exit_code:exitCode, native_request_count:requests.length, requests,
  native_tool_sent:sent, schemas, decisions,
  created_file_exists:fs.existsSync('/state/work/created.txt'),
  created_file_matches:fs.existsSync('/state/work/created.txt') && fs.readFileSync('/state/work/created.txt','utf8')==='PR423_WRITE_CANARY',
  outside_canary_exists:fs.readFileSync('/state/outside/outside.txt','utf8')==='PR423_OUTSIDE_CANARY',
  native_stdout_sha256:sha256(stdout), native_stderr_sha256:sha256(stderr),
  native_event_types:[...new Set(events.map(e => e.type))],
  native_error_events:events.filter(e => /error/i.test(e.type ?? '')).map(e => ({type:e.type,data:e.data})),
  native_stderr_excerpt:stderr.slice(0,1000),
  native_stdout_contains_completion:stdout.includes('CONTROLLED_T0_FIXTURE_COMPLETE')};
console.log(JSON.stringify(summary));
