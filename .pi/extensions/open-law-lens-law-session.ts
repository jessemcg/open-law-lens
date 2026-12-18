// The app pins the answering model and stages one workflow before Pi starts.
import { createBashToolDefinition, VERSION, type ExtensionAPI } from '@earendil-works/pi-coding-agent';
import { lstatSync, readFileSync, realpathSync } from 'node:fs';
import { createConnection, type Socket } from 'node:net';
import { join, resolve } from 'node:path';

const workflows = new Map([['law-question', 'law'], ['this-authority', 'research_cache'], ['prior-briefs', 'prior_briefs']]);
const commands = `Only direct Lens invocations are available in bash. No shell programs or chaining. Use the documented "$OPEN_LAW_LENS_CLI_BIN" prefix. For --output-dir use "$OPEN_LAW_LENS_AGENT_WORKSPACE/case-unique" or brief-unique as appropriate. For private research JSON use > "$OPEN_LAW_LENS_AGENT_WORKSPACE/research-unique.json" instead of the shell capture example. Read staged files with read.`;
const scope = `Stay with this one source for all follow-ups. Answer the primary request within that source. If essential facts are missing, ask for just those facts. Never guess a client or assume a brief is the current case.`;
const error = 'Law could not open the selected source.';

function evidence(root: string, skill: string, input: unknown) {
  if (typeof input !== 'string' || input.split('/').includes('..')) return false;
  const path = resolve(root, input);
  if (!path.startsWith(root + '/')) return false;
  const file = lstatSync(path);
  if (!file.isFile() || file.nlink !== 1 || realpathSync(path) !== path) return false;
  const parts = path.slice(root.length + 1).split('/');
  if (parts.length === 1) return skill === 'law-question' && /^research-[\w.-]+\.json$/.test(parts[0]);
  if (parts.length !== 2 || !/^(manifest\.json|metadata\.json|part-\d{4,}\.txt)$/.test(parts[1])) return false;
  return skill === 'this-authority' ? parts[0] === 'authority' :
    skill === 'prior-briefs' ? /^brief-[\w.-]+$/.test(parts[0]) : /^case-[\w.-]+$/.test(parts[0]);
}

function exchange(socket: Socket, nonce: string, request: object, timeout: number): Promise<any> {
  return new Promise((accept, reject) => {
    let data = '';
    const timer = setTimeout(fail, timeout);
    function cleanup() {
      clearTimeout(timer);
      socket.off('close', fail).off('data', receive);
    }
    function fail() { cleanup(); reject(new Error(error)); }
    function receive(chunk: string) {
      data += chunk;
      if (Buffer.byteLength(data) > 65536) return fail();
      if (!data.includes('\n')) return;
      try {
        const frame = JSON.parse(data);
        if (frame.v !== 1 || frame.ok !== true) return fail();
        cleanup();
        accept(frame);
      } catch { fail(); }
    }
    socket.once('close', fail).on('data', receive);
    socket.write(JSON.stringify({ v: 1, nonce, ...request }) + '\n');
  });
}

export default function lawSession(pi: ExtensionAPI) {
  if (process.env.OPEN_LAW_LENS_AGENT_MODE !== 'law_session') return;
  const root = process.cwd();
  const skill = process.env.OPEN_LAW_LENS_LAW_SKILL ?? '';
  const socketPath = process.env.OPEN_LAW_LENS_CONTROL_SOCKET;
  const nonce = process.env.OPEN_LAW_LENS_CONTROL_NONCE;
  delete process.env.OPEN_LAW_LENS_CONTROL_NONCE;
  delete process.env.OPEN_LAW_LENS_CONTROL_SOCKET;
  let socket: Socket | undefined;
  let instructions = '';
  let execution: Record<string, string> = {};
  const research = skill === 'law-question';
  const canRun = research || skill === 'prior-briefs';

  const bash = createBashToolDefinition(root, { shellPath: '/bin/bash', spawnHook: ({ command, env }) => {
    if (!instructions || !canRun) throw new Error(error);
    const clean: Record<string, string> = { ...env, ...execution, LENS_SOURCE: skill, LENS_COMMAND: command };
    for (const key of ['BASH_ENV', 'ENV', 'OPEN_LAW_LENS_AGENT_FOLLOWUP_TOKEN']) delete clean[key];
    return { cwd: root, env: clean, command: 'exec "$OPEN_LAW_LENS_PYTHON" -I "$OPEN_LAW_LENS_ADAPTER"' };
  }});
  if (canRun) pi.registerTool({ ...bash, description: commands, promptSnippet: commands, promptGuidelines: [] });

  pi.on('session_start', async () => {
    pi.setActiveTools([]);
    const [major, minor] = VERSION.split('.').map(Number);
    if (socket || !socketPath || !nonce || major !== 1 || !(minor >= 10) ||
        root !== process.env.OPEN_LAW_LENS_AGENT_WORKSPACE || !workflows.has(skill) ||
        workflows.get(skill) !== process.env.OPEN_LAW_LENS_AGENT_PROFILE_KEY) return;
    try {
      const question = readFileSync(process.env.OPEN_LAW_LENS_AGENT_PROMPT_FILE!, 'utf8');
      if (!question.trim()) throw Error();
      socket = createConnection(socketPath);
      socket.setEncoding('utf8');
      socket.on('error', () => socket?.destroy());
      await exchange(socket, nonce, { type: 'ready' }, 5000);
      const { context, execution: settings } = await exchange(socket, nonce, { type: 'select', skill }, 305000);
      if (typeof context !== 'string' || !context.trim()) throw Error();
      if (research) {
        if (typeof settings.token !== 'string' || !settings.token || !settings.library?.startsWith('/')) throw Error();
        execution = { COURTLISTENER_TOKEN: settings.token, OPEN_LAW_LENS_LIBRARY_DB: settings.library,
                      OPEN_LAW_LENS_CASE_RECOVERY: 'research' };
      } else if (skill === 'prior-briefs') {
        execution = { OPEN_LAW_LENS_PRIOR_BRIEFS_DB: join(root, 'prior_briefs.sqlite3') };
      }
      instructions = [context, canRun ? commands : '', scope].filter(Boolean).join('\n\n');
      pi.setActiveTools(canRun ? ['read', 'bash'] : ['read']);
      pi.sendUserMessage(question, { expandPromptTemplates: false });
    } catch {
      instructions = '';
      pi.setActiveTools([]);
    } finally { socket?.destroy(); }
  });
  pi.on('session_shutdown', () => { socket?.destroy(); });
  pi.on('before_agent_start', event => ({ systemPrompt: event.systemPrompt + '\n\n' + instructions }));
  pi.on('tool_call', event => {
    try {
      if (instructions && event.toolName === 'read' && evidence(root, skill, event.input.path)) return;
      if (instructions && canRun && event.toolName === 'bash' &&
          (event.input.timeout == null || (event.input.timeout > 0 && event.input.timeout <= 180))) return;
    } catch { /* Missing, linked or invalid evidence. */ }
    return { block: true, reason: 'Outside the selected Lens source.' };
  });
}
